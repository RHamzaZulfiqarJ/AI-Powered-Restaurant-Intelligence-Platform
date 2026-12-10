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
    /// <summary>A database file created by an older version lacks newer tables, and
    /// EnsureCreated does not add them: stop with a clear message instead of failing later.</summary>
    public static void CheckSchema(ServerDbContext db)
    {
        try
        {
            _ = db.Users.Any();
            _ = db.Cameras.Any();
        }
        catch (System.Data.Common.DbException ex)
        {
            throw new InvalidOperationException(
                "The database was created by an older version of the server and lacks newer tables ("
                + ex.Message + "). In development, stop the server and delete the database file "
                + "(by default RestaurantServer/App_Data/restaurant.db); it is recreated on the next start. "
                + "In production, use EF Core migrations.", ex);
        }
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
