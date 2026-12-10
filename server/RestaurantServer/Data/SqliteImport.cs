// One-time copy of an older SQLite server database into SQL Server (3.15b):
//
//   dotnet run --project RestaurantServer -- import-sqlite App_Data/restaurant.db
//
// * only into an empty database (created by the migrations): nothing is merged or overwritten;
// * every table the model knows, as far as the file has it (older files lack newer tables);
// * row ids are kept (IDENTITY_INSERT), users keep their passwords (the hashes are copied);
// * dates: the SQLite tables stored UTC ticks; they become datetimeoffset values;
// * the file is opened read-only, and the row counts are compared at the end.

using System.Data;
using Microsoft.Data.Sqlite;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Metadata;

namespace RestaurantServer.Data;

public static class SqliteImport
{
    public sealed record TableResult(string Table, long Source, long Target, string? Note);

    /// <summary>Copy <paramref name="file"/> into <paramref name="db"/>; the counts per table.</summary>
    public static async Task<IReadOnlyList<TableResult>> RunAsync(ServerDbContext db, string file, ILogger log, CancellationToken ct = default)
    {
        if (!File.Exists(file))
        {
            throw new FileNotFoundException($"No SQLite database at '{file}'", file);
        }
        var tables = ReferencedFirst(db.Model.GetEntityTypes()
            .Where(e => e.GetTableName() is not null && !e.IsOwned())
            .OrderBy(e => e.GetTableName(), StringComparer.Ordinal)
            .ToList());
        foreach (var entity in tables)
        {
            if (await CountAsync(db, entity.GetTableName()!, ct) > 0)
            {
                throw new InvalidOperationException(
                    $"The SQL Server database already has data (table {entity.GetTableName()}). "
                    + "The import only fills an empty database: use a new database name, or drop this one first.");
            }
        }

        await using var source = new SqliteConnection(new SqliteConnectionStringBuilder
        {
            DataSource = Path.GetFullPath(file), Mode = SqliteOpenMode.ReadOnly,
        }.ToString());
        await source.OpenAsync(ct);
        var results = new List<TableResult>();
        foreach (var entity in tables)
        {
            var table = entity.GetTableName()!;
            var columns = await ColumnsAsync(source, table, ct);
            if (columns.Count == 0)
            {
                results.Add(new TableResult(table, 0, 0, "not in the file (older version)"));
                continue;
            }
            var copied = await CopyTableAsync(db, source, entity, table, columns, ct);
            var target = await CountAsync(db, table, ct);
            var missing = entity.GetProperties().Select(p => p.GetColumnName()).Where(c => !columns.Contains(c)).ToList();
            results.Add(new TableResult(table, copied, target,
                missing.Count > 0 ? "not in the file, left empty: " + string.Join(", ", missing) : null));
            log.LogInformation("Copied {Rows} rows of {Table}", copied, table);
        }
        return results;
    }

    private static async Task<long> CopyTableAsync(ServerDbContext db, SqliteConnection source, IEntityType entity,
        string table, HashSet<string> columns, CancellationToken ct)
    {
        var properties = entity.GetProperties().Where(p => columns.Contains(p.GetColumnName())).ToList();
        var identity = entity.FindPrimaryKey()?.Properties is [{ ValueGenerated: ValueGenerated.OnAdd } key]
                       && (key.ClrType == typeof(long) || key.ClrType == typeof(int));
        await using var command = source.CreateCommand();
        command.CommandText = $"SELECT {string.Join(", ", properties.Select(p => $"\"{p.GetColumnName()}\""))} FROM \"{table}\"";
        await using var reader = await command.ExecuteReaderAsync(ct);

        // the table name comes from the EF model, never from input
        var identityOn = "SET IDENTITY_INSERT [" + table + "] ON";
        var identityOff = "SET IDENTITY_INSERT [" + table + "] OFF";
        await db.Database.OpenConnectionAsync(ct);
        try
        {
            if (identity)
            {
                await db.Database.ExecuteSqlRawAsync(identityOn, ct);
            }
            long count = 0;
            while (await reader.ReadAsync(ct))
            {
                var row = Activator.CreateInstance(entity.ClrType)!;
                for (var i = 0; i < properties.Count; i++)
                {
                    var property = properties[i];
                    var value = reader.IsDBNull(i) ? null : Convert(reader.GetValue(i), property.ClrType);
                    property.PropertyInfo?.SetValue(row, value);
                    property.FieldInfo?.SetValue(row, value);
                }
                db.Add(row);
                if (++count % 1000 == 0)
                {
                    await db.SaveChangesAsync(ct);
                    db.ChangeTracker.Clear();
                }
            }
            await db.SaveChangesAsync(ct);
            db.ChangeTracker.Clear();
            if (identity)
            {
                await db.Database.ExecuteSqlRawAsync(identityOff, ct);
            }
            return count;
        }
        finally
        {
            await db.Database.CloseConnectionAsync();
        }
    }

    /// <summary>Tables in an order that respects foreign keys (users before their roles, …).</summary>
    public static List<IEntityType> ReferencedFirst(IReadOnlyList<IEntityType> entities)
    {
        var ordered = new List<IEntityType>();
        var done = new HashSet<IEntityType>();
        void Visit(IEntityType entity, HashSet<IEntityType> path)
        {
            if (done.Contains(entity) || !path.Add(entity))
            {
                return; // done, or a cycle (none in this model)
            }
            foreach (var principal in entity.GetForeignKeys().Select(f => f.PrincipalEntityType).Where(entities.Contains))
            {
                Visit(principal, path);
            }
            done.Add(entity);
            ordered.Add(entity);
        }
        foreach (var entity in entities)
        {
            Visit(entity, []);
        }
        return ordered;
    }

    /// <summary>A SQLite value as the property's type (dates were stored as UTC ticks).</summary>
    public static object? Convert(object value, Type type)
    {
        var target = Nullable.GetUnderlyingType(type) ?? type;
        return (target, value) switch
        {
            _ when target == typeof(DateTimeOffset) && value is long ticks => new DateTimeOffset(ticks, TimeSpan.Zero),
            _ when target == typeof(DateTimeOffset) && value is string text => DateTimeOffset.Parse(text, System.Globalization.CultureInfo.InvariantCulture),
            _ when target == typeof(bool) => System.Convert.ToInt64(value, System.Globalization.CultureInfo.InvariantCulture) != 0,
            _ when target == typeof(string) => System.Convert.ToString(value, System.Globalization.CultureInfo.InvariantCulture),
            _ => System.Convert.ChangeType(value, target, System.Globalization.CultureInfo.InvariantCulture),
        };
    }

    private static async Task<HashSet<string>> ColumnsAsync(SqliteConnection source, string table, CancellationToken ct)
    {
        var columns = new HashSet<string>(StringComparer.Ordinal);
        await using var command = source.CreateCommand();
        command.CommandText = "SELECT name FROM pragma_table_info($table)";
        command.Parameters.AddWithValue("$table", table);
        await using var reader = await command.ExecuteReaderAsync(ct);
        while (await reader.ReadAsync(ct))
        {
            columns.Add(reader.GetString(0));
        }
        return columns;
    }

    private static async Task<long> CountAsync(ServerDbContext db, string table, CancellationToken ct)
    {
        var connection = db.Database.GetDbConnection();
        var opened = connection.State != ConnectionState.Open;
        if (opened)
        {
            await connection.OpenAsync(ct);
        }
        try
        {
            await using var command = connection.CreateCommand();
            command.CommandText = $"SELECT COUNT_BIG(*) FROM [{table}]";
            return System.Convert.ToInt64(await command.ExecuteScalarAsync(ct), System.Globalization.CultureInfo.InvariantCulture);
        }
        finally
        {
            if (opened)
            {
                await connection.CloseAsync();
            }
        }
    }

    /// <summary>The command line: import-sqlite &lt;file&gt;. Returns the process exit code.</summary>
    public static async Task<int> MainAsync(IServiceProvider services, string file)
    {
        using var scope = services.CreateScope();
        var log = scope.ServiceProvider.GetRequiredService<ILoggerFactory>().CreateLogger("import-sqlite");
        var db = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
        Database.Migrate(db);
        var results = await RunAsync(db, file, log);
        Console.WriteLine();
        Console.WriteLine($"{"Table",-22} {"SQLite",8} {"SQL Server",11}  Note");
        foreach (var r in results)
        {
            Console.WriteLine($"{r.Table,-22} {r.Source,8} {r.Target,11}  {(r.Source == r.Target ? "" : "MISMATCH ")}{r.Note}");
        }
        var ok = results.All(r => r.Source == r.Target);
        Console.WriteLine(ok ? "\nAll rows copied." : "\nSome tables do not match.");
        return ok ? 0 : 1;
    }
}
