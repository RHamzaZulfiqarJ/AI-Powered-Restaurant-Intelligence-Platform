// The pipeline contract, version 1 (docs/pipeline_contract.md, contracts/v1/*.schema.json).
// Property names are snake_case on the wire (ContractJson.Options).

using System.Text.Json;
using System.Text.Json.Serialization;

namespace RestaurantServer.Contract;

public static class ContractVersion
{
    public const string Current = "1.1"; // 1.1 (Module 3.17): camera_sources, set_camera_address
    public const int Major = 1;

    /// <summary>The major version of a "1.0"-style string, or null.</summary>
    public static int? MajorOf(string? version) =>
        version is not null && int.TryParse(version.Split('.')[0], out var major) ? major : null;
}

public static class ContractJson
{
    public static readonly JsonSerializerOptions Options = new(JsonSerializerDefaults.Web)
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        UnmappedMemberHandling = JsonUnmappedMemberHandling.Skip, // minor versions add fields (§3)
        AllowOutOfOrderMetadataProperties = true,                 // "type" need not be first
        DefaultIgnoreCondition = JsonIgnoreCondition.Never,       // null values are sent as null
    };
}

// ------------------------------------------------------------------ event messages (§5)

[JsonPolymorphic(TypeDiscriminatorPropertyName = "type")]
[JsonDerivedType(typeof(CameraMessage), "camera")]
[JsonDerivedType(typeof(RunMessage), "run")]
[JsonDerivedType(typeof(LayoutVersionMessage), "layout_version")]
[JsonDerivedType(typeof(StateChangeMessage), "state_change")]
[JsonDerivedType(typeof(PartySizeChangeMessage), "party_size_change")]
[JsonDerivedType(typeof(SessionMessage), "session")]
[JsonDerivedType(typeof(HourlyMetricsMessage), "hourly_metrics")]
[JsonDerivedType(typeof(CameraHealthMessage), "camera_health")]
public abstract record EventMessage
{
    public required string Id { get; init; }
    public required string CameraId { get; init; }

    public static readonly IReadOnlySet<string> Types = new HashSet<string>
    {
        "camera", "run", "layout_version", "state_change", "party_size_change",
        "session", "hourly_metrics", "camera_health",
    };
}

/// <summary>Upsert by camera_id.</summary>
public sealed record CameraMessage : EventMessage
{
    public required string BranchId { get; init; }
    public required string Name { get; init; }
    public required string Timezone { get; init; }
    public required string SourceType { get; init; }
    public required double ProcessingFps { get; init; }
    public required DateTimeOffset Revision { get; init; }
}

/// <summary>Upsert by run_id.</summary>
public sealed record RunMessage : EventMessage
{
    public required string RunId { get; init; }
    public required DateTimeOffset StartedAt { get; init; }
    public DateTimeOffset? EndedAt { get; init; }
    public required DateTimeOffset LastSeenAt { get; init; }
    public DateTimeOffset? ResumedFrom { get; init; }
    public string? LayoutHash { get; init; }
    public required DateTimeOffset Revision { get; init; }
}

/// <summary>Append-only: a table layout that came into use.</summary>
public sealed record LayoutVersionMessage : EventMessage
{
    public required string LayoutHash { get; init; }
    public required DateTimeOffset CreatedAt { get; init; }
    public required string Source { get; init; }
    public required JsonElement Layout { get; init; }
}

/// <summary>Append-only: a table's state changed.</summary>
public sealed record StateChangeMessage : EventMessage
{
    public required string TableId { get; init; }
    public required DateTimeOffset At { get; init; }
    public DateTimeOffset? Since { get; init; }
    public required string FromState { get; init; }
    public required string ToState { get; init; }
    public required string Reason { get; init; }
    public int? SessionNo { get; init; }
    public required bool Base { get; init; }
    public required bool Shown { get; init; }
    public string? RunId { get; init; }
    public string? LayoutHash { get; init; }
}

/// <summary>Append-only: the locked party size changed.</summary>
public sealed record PartySizeChangeMessage : EventMessage
{
    public required string TableId { get; init; }
    public required DateTimeOffset At { get; init; }
    public int? FromCount { get; init; }
    public int? ToCount { get; init; }
    public required string Reason { get; init; }
    public int? SessionNo { get; init; }
    public string? RunId { get; init; }
    public string? LayoutHash { get; init; }
}

/// <summary>Upsert by (camera_id, table_id, started_at).</summary>
public sealed record SessionMessage : EventMessage
{
    public required string TableId { get; init; }
    public required int SessionNo { get; init; }
    public required DateTimeOffset StartedAt { get; init; }
    public DateTimeOffset? EndedAt { get; init; }
    public DateTimeOffset? ClearedAt { get; init; }
    public required string Status { get; init; }
    public double? DurationSeconds { get; init; }
    public required double AwaySeconds { get; init; }
    public required double UnobservedSeconds { get; init; }
    public required int PeakCount { get; init; }
    public double? AvgCount { get; init; }
    public required bool NeededCleaning { get; init; }
    public double? CleaningDelaySeconds { get; init; }
    public required bool Short { get; init; }
    public required DateTimeOffset Revision { get; init; }
}

/// <summary>Upsert by (camera_id, table_id, hour).</summary>
public sealed record HourlyMetricsMessage : EventMessage
{
    public required string TableId { get; init; }
    public required DateTimeOffset Hour { get; init; }
    public required double InUseSeconds { get; init; }
    public required double UnobservedSeconds { get; init; }
    public required int SessionsStarted { get; init; }
    public required double GuestSeconds { get; init; }
    public double? SeatUtilisation { get; init; }
    public required DateTimeOffset Revision { get; init; }
}

/// <summary>Append-only: the camera's status, about every 10 s.</summary>
public sealed record CameraHealthMessage : EventMessage
{
    public required DateTimeOffset At { get; init; }
    public required string Status { get; init; }
    public double? Fps { get; init; }
    public double? LatencyMs { get; init; }
}

// ------------------------------------------------------------------ batches (§4)

public sealed record EventBatch
{
    public required string Contract { get; init; }
    public required string PipelineId { get; init; }
    public required string BatchId { get; init; }
    public required DateTimeOffset SentAt { get; init; }
    public required List<EventMessage> Messages { get; init; }
}

public sealed record Rejected(string Id, string Code, string Message);

public sealed record BatchResult(int Stored, int Duplicates, List<Rejected> Rejected);

public sealed record ErrorBody(ErrorDetail Error)
{
    public static ErrorBody Of(string code, string message) => new(new ErrorDetail(code, message));
}

public sealed record ErrorDetail(string Code, string Message);

// ------------------------------------------------------------------ link (§7, §8)

public sealed record CameraInfo(string CameraId, string Name, string BranchId);

public sealed record HelloMessage
{
    public string Type { get; init; } = "hello";
    public required string Contract { get; init; }
    public required string PipelineId { get; init; }
    public required string SoftwareVersion { get; init; }
    public required DateTimeOffset StartedAt { get; init; }
    public required List<CameraInfo> Cameras { get; init; }
}

public sealed record WelcomeMessage(string Contract, DateTimeOffset ServerTime)
{
    public string Type { get; init; } = "welcome";
}

/// <summary>The live state, exactly the pipeline's /ws/live message (docs/api.md).</summary>
public sealed record LiveEnvelope
{
    public string Type { get; init; } = "live";
    public required JsonElement State { get; init; }
}

public sealed record CommandMessage
{
    public string Type { get; init; } = "command";
    public required string CommandId { get; init; }
    public required string Name { get; init; }
    public string? CameraId { get; init; }
    public Dictionary<string, JsonElement> Args { get; init; } = [];
    public required DateTimeOffset IssuedAt { get; init; }
    public DateTimeOffset? ExpiresAt { get; init; }

    public static readonly IReadOnlySet<string> Names = new HashSet<string>
    {
        "status", "set_layout_override", "clear_layout_override", "reset_auto_layout",
        "reference_picture", "start_camera", "stop_camera", "camera_sources", "set_camera_address",
    };
}

public sealed record CommandResultMessage
{
    public string Type { get; init; } = "command_result";
    public required string CommandId { get; init; }
    public required string Status { get; init; }
    public string? Code { get; init; }
    public string? Message { get; init; }
    public JsonElement? Result { get; init; }
}

public static class CloseCodes
{
    public const int Unauthorized = 4401;
    public const int UnsupportedContract = 4409;
    public const int Replaced = 4410;
}
