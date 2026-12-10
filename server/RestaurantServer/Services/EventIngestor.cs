// Storing a batch of event messages (contract §4–§6).
//
// * A message that is not valid on its own is rejected individually (unknown_type,
//   invalid); the rest of the batch is stored.
// * Append-only messages: stored once per id; a known id is a duplicate.
// * Upserts: one record per natural key; replaced when the revision is newer, else a
//   duplicate (an equal revision is a resend).
// * The whole batch is saved in one transaction. If a concurrent request stored the
//   same message first (unique index), the batch is applied again from scratch.

using System.Text.Json;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Contract;
using RestaurantServer.Data;

namespace RestaurantServer.Services;

public sealed class EventIngestor(
    ServerDbContext db, TimeProvider clock, CameraDirectory cameras, ILogger<EventIngestor> log)
{
    private static readonly HashSet<string> TableStates =
        ["empty", "occupied", "away", "needs_cleaning", "unknown", "needs_verification"];
    private static readonly HashSet<string> CameraStatuses =
        ["starting", "connected", "reconnecting", "ended", "failed", "stopped"];
    private static readonly HashSet<string> SessionStatuses = ["open", "completed", "abandoned"];
    private static readonly HashSet<string> LayoutSources = ["automatic", "hand-drawn"];
    private static readonly HashSet<string> SourceTypes = ["file", "rtsp", "webcam"];

    public async Task<BatchResult> IngestAsync(string pipelineId, JsonElement messages, CancellationToken ct)
    {
        for (var attempt = 1; ; attempt++)
        {
            try
            {
                return await ApplyAsync(pipelineId, messages, ct);
            }
            catch (DbUpdateException ex) when (attempt < 3)
            {
                log.LogInformation("Concurrent write while storing a batch ({Error}); applying it again", ex.InnerException?.Message);
                db.ChangeTracker.Clear();
            }
        }
    }

    private async Task<BatchResult> ApplyAsync(string pipelineId, JsonElement messages, CancellationToken ct)
    {
        var now = clock.GetUtcNow();
        var stored = 0;
        var duplicates = 0;
        var rejected = new List<Rejected>();
        var appendedInBatch = new HashSet<(string Type, string Id)>();
        var upsertsInBatch = new Dictionary<(string Type, string Key), UpsertRecord>();

        await using var tx = await db.Database.BeginTransactionAsync(ct);
        foreach (var element in messages.EnumerateArray())
        {
            var (message, rejection) = Parse(element);
            if (message is null)
            {
                rejected.Add(rejection!);
                continue;
            }
            var isNew = message switch
            {
                CameraMessage m => await UpsertAsync(db.Cameras, pipelineId, "camera", m.CameraId, m, m.Revision, upsertsInBatch, now, Fill, ct),
                RunMessage m => await UpsertAsync(db.Runs, pipelineId, "run", m.RunId, m, m.Revision, upsertsInBatch, now, Fill, ct),
                SessionMessage m => await UpsertAsync(db.Sessions, pipelineId, "session", $"{m.CameraId}|{m.TableId}|{m.StartedAt.UtcTicks}", m, m.Revision, upsertsInBatch, now, Fill, ct),
                HourlyMetricsMessage m => await UpsertAsync(db.HourlyMetrics, pipelineId, "hourly_metrics", $"{m.CameraId}|{m.TableId}|{m.Hour.UtcTicks}", m, m.Revision, upsertsInBatch, now, Fill, ct),
                LayoutVersionMessage m => await AppendAsync(db.LayoutVersions, pipelineId, "layout_version", m, appendedInBatch, now, Make, ct),
                StateChangeMessage m => await AppendAsync(db.StateChanges, pipelineId, "state_change", m, appendedInBatch, now, Make, ct),
                PartySizeChangeMessage m => await AppendAsync(db.PartySizeChanges, pipelineId, "party_size_change", m, appendedInBatch, now, Make, ct),
                CameraHealthMessage m => await AppendAsync(db.CameraHealth, pipelineId, "camera_health", m, appendedInBatch, now, Make, ct),
                _ => throw new InvalidOperationException(message.GetType().Name),
            };
            if (isNew)
            {
                stored++;
            }
            else
            {
                duplicates++;
            }
        }
        await db.SaveChangesAsync(ct);
        await tx.CommitAsync(ct); // answer only once stored (§4)
        foreach (var (key, record) in upsertsInBatch)
        {
            if (record is CameraRecord c)
            {
                cameras.Set(new CameraEntry(c.PipelineId, c.CameraId, c.BranchId, c.Name));
            }
        }
        return new BatchResult(stored, duplicates, rejected);
    }

    // ------------------------------------------------------------------ parsing

    private static (EventMessage? Message, Rejected? Rejection) Parse(JsonElement element)
    {
        if (element.ValueKind != JsonValueKind.Object)
        {
            return (null, new Rejected("", "invalid", "a message must be a JSON object"));
        }
        var id = element.TryGetProperty("id", out var idValue) && idValue.ValueKind == JsonValueKind.String
            ? idValue.GetString()!
            : "";
        var type = element.TryGetProperty("type", out var typeValue) && typeValue.ValueKind == JsonValueKind.String
            ? typeValue.GetString()
            : null;
        if (type is null || !EventMessage.Types.Contains(type))
        {
            return (null, new Rejected(id, "unknown_type", $"unknown message type '{type}'"));
        }
        EventMessage? message;
        try
        {
            message = element.Deserialize<EventMessage>(ContractJson.Options);
        }
        catch (Exception ex) when (ex is JsonException or NotSupportedException or InvalidOperationException)
        {
            return (null, new Rejected(id, "invalid", Short(ex.Message)));
        }
        if (message is null || string.IsNullOrEmpty(message.Id))
        {
            return (null, new Rejected(id, "invalid", "missing id"));
        }
        var problem = Validate(message);
        return problem is null ? (message, null) : (null, new Rejected(id, "invalid", problem));
    }

    private static readonly HashSet<string> IdFields = ["Id", "CameraId", "TableId", "RunId", "LayoutHash", "BranchId"];

    /// <summary>The contract leaves ids unbounded; the database columns hold ServerDbContext.IdLength.
    /// A longer id is refused for that message alone (never a database error the pipeline would resend).</summary>
    private static string? TooLong(EventMessage message)
    {
        foreach (var property in message.GetType().GetProperties())
        {
            if (IdFields.Contains(property.Name) && property.GetValue(message) is string { Length: > ServerDbContext.IdLength } value)
            {
                var name = JsonNamingPolicy.SnakeCaseLower.ConvertName(property.Name);
                return $"{name} is {value.Length} characters long; at most {ServerDbContext.IdLength}";
            }
        }
        return null;
    }

    private static string? Validate(EventMessage message) => message switch
    {
        _ when TooLong(message) is { } tooLong => tooLong,
        StateChangeMessage m when !TableStates.Contains(m.FromState) || !TableStates.Contains(m.ToState)
            => $"unknown table state '{m.FromState}' or '{m.ToState}'",
        CameraHealthMessage m when !CameraStatuses.Contains(m.Status) => $"unknown camera status '{m.Status}'",
        SessionMessage m when !SessionStatuses.Contains(m.Status) => $"unknown session status '{m.Status}'",
        LayoutVersionMessage m when !LayoutSources.Contains(m.Source) => $"unknown layout source '{m.Source}'",
        LayoutVersionMessage m when m.Layout.ValueKind != JsonValueKind.Object => "layout must be an object",
        CameraMessage m when !SourceTypes.Contains(m.SourceType) => $"unknown source type '{m.SourceType}'",
        _ when string.IsNullOrEmpty(message.CameraId) => "missing camera_id",
        _ => null,
    };

    private static string Short(string text) => text.Length <= 200 ? text : text[..200];

    // ------------------------------------------------------------------ storing

    private async Task<bool> AppendAsync<TMessage, TRecord>(
        DbSet<TRecord> set, string pipelineId, string type, TMessage message,
        HashSet<(string, string)> inBatch, DateTimeOffset now,
        Func<TMessage, TRecord> make, CancellationToken ct)
        where TMessage : EventMessage
        where TRecord : StoredMessage
    {
        if (!inBatch.Add((type, message.Id)))
        {
            return false; // the same message twice in one batch
        }
        if (await set.AnyAsync(x => x.PipelineId == pipelineId && x.MessageId == message.Id, ct))
        {
            return false;
        }
        var record = make(message);
        record.PipelineId = pipelineId;
        record.MessageId = message.Id;
        record.CameraId = message.CameraId;
        record.ReceivedAt = now;
        set.Add(record);
        return true;
    }

    private async Task<bool> UpsertAsync<TMessage, TRecord>(
        DbSet<TRecord> set, string pipelineId, string type, string key, TMessage message,
        DateTimeOffset revision, Dictionary<(string, string), UpsertRecord> inBatch, DateTimeOffset now,
        Action<TMessage, TRecord> fill, CancellationToken ct)
        where TMessage : EventMessage
        where TRecord : UpsertRecord, new()
    {
        TRecord? record = inBatch.TryGetValue((type, key), out var seen)
            ? (TRecord)seen
            : await set.FirstOrDefaultAsync(x => x.PipelineId == pipelineId && x.UpsertKey == key, ct);
        if (record is not null && revision <= record.Revision)
        {
            return false; // older or equal revision: a duplicate (§6)
        }
        if (record is null)
        {
            record = new TRecord { PipelineId = pipelineId, UpsertKey = key };
            set.Add(record);
        }
        record.MessageId = message.Id;
        record.CameraId = message.CameraId;
        record.Revision = revision;
        record.ReceivedAt = now;
        fill(message, record);
        inBatch[(type, key)] = record;
        return true;
    }

    private static void Fill(CameraMessage m, CameraRecord r)
    {
        r.BranchId = m.BranchId;
        r.Name = m.Name;
        r.Timezone = m.Timezone;
        r.SourceType = m.SourceType;
        r.ProcessingFps = m.ProcessingFps;
    }

    private static void Fill(RunMessage m, RunRecord r)
    {
        r.RunId = m.RunId;
        r.StartedAt = m.StartedAt;
        r.EndedAt = m.EndedAt;
        r.LastSeenAt = m.LastSeenAt;
        r.ResumedFrom = m.ResumedFrom;
        r.LayoutHash = m.LayoutHash;
    }

    private static void Fill(SessionMessage m, SessionRecord r)
    {
        r.TableId = m.TableId;
        r.SessionNo = m.SessionNo;
        r.StartedAt = m.StartedAt;
        r.EndedAt = m.EndedAt;
        r.ClearedAt = m.ClearedAt;
        r.Status = m.Status;
        r.DurationSeconds = m.DurationSeconds;
        r.AwaySeconds = m.AwaySeconds;
        r.UnobservedSeconds = m.UnobservedSeconds;
        r.PeakCount = m.PeakCount;
        r.AvgCount = m.AvgCount;
        r.NeededCleaning = m.NeededCleaning;
        r.CleaningDelaySeconds = m.CleaningDelaySeconds;
        r.Short = m.Short;
    }

    private static void Fill(HourlyMetricsMessage m, HourlyMetricRecord r)
    {
        r.TableId = m.TableId;
        r.Hour = m.Hour;
        r.InUseSeconds = m.InUseSeconds;
        r.UnobservedSeconds = m.UnobservedSeconds;
        r.SessionsStarted = m.SessionsStarted;
        r.GuestSeconds = m.GuestSeconds;
        r.SeatUtilisation = m.SeatUtilisation;
    }

    private static LayoutVersionRecord Make(LayoutVersionMessage m) => new()
    {
        LayoutHash = m.LayoutHash, CreatedAt = m.CreatedAt, Source = m.Source,
        LayoutJson = m.Layout.GetRawText(),
    };

    private static StateChangeRecord Make(StateChangeMessage m) => new()
    {
        TableId = m.TableId, At = m.At, Since = m.Since, FromState = m.FromState, ToState = m.ToState,
        Reason = m.Reason, SessionNo = m.SessionNo, Base = m.Base, Shown = m.Shown, RunId = m.RunId,
        LayoutHash = m.LayoutHash,
    };

    private static PartySizeChangeRecord Make(PartySizeChangeMessage m) => new()
    {
        TableId = m.TableId, At = m.At, FromCount = m.FromCount, ToCount = m.ToCount, Reason = m.Reason,
        SessionNo = m.SessionNo, RunId = m.RunId, LayoutHash = m.LayoutHash,
    };

    private static CameraHealthRecord Make(CameraHealthMessage m) => new()
    {
        At = m.At, Status = m.Status, Fps = m.Fps, LatencyMs = m.LatencyMs,
    };
}
