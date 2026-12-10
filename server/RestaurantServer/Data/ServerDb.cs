// The system-of-record database (Module 3.11): one table per kind of event message.
//
// Append-only messages are unique per (pipeline, message id); upserts are unique per
// (pipeline, natural key) and keep the newest revision (contract §6). The database
// enforces both with unique indexes, so a concurrent resend can never add a row.
//
// SQL Server (3.15b): LocalDB in development, any SQL Server in production; the schema is
// created and upgraded by EF Core migrations (Data/Migrations) at start-up. Ids are
// stored in columns of IdLength characters (indexable); the ingest refuses longer ids.

using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Identity.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Design;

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

/// <summary>An alert (Module 3.14): raised when a condition starts, cleared when it ends.</summary>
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
    /// <summary>Characters of an id column (pipeline, camera, table, message, run, layout hash, branch).</summary>
    public const int IdLength = 128;

    /// <summary>Characters of a composite key (UpsertKey, ConditionKey): within SQL Server's index key size.</summary>
    public const int KeyLength = 450;

    private static readonly HashSet<string> IdColumns =
        ["PipelineId", "MessageId", "CameraId", "TableId", "RunId", "LayoutHash", "BranchId"];

    private static readonly Dictionary<string, int> ShortText = new()
    {
        ["Status"] = 32, ["Type"] = 32, ["Severity"] = 16, ["Source"] = 32, ["SourceType"] = 32,
        ["FromState"] = 32, ["ToState"] = 32, ["Name"] = 128, ["Timezone"] = 64, ["Code"] = 64,
        ["UserName"] = 256, ["UpdatedBy"] = 256, ["AcknowledgedBy"] = 256,
    };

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
        model.Entity<SettingRecord>().Property(x => x.Key).HasMaxLength(64);

        // SQL Server indexes need bounded text: ids, keys and short codes get a length
        foreach (var entity in model.Model.GetEntityTypes().Where(e => e.ClrType.Namespace == typeof(ServerDbContext).Namespace
                     && e.ClrType != typeof(AppUser)))
        {
            foreach (var property in entity.GetProperties().Where(p => p.ClrType == typeof(string)))
            {
                if (IdColumns.Contains(property.Name))
                {
                    property.SetMaxLength(IdLength);
                }
                else if (property.Name is "UpsertKey" or "ConditionKey")
                {
                    property.SetMaxLength(KeyLength);
                }
                else if (ShortText.TryGetValue(property.Name, out var length))
                {
                    property.SetMaxLength(length);
                }
            }
        }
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
    /// <summary>LocalDB, the development default (open it in SSMS as (localdb)\MSSQLLocalDB).</summary>
    public const string DefaultConnection =
        @"Server=(localdb)\MSSQLLocalDB;Database=RestaurantMonitor;Trusted_Connection=True;TrustServerCertificate=True";

    /// <summary>SQL Server, from ConnectionStrings:Restaurant (LocalDB by default).</summary>
    public static void Configure(DbContextOptionsBuilder options, IConfiguration config)
    {
        var provider = config["Database:Provider"] ?? "SqlServer";
        if (!provider.Equals("SqlServer", StringComparison.OrdinalIgnoreCase))
        {
            throw new InvalidOperationException(
                $"Database provider '{provider}' is not supported (SqlServer). Older SQLite databases can be "
                + "copied with: dotnet run --project RestaurantServer -- import-sqlite <file>");
        }
        options.UseSqlServer(config.GetConnectionString("Restaurant") ?? DefaultConnection);
    }

    /// <summary>Create the database or bring it up to date (EF Core migrations).</summary>
    public static IReadOnlyList<string> Migrate(ServerDbContext db)
    {
        var pending = db.Database.GetPendingMigrations().ToList();
        db.Database.Migrate();
        return pending;
    }
}

/// <summary>For the dotnet-ef tool (migrations): the LocalDB default, no running app needed.</summary>
public sealed class DesignTimeFactory : IDesignTimeDbContextFactory<ServerDbContext>
{
    public ServerDbContext CreateDbContext(string[] args) =>
        new(new DbContextOptionsBuilder<ServerDbContext>().UseSqlServer(Database.DefaultConnection).Options);
}
