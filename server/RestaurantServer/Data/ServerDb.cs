// The system-of-record database (Module 3.11): one table per kind of event message.
//
// Append-only messages are unique per (pipeline, message id); upserts are unique per
// (pipeline, natural key) and keep the newest revision (contract §6). The database
// enforces both with unique indexes, so a concurrent resend can never add a row.

using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Identity.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Storage.ValueConversion;

namespace RestaurantServer.Data;

/// <summary>A user of the server (Module 3.12). Branches: the branch ids the user may see,
/// comma-separated; "*" for all (admins see all regardless).</summary>
public sealed class AppUser : IdentityUser
{
    public string Branches { get; set; } = "";

    public IReadOnlyList<string> BranchList =>
        Branches.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
}

public static class Roles
{
    public const string Admin = "admin";
    public const string Manager = "manager";
    public const string Viewer = "viewer";
    public static readonly string[] All = [Admin, Manager, Viewer];
}

/// <summary>SQLite cannot compare or sort DateTimeOffset in queries: store UTC ticks.</summary>
public sealed class UtcTicksConverter() : ValueConverter<DateTimeOffset, long>(
    v => v.UtcTicks, v => new DateTimeOffset(v, TimeSpan.Zero));

/// <summary>Columns every stored message has.</summary>
public abstract class StoredMessage
{
    public long Id { get; set; }
    public string PipelineId { get; set; } = "";
    public string MessageId { get; set; } = "";
    public string CameraId { get; set; } = "";
    public DateTimeOffset ReceivedAt { get; set; }
}

/// <summary>Upserts: one row per natural key, replaced by newer revisions.</summary>
public abstract class UpsertRecord : StoredMessage
{
    public string UpsertKey { get; set; } = "";
    public DateTimeOffset Revision { get; set; }
}

public sealed class CameraRecord : UpsertRecord
{
    public string BranchId { get; set; } = "";
    public string Name { get; set; } = "";
    public string Timezone { get; set; } = "";
    public string SourceType { get; set; } = "";
    public double ProcessingFps { get; set; }
}

public sealed class RunRecord : UpsertRecord
{
    public string RunId { get; set; } = "";
    public DateTimeOffset StartedAt { get; set; }
    public DateTimeOffset? EndedAt { get; set; }
    public DateTimeOffset LastSeenAt { get; set; }
    public DateTimeOffset? ResumedFrom { get; set; }
    public string? LayoutHash { get; set; }
}

public sealed class SessionRecord : UpsertRecord
{
    public string TableId { get; set; } = "";
    public int SessionNo { get; set; }
    public DateTimeOffset StartedAt { get; set; }
    public DateTimeOffset? EndedAt { get; set; }
    public DateTimeOffset? ClearedAt { get; set; }
    public string Status { get; set; } = "";
    public double? DurationSeconds { get; set; }
    public double AwaySeconds { get; set; }
    public double UnobservedSeconds { get; set; }
    public int PeakCount { get; set; }
    public double? AvgCount { get; set; }
    public bool NeededCleaning { get; set; }
    public double? CleaningDelaySeconds { get; set; }
    public bool Short { get; set; }
}

public sealed class HourlyMetricRecord : UpsertRecord
{
    public string TableId { get; set; } = "";
    public DateTimeOffset Hour { get; set; }
    public double InUseSeconds { get; set; }
    public double UnobservedSeconds { get; set; }
    public int SessionsStarted { get; set; }
    public double GuestSeconds { get; set; }
    public double? SeatUtilisation { get; set; }
}

public sealed class LayoutVersionRecord : StoredMessage
{
    public string LayoutHash { get; set; } = "";
    public DateTimeOffset CreatedAt { get; set; }
    public string Source { get; set; } = "";
    public string LayoutJson { get; set; } = "";
}

public sealed class StateChangeRecord : StoredMessage
{
    public string TableId { get; set; } = "";
    public DateTimeOffset At { get; set; }
    public DateTimeOffset? Since { get; set; }
    public string FromState { get; set; } = "";
    public string ToState { get; set; } = "";
    public string Reason { get; set; } = "";
    public int? SessionNo { get; set; }
    public bool Base { get; set; }
    public bool Shown { get; set; }
    public string? RunId { get; set; }
    public string? LayoutHash { get; set; }
}

public sealed class PartySizeChangeRecord : StoredMessage
{
    public string TableId { get; set; } = "";
    public DateTimeOffset At { get; set; }
    public int? FromCount { get; set; }
    public int? ToCount { get; set; }
    public string Reason { get; set; } = "";
    public int? SessionNo { get; set; }
    public string? RunId { get; set; }
    public string? LayoutHash { get; set; }
}

public sealed class CameraHealthRecord : StoredMessage
{
    public DateTimeOffset At { get; set; }
    public string Status { get; set; } = "";
    public double? Fps { get; set; }
    public double? LatencyMs { get; set; }
}

/// <summary>An alert (Module 3.14): raised when a condition starts, cleared when it ends.</summary>
/// <summary>A command sent to a pipeline from the server (Module 3.15): who, what, the outcome.</summary>
public sealed class CommandLogRecord
{
    public long Id { get; set; }
    public string PipelineId { get; set; } = "";
    public string CameraId { get; set; } = "";
    public string Name { get; set; } = "";
    public string? UserName { get; set; }
    public DateTimeOffset At { get; set; }
    public string Status { get; set; } = ""; // done, refused, timeout, link_closed, not_connected
    public string? Code { get; set; }
    public string? Message { get; set; }
    public string? LayoutHash { get; set; }
}

/// <summary>A setting changed in the browser (Module 3.15): only values that differ from appsettings.json.</summary>
public sealed class SettingRecord
{
    public string Key { get; set; } = "";
    public string ValueJson { get; set; } = "{}";
    public DateTimeOffset UpdatedAt { get; set; }
    public string? UpdatedBy { get; set; }
}

public sealed class AlertRecord
{
    public long Id { get; set; }
    public string ConditionKey { get; set; } = "";
    public string Type { get; set; } = "";
    public string Severity { get; set; } = "";
    public string PipelineId { get; set; } = "";
    public string? CameraId { get; set; }
    public string? TableId { get; set; }
    public string Message { get; set; } = "";
    public DateTimeOffset RaisedAt { get; set; }
    public DateTimeOffset? ClearedAt { get; set; }
    public DateTimeOffset? AcknowledgedAt { get; set; }
    public string? AcknowledgedBy { get; set; }
}

public sealed class ServerDbContext(DbContextOptions<ServerDbContext> options)
    : IdentityDbContext<AppUser>(options)
{
    public DbSet<CameraRecord> Cameras => Set<CameraRecord>();
    public DbSet<RunRecord> Runs => Set<RunRecord>();
    public DbSet<SessionRecord> Sessions => Set<SessionRecord>();
    public DbSet<HourlyMetricRecord> HourlyMetrics => Set<HourlyMetricRecord>();
    public DbSet<LayoutVersionRecord> LayoutVersions => Set<LayoutVersionRecord>();
    public DbSet<StateChangeRecord> StateChanges => Set<StateChangeRecord>();
    public DbSet<PartySizeChangeRecord> PartySizeChanges => Set<PartySizeChangeRecord>();
    public DbSet<CameraHealthRecord> CameraHealth => Set<CameraHealthRecord>();
    public DbSet<AlertRecord> Alerts => Set<AlertRecord>();
    public DbSet<CommandLogRecord> CommandLog => Set<CommandLogRecord>();
    public DbSet<SettingRecord> Settings => Set<SettingRecord>();

    protected override void ConfigureConventions(ModelConfigurationBuilder conventions)
    {
        if (Database.IsSqlite())
        {
            conventions.Properties<DateTimeOffset>().HaveConversion<UtcTicksConverter>();
        }
    }

    protected override void OnModelCreating(ModelBuilder model)
    {
        base.OnModelCreating(model); // Identity tables
        Upsert<CameraRecord>(model, "Cameras");
        Upsert<RunRecord>(model, "Runs");
        Upsert<SessionRecord>(model, "Sessions");
        Upsert<HourlyMetricRecord>(model, "HourlyMetrics");
        Appended<LayoutVersionRecord>(model, "LayoutVersions");
        Appended<StateChangeRecord>(model, "StateChanges");
        Appended<PartySizeChangeRecord>(model, "PartySizeChanges");
        Appended<CameraHealthRecord>(model, "CameraHealth");
        model.Entity<StateChangeRecord>().HasIndex(x => new { x.PipelineId, x.CameraId, x.TableId });
        model.Entity<SessionRecord>().HasIndex(x => new { x.PipelineId, x.CameraId, x.TableId });
        model.Entity<SessionRecord>().HasIndex(x => x.StartedAt);
        model.Entity<StateChangeRecord>().HasIndex(x => x.At);
        model.Entity<PartySizeChangeRecord>().HasIndex(x => new { x.PipelineId, x.CameraId, x.TableId });
        model.Entity<HourlyMetricRecord>().HasIndex(x => x.Hour);
        model.Entity<LayoutVersionRecord>().HasIndex(x => new { x.PipelineId, x.CameraId, x.CreatedAt });
        model.Entity<AlertRecord>().ToTable("Alerts");
        model.Entity<CommandLogRecord>().ToTable("CommandLog");
        model.Entity<CommandLogRecord>().HasIndex(x => new { x.PipelineId, x.CameraId, x.At });
        model.Entity<SettingRecord>().ToTable("Settings").HasKey(x => x.Key);
        model.Entity<AlertRecord>().HasIndex(x => new { x.ConditionKey, x.ClearedAt });
        model.Entity<AlertRecord>().HasIndex(x => x.RaisedAt);
    }

    private static void Upsert<T>(ModelBuilder model, string table) where T : UpsertRecord
    {
        var e = model.Entity<T>();
        e.ToTable(table);
        e.HasIndex(x => new { x.PipelineId, x.UpsertKey }).IsUnique();
    }

    private static void Appended<T>(ModelBuilder model, string table) where T : StoredMessage
    {
        var e = model.Entity<T>();
        e.ToTable(table);
        e.HasIndex(x => new { x.PipelineId, x.MessageId }).IsUnique();
    }
}

public static class Database
{
    /// <summary>SQLite during development: tables added by a newer version are created in an
    /// existing database (only added, never changed or dropped), so its history is kept.
    /// Production databases use EF Core migrations instead.</summary>
    public static IReadOnlyList<string> AddMissingTables(ServerDbContext db)
    {
        if (!db.Database.IsSqlite())
        {
            return [];
        }
        var existing = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var connection = db.Database.GetDbConnection();
        if (connection.State != System.Data.ConnectionState.Open)
        {
            connection.Open();
        }
        using (var command = connection.CreateCommand())
        {
            command.CommandText = "SELECT name FROM sqlite_master WHERE type = 'table'";
            using var reader = command.ExecuteReader();
            while (reader.Read())
            {
                existing.Add(reader.GetString(0));
            }
        }
        var missing = db.Model.GetEntityTypes().Select(e => e.GetTableName()).OfType<string>()
            .Where(t => !existing.Contains(t)).ToHashSet(StringComparer.OrdinalIgnoreCase);
        if (missing.Count == 0)
        {
            return [];
        }
        // the model's own CREATE statements for just those tables and their indexes
        var statements = db.Database.GenerateCreateScript()
            .Split(";", StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .Where(s => missing.Any(t => s.Contains($"CREATE TABLE \"{t}\"", StringComparison.Ordinal)
                                         || s.Contains($" ON \"{t}\"", StringComparison.Ordinal)))
            .ToList();
        foreach (var statement in statements)
        {
            db.Database.ExecuteSqlRaw(statement);
        }
        return missing.ToList();
    }

    /// <summary>A database file created by an older version lacks newer tables, and
    /// EnsureCreated does not add them: stop with a clear message instead of failing later.</summary>
    public static void CheckSchema(ServerDbContext db)
    {
        string? problem;
        try
        {
            _ = db.Users.Any();
            _ = db.Cameras.Any();
            problem = MissingColumns(db);
        }
        catch (System.Data.Common.DbException ex)
        {
            problem = ex.Message;
        }
        if (problem is not null)
        {
            throw new InvalidOperationException(
                "The database was created by an older version of the server and lacks newer tables or columns ("
                + problem + "). In development, stop the server and delete the database file "
                + "(by default RestaurantServer/App_Data/restaurant.db); it is recreated on the next start. "
                + "In production, use EF Core migrations.");
        }
    }

    /// <summary>SQLite: the model's columns that an existing table lacks (tables changed by a
    /// newer version cannot be added to, unlike new tables), or null.</summary>
    private static string? MissingColumns(ServerDbContext db)
    {
        if (!db.Database.IsSqlite())
        {
            return null;
        }
        var connection = db.Database.GetDbConnection();
        if (connection.State != System.Data.ConnectionState.Open)
        {
            connection.Open();
        }
        var missing = new List<string>();
        foreach (var entity in db.Model.GetEntityTypes())
        {
            var table = entity.GetTableName();
            if (table is null)
            {
                continue;
            }
            var existing = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            using (var command = connection.CreateCommand())
            {
                command.CommandText = "SELECT name FROM pragma_table_info($table)";
                var parameter = command.CreateParameter();
                parameter.ParameterName = "$table";
                parameter.Value = table;
                command.Parameters.Add(parameter);
                using var reader = command.ExecuteReader();
                while (reader.Read())
                {
                    existing.Add(reader.GetString(0));
                }
            }
            var store = Microsoft.EntityFrameworkCore.Metadata.StoreObjectIdentifier.Table(table, entity.GetSchema());
            missing.AddRange(entity.GetProperties().Select(p => p.GetColumnName(store)).OfType<string>()
                .Where(c => !existing.Contains(c)).Select(c => $"{table}.{c}"));
        }
        return missing.Count == 0 ? null : "missing " + string.Join(", ", missing.Distinct().Take(5));
    }

    /// <summary>The provider from configuration (Database:Provider). SQLite by default; for
    /// SQL Server or PostgreSQL add the provider package and a case here (decision D-12).</summary>
    public static void Configure(DbContextOptionsBuilder options, IConfiguration config, string contentRoot)
    {
        var provider = config["Database:Provider"] ?? "Sqlite";
        var connection = config.GetConnectionString("Restaurant") ?? "Data Source=App_Data/restaurant.db";
        switch (provider.ToLowerInvariant())
        {
            case "sqlite":
                options.UseSqlite(SqlitePathUnder(connection, contentRoot));
                break;
            default:
                throw new InvalidOperationException(
                    $"Database provider '{provider}' is not installed (supported: Sqlite)");
        }
    }

    /// <summary>A relative SQLite file is placed under the content root; its folder is created.</summary>
    private static string SqlitePathUnder(string connection, string contentRoot)
    {
        var builder = new Microsoft.Data.Sqlite.SqliteConnectionStringBuilder(connection);
        if (builder.DataSource != ":memory:" && !builder.DataSource.StartsWith("file:", StringComparison.Ordinal))
        {
            var path = Path.IsPathRooted(builder.DataSource)
                ? builder.DataSource
                : Path.Combine(contentRoot, builder.DataSource);
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            builder.DataSource = path;
        }
        return builder.ToString();
    }
}
