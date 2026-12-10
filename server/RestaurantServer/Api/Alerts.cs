// Alerts (Module 3.14): conditions that need attention now, checked on the server every
// CheckIntervalSeconds from the pipelines' live states and links.
//
// | Type             | Raised when (defaults, section "Alerts")                          |
// |------------------|-------------------------------------------------------------------|
// | link_lost        | nothing from a pipeline for LinkLostSeconds (15 s): link closed or silent |
// | camera_offline   | a camera not connected for CameraOfflineSeconds (60 s)            |
// | needs_cleaning   | a table waits for cleaning longer than NeedsCleaningMinutes (10)  |
// | long_occupancy   | a session lasts longer than LongOccupancyMinutes (120)            |
// | over_capacity    | more people than seats for OverCapacityMinutes (2)                |
//
// Each alert can be switched off, and every value changed, on the Settings page (3.15);
// changes apply at the next check without a restart.
//
// An alert clears itself when its condition ends. While a pipeline's link is lost its
// camera and table alerts are kept as they are (its live state is stale). Each change is
// stored (table Alerts) and pushed to the browsers of the branch ("alert" on /hubs/live).

using System.Security.Claims;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.SignalR;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Ingest;
using RestaurantServer.Link;

namespace RestaurantServer.Api;

public sealed class AlertOptions
{
    public bool Enabled { get; set; } = true;
    public double CheckIntervalSeconds { get; set; } = 10;
    public bool LinkLostEnabled { get; set; } = true;
    public double LinkLostSeconds { get; set; } = 15;
    public bool CameraOfflineEnabled { get; set; } = true;
    public double CameraOfflineSeconds { get; set; } = 60;
    public bool NeedsCleaningEnabled { get; set; } = true;
    public double NeedsCleaningMinutes { get; set; } = 10;
    public bool LongOccupancyEnabled { get; set; } = true;
    public double LongOccupancyMinutes { get; set; } = 120;
    public bool OverCapacityEnabled { get; set; } = true;
    public double OverCapacityMinutes { get; set; } = 2;
}

public sealed record AlertCondition(
    string Key, string Type, string Severity, string PipelineId, string? CameraId, string? TableId, string Message);

public sealed class AlertMonitor(
    IServiceScopeFactory scopes, LinkRegistry links, PipelineKeys keys, CameraDirectory cameras,
    IHubContext<LiveHub> hub, AlertSettings settings, TimeProvider clock,
    ILogger<AlertMonitor> log) : BackgroundService
{
    private readonly Dictionary<string, DateTimeOffset> _since = []; // durational conditions
    private readonly DateTimeOffset _started = clock.GetUtcNow();
    private readonly SemaphoreSlim _evaluating = new(1, 1);

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            // read each time: the interval can be changed on the Settings page
            await Task.Delay(TimeSpan.FromSeconds(Math.Max(0.1, settings.Current.CheckIntervalSeconds)), clock, stoppingToken);
            try
            {
                await EvaluateAsync(stoppingToken);
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                log.LogWarning(ex, "Alert check failed");
            }
        }
    }

    /// <summary>One check: raise new alerts, clear those whose condition ended.</summary>
    public async Task EvaluateAsync(CancellationToken ct = default)
    {
        await _evaluating.WaitAsync(ct);
        try
        {
            var now = clock.GetUtcNow();
            var (conditions, frozen) = await ConditionsAsync(now, ct);
            using var scope = scopes.CreateScope();
            var db = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
            var active = await db.Alerts.Where(a => a.ClearedAt == null).ToListAsync(ct);
            var changed = new List<AlertRecord>();
            foreach (var c in conditions.Where(c => active.All(a => a.ConditionKey != c.Key)))
            {
                var alert = new AlertRecord
                {
                    ConditionKey = c.Key, Type = c.Type, Severity = c.Severity, PipelineId = c.PipelineId,
                    CameraId = c.CameraId, TableId = c.TableId, Message = c.Message, RaisedAt = now,
                };
                db.Alerts.Add(alert);
                changed.Add(alert);
            }
            foreach (var alert in active)
            {
                var keep = conditions.Any(c => c.Key == alert.ConditionKey)
                    || (alert.Type != "link_lost" && frozen.Contains(alert.PipelineId));
                if (!keep)
                {
                    alert.ClearedAt = now;
                    changed.Add(alert);
                }
                else if (conditions.FirstOrDefault(c => c.Key == alert.ConditionKey) is { } c && c.Message != alert.Message)
                {
                    alert.Message = c.Message; // e.g. the minutes waited so far
                }
            }
            await db.SaveChangesAsync(ct);
            foreach (var alert in changed)
            {
                log.LogInformation("Alert {State}: {Message}", alert.ClearedAt is null ? "raised" : "cleared", alert.Message);
                await PublishAsync(alert);
            }
        }
        finally
        {
            _evaluating.Release();
        }
    }

    private async Task<(List<AlertCondition> Conditions, HashSet<string> Frozen)> ConditionsAsync(
        DateTimeOffset now, CancellationToken ct)
    {
        var conditions = new List<AlertCondition>();
        var frozen = new HashSet<string>();
        var seen = new HashSet<string>();
        var o = settings.Current;
        if (!o.Enabled)
        {
            _since.Clear();
            return (conditions, frozen); // all off: every active alert clears
        }
        var known = (await cameras.AllAsync(ct)).Select(c => c.PipelineId).ToHashSet();
        foreach (var pipeline in keys.PipelineIds)
        {
            var live = links.GetLive(pipeline);
            if (!known.Contains(pipeline) && live is null)
            {
                continue; // never seen: nothing to lose
            }
            var age = live is null ? double.PositiveInfinity : (now - live.ReceivedAt).TotalSeconds;
            if (!links.IsLinked(pipeline) || age > o.LinkLostSeconds)
            {
                // down: its live state is stale (alerts kept as they are). Raised only once nothing
                // has arrived for LinkLostSeconds, so a brief reconnect is not an alert.
                frozen.Add(pipeline);
                // nothing since the server started: pipelines get LinkLostSeconds to connect
                var down = Lasted($"link_lost|{pipeline}", now, 0, seen) ?? 0;
                var silent = live is null ? (now - _started).TotalSeconds : Math.Max(down, age);
                if (o.LinkLostEnabled && silent >= o.LinkLostSeconds)
                {
                    var since = live is null ? "since the server started" : $"for {Minutes(silent)}";
                    conditions.Add(new($"link_lost|{pipeline}", "link_lost", "critical", pipeline, null, null,
                        $"Pipeline {pipeline}: no connection {since}"));
                }
                continue;
            }
            foreach (var camera in Cameras(live!.State))
            {
                var cameraId = camera.TryGetProperty("camera_id", out var id) ? id.GetString() ?? "" : "";
                var status = Text(camera, "camera_status");
                if (o.CameraOfflineEnabled && status is not null && status != "connected" && status != "starting"
                    && Lasted($"camera_offline|{pipeline}|{cameraId}", now, o.CameraOfflineSeconds, seen) is { } offline)
                {
                    conditions.Add(new($"camera_offline|{pipeline}|{cameraId}", "camera_offline", "critical", pipeline,
                        cameraId, null, $"Camera {cameraId}: {status} for {Minutes(offline)}"));
                }
                if (o.OverCapacityEnabled && camera.TryGetProperty("capacity", out var cap) && cap.ValueKind == JsonValueKind.Object
                    && Text(cap, "status") == "over_capacity"
                    && Lasted($"over_capacity|{pipeline}|{cameraId}", now, o.OverCapacityMinutes * 60, seen) is { } over)
                {
                    conditions.Add(new($"over_capacity|{pipeline}|{cameraId}", "over_capacity", "warning", pipeline,
                        cameraId, null, $"Camera {cameraId}: more people than seats for {Minutes(over)}"));
                }
                if (!camera.TryGetProperty("tables", out var tables) || tables.ValueKind != JsonValueKind.Array)
                {
                    continue;
                }
                var frame = camera.TryGetProperty("timestamp", out var ts) && ts.ValueKind == JsonValueKind.String
                    ? DateTimeOffset.Parse(ts.GetString()!) : (DateTimeOffset?)null;
                foreach (var table in tables.EnumerateArray())
                {
                    var tableId = Text(table, "table") ?? "";
                    var state = Text(table, "state");
                    var stateSeconds = table.TryGetProperty("state_seconds", out var s) && s.ValueKind == JsonValueKind.Number
                        ? s.GetDouble() + age : 0;
                    if (o.NeedsCleaningEnabled && state == "needs_cleaning" && stateSeconds >= o.NeedsCleaningMinutes * 60)
                    {
                        conditions.Add(new($"needs_cleaning|{pipeline}|{cameraId}|{tableId}", "needs_cleaning", "warning",
                            pipeline, cameraId, tableId, $"Table {tableId} has waited {Minutes(stateSeconds)} for cleaning"));
                    }
                    if (o.LongOccupancyEnabled && state is "occupied" or "away" && frame is not null
                        && Text(table, "session_start") is { } start
                        && (frame.Value - DateTimeOffset.Parse(start)).TotalSeconds + age is var session
                        && session >= o.LongOccupancyMinutes * 60)
                    {
                        conditions.Add(new($"long_occupancy|{pipeline}|{cameraId}|{tableId}", "long_occupancy", "warning",
                            pipeline, cameraId, tableId, $"Table {tableId} occupied for {Minutes(session)}"));
                    }
                }
            }
        }
        foreach (var key in _since.Keys.Where(k => !seen.Contains(k)).ToList())
        {
            _since.Remove(key); // the condition ended: its duration starts again next time
        }
        return (conditions, frozen);
    }

    /// <summary>Seconds a durational condition has lasted, if at least <paramref name="threshold"/>.</summary>
    private double? Lasted(string key, DateTimeOffset now, double threshold, HashSet<string> seen)
    {
        seen.Add(key);
        if (!_since.TryGetValue(key, out var since))
        {
            _since[key] = since = now;
        }
        var lasted = (now - since).TotalSeconds;
        return lasted >= threshold ? lasted : null;
    }

    private async Task PublishAsync(AlertRecord alert)
    {
        var groups = new List<string> { LiveHub.AllGroup };
        if (alert.CameraId is not null && await cameras.GetAsync(alert.PipelineId, alert.CameraId) is { } camera)
        {
            groups.Add(LiveHub.BranchGroup(camera.BranchId));
        }
        else
        {
            groups.AddRange((await cameras.AllAsync()).Where(c => c.PipelineId == alert.PipelineId)
                .Select(c => LiveHub.BranchGroup(c.BranchId)).Distinct());
        }
        try
        {
            await hub.Clients.Groups(groups).SendAsync("alert", AlertsApi.Describe(alert));
        }
        catch (Exception ex)
        {
            log.LogWarning(ex, "Could not publish an alert");
        }
    }

    private static IEnumerable<JsonElement> Cameras(JsonElement state) =>
        state.TryGetProperty("cameras", out var list) && list.ValueKind == JsonValueKind.Array
            ? list.EnumerateArray() : [];

    private static string? Text(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;

    private static string Minutes(double seconds) =>
        seconds < 120 ? $"{Math.Round(seconds)} s" : $"{Math.Round(seconds / 60)} min";
}

public static class AlertsApi
{
    public static void MapAlerts(this IEndpointRouteBuilder app)
    {
        var alerts = app.MapGroup("/api/v1/alerts").RequireAuthorization(Auth.SignedIn);

        alerts.MapGet("/", async (bool? active, int? limit, ClaimsPrincipal user, CameraDirectory cameras,
            ServerDbContext db, CancellationToken ct) =>
        {
            var query = db.Alerts.AsNoTracking();
            if (active ?? true)
            {
                query = query.Where(a => a.ClearedAt == null);
            }
            var rows = await query.OrderByDescending(a => a.RaisedAt).ThenByDescending(a => a.Id)
                .Take(Math.Clamp(limit ?? 100, 1, 1000)).ToListAsync(ct);
            var visible = new List<JsonObject>();
            foreach (var a in rows)
            {
                if (await VisibleAsync(user, cameras, a, ct))
                {
                    visible.Add(Describe(a));
                }
            }
            return Results.Json(visible, ContractJson.Options);
        });

        alerts.MapPost("/{id:long}/acknowledge", async (long id, ClaimsPrincipal user, CameraDirectory cameras,
            ServerDbContext db, TimeProvider clock, CancellationToken ct) =>
        {
            var alert = await db.Alerts.FindAsync([id], ct);
            if (alert is null || !await VisibleAsync(user, cameras, alert, ct))
            {
                return EventsEndpoint.Error(404, "alert_not_found", $"No alert {id}");
            }
            var branch = alert.CameraId is null ? null : (await cameras.GetAsync(alert.PipelineId, alert.CameraId))?.BranchId;
            var allowed = branch is null ? Access.IsAdmin(user) || user.IsInRole(Roles.Manager) : Access.CanCommand(user, branch);
            if (!allowed)
            {
                return EventsEndpoint.Error(403, "forbidden", "Acknowledging needs the admin or manager role");
            }
            alert.AcknowledgedAt ??= clock.GetUtcNow();
            alert.AcknowledgedBy ??= user.Identity?.Name;
            await db.SaveChangesAsync(ct);
            return Results.Json(Describe(alert), ContractJson.Options);
        });
    }

    private static async Task<bool> VisibleAsync(ClaimsPrincipal user, CameraDirectory cameras, AlertRecord a, CancellationToken ct)
    {
        if (Access.SeesAll(user))
        {
            return true;
        }
        if (a.CameraId is not null)
        {
            return Access.CanSee(user, await cameras.GetAsync(a.PipelineId, a.CameraId, ct));
        }
        return (await cameras.AllAsync(ct)).Any(c => c.PipelineId == a.PipelineId && Access.CanSee(user, c.BranchId));
    }

    public static JsonObject Describe(AlertRecord a) => new()
    {
        ["id"] = a.Id, ["type"] = a.Type, ["severity"] = a.Severity, ["message"] = a.Message,
        ["pipeline_id"] = a.PipelineId, ["camera_id"] = a.CameraId, ["table_id"] = a.TableId,
        ["raised_at"] = a.RaisedAt, ["cleared_at"] = a.ClearedAt, ["acknowledged_at"] = a.AcknowledgedAt,
        ["acknowledged_by"] = a.AcknowledgedBy, ["active"] = a.ClearedAt is null,
    };
}
