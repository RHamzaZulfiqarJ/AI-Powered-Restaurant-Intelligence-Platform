// Business analytics (Module 3.14): GET /api/v1/analytics/summary?from=&to=&camera_id=&pipeline_id=
// Computed from the stored history, for the cameras the user may see. Definitions:
//
// * sessions        — completed sessions that started in [from, to); "short" ones (likely not
//                     a meal) and abandoned ones are counted separately and left out of times;
// * dining time     — duration_seconds of those sessions, overall and by party size (peak);
// * turnover        — sessions per table-hour observed (sum over tables and hours of the time
//                     the camera saw the table: 3600 − unobserved seconds);
// * time use        — in-use seconds ÷ observed seconds;
// * seat use        — guest-seconds ÷ (table capacity × observed seconds);
// * cleaning delay  — cleaning_delay_seconds of sessions that needed cleaning (mean, 90th pct);
// * heatmap         — time use per weekday × hour in the restaurant's time zone;
// * party fit       — party size against the table's capacity: how often half or more of the
//                     seats stayed empty, and the average empty seats.
//
// A table's capacity is taken from the newest layout version that contains it (automatic
// layouts rename tables when the camera is moved).

using System.Globalization;
using System.Security.Claims;
using System.Text.Json;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Ingest;

namespace RestaurantServer.Api;

public static class Analytics
{
    public static readonly TimeSpan DefaultRange = TimeSpan.FromDays(7);

    public static void MapAnalytics(this IEndpointRouteBuilder app) =>
        app.MapGet("/api/v1/analytics/summary", SummaryAsync).RequireAuthorization(Auth.SignedIn);

    private static async Task<IResult> SummaryAsync(HttpRequest request, ClaimsPrincipal user, CameraDirectory cameras,
        ServerDbContext db, TimeProvider clock, CancellationToken ct)
    {
        var (range, problem) = ParseRange(request, clock.GetUtcNow());
        if (problem is not null)
        {
            return problem;
        }
        var (from, to) = range;
        var pipeline = request.Query["pipeline_id"].ToString() is { Length: > 0 } p ? p : null;
        var cameraId = request.Query["camera_id"].ToString() is { Length: > 0 } c ? c : null;
        var visible = (await cameras.AllAsync(ct))
            .Where(x => Access.CanSee(user, x) && (pipeline is null || x.PipelineId == pipeline)
                        && (cameraId is null || x.CameraId == cameraId))
            .ToList();
        if (cameraId is not null && visible.Count == 0)
        {
            return EventsEndpoint.Error(404, "camera_not_found", $"No camera '{cameraId}'");
        }
        var keys = visible.Select(x => $"{x.PipelineId}|{x.CameraId}").ToList();

        var sessions = await db.Sessions.AsNoTracking()
            .Where(s => keys.Contains(s.PipelineId + "|" + s.CameraId) && s.StartedAt >= from && s.StartedAt < to)
            .ToListAsync(ct);
        var hourly = await db.HourlyMetrics.AsNoTracking()
            .Where(h => keys.Contains(h.PipelineId + "|" + h.CameraId) && h.Hour >= from && h.Hour < to)
            .ToListAsync(ct);
        var capacities = await CapacitiesAsync(db, keys, ct);
        var timezone = Zone(await db.Cameras.AsNoTracking()
            .Where(x => keys.Contains(x.PipelineId + "|" + x.CameraId)).Select(x => x.Timezone).FirstOrDefaultAsync(ct));

        var result = Compute(sessions, hourly, capacities, timezone.Zone);
        result["from"] = from;
        result["to"] = to;
        result["timezone"] = timezone.Name;
        result["cameras"] = visible.Select(x => new { pipeline_id = x.PipelineId, camera_id = x.CameraId, name = x.Name }).ToList();
        return Results.Json(result, ContractJson.Options);
    }

    /// <summary>The figures (pure: no database), for tests with hand-calculated answers.</summary>
    public static Dictionary<string, object?> Compute(
        IReadOnlyList<SessionRecord> sessions, IReadOnlyList<HourlyMetricRecord> hourly,
        IReadOnlyDictionary<(string Pipeline, string Camera, string Table), int> capacities, TimeZoneInfo zone)
    {
        var completed = sessions.Where(s => s.Status == "completed" && !s.Short && s.DurationSeconds is not null).ToList();
        var durations = completed.Select(s => s.DurationSeconds!.Value).ToList();

        var byParty = completed.GroupBy(s => PartyBucket(s.PeakCount)).OrderBy(g => g.Key, StringComparer.Ordinal)
            .Select(g => new
            {
                party = g.Key,
                sessions = g.Count(),
                average_seconds = Round(g.Average(s => s.DurationSeconds!.Value)),
            }).ToList();

        double observed = 0, inUse = 0, guestSeconds = 0, seatSeconds = 0;
        var cells = new Dictionary<(int Day, int Hour), (double Use, double Observed)>();
        foreach (var h in hourly)
        {
            var seen = Math.Max(0, 3600 - h.UnobservedSeconds);
            observed += seen;
            inUse += h.InUseSeconds;
            if (capacities.TryGetValue((h.PipelineId, h.CameraId, h.TableId), out var capacity) && capacity > 0)
            {
                guestSeconds += h.GuestSeconds;
                seatSeconds += capacity * seen;
            }
            var local = TimeZoneInfo.ConvertTime(h.Hour, zone);
            var cell = (((int)local.DayOfWeek + 6) % 7, local.Hour); // Monday = 0
            var (u, o) = cells.GetValueOrDefault(cell);
            cells[cell] = (u + h.InUseSeconds, o + seen);
        }

        var cleaning = sessions.Where(s => s.NeededCleaning && s.CleaningDelaySeconds is not null)
            .Select(s => s.CleaningDelaySeconds!.Value).OrderBy(x => x).ToList();

        var fit = completed.Select(s => (s, capacities.TryGetValue((s.PipelineId, s.CameraId, s.TableId), out var cap) ? cap : 0))
            .Where(x => x.Item2 > 0 && x.s.PeakCount > 0).ToList();

        return new Dictionary<string, object?>
        {
            ["sessions"] = new
            {
                completed = completed.Count,
                short_excluded = sessions.Count(s => s.Status == "completed" && s.Short),
                abandoned = sessions.Count(s => s.Status == "abandoned"),
                open = sessions.Count(s => s.Status == "open"),
                average_seconds = durations.Count > 0 ? Round(durations.Average()) : (double?)null,
                median_seconds = durations.Count > 0 ? Round(Percentile(durations.OrderBy(x => x).ToList(), 0.5)) : (double?)null,
                by_party = byParty,
            },
            ["turnover"] = new
            {
                table_hours_observed = Round(observed / 3600, 2),
                sessions_per_table_hour = observed > 0 ? Round(completed.Count / (observed / 3600), 3) : (double?)null,
            },
            ["utilisation"] = new
            {
                time = observed > 0 ? Round(inUse / observed, 4) : (double?)null,
                seats = seatSeconds > 0 ? Round(guestSeconds / seatSeconds, 4) : (double?)null,
            },
            ["cleaning"] = new
            {
                sessions_needing = cleaning.Count,
                average_delay_seconds = cleaning.Count > 0 ? Round(cleaning.Average()) : (double?)null,
                p90_delay_seconds = cleaning.Count > 0 ? Round(Percentile(cleaning, 0.9)) : (double?)null,
            },
            ["heatmap"] = cells.OrderBy(c => c.Key.Day).ThenBy(c => c.Key.Hour)
                .Select(c => new
                {
                    weekday = c.Key.Day, hour = c.Key.Hour,
                    use = c.Value.Observed > 0 ? Round(c.Value.Use / c.Value.Observed, 4) : (double?)null,
                    observed_hours = Round(c.Value.Observed / 3600, 2),
                }).ToList(),
            ["party_fit"] = new
            {
                sessions_with_capacity = fit.Count,
                half_empty_share = fit.Count > 0 ? Round(fit.Count(x => x.s.PeakCount * 2 <= x.Item2) / (double)fit.Count, 4) : (double?)null,
                average_empty_seats = fit.Count > 0 ? Round(fit.Average(x => Math.Max(0, x.Item2 - x.s.PeakCount)), 2) : (double?)null,
                pairs = fit.GroupBy(x => (party: x.s.PeakCount, capacity: x.Item2))
                    .OrderBy(g => g.Key.capacity).ThenBy(g => g.Key.party)
                    .Select(g => new { g.Key.party, g.Key.capacity, sessions = g.Count() }).ToList(),
            },
        };
    }

    /// <summary>Each table's capacity from the newest layout version that contains it.</summary>
    private static async Task<Dictionary<(string, string, string), int>> CapacitiesAsync(
        ServerDbContext db, List<string> keys, CancellationToken ct)
    {
        var layouts = await db.LayoutVersions.AsNoTracking()
            .Where(l => keys.Contains(l.PipelineId + "|" + l.CameraId))
            .OrderByDescending(l => l.CreatedAt).ThenByDescending(l => l.Id)
            .Select(l => new { l.PipelineId, l.CameraId, l.LayoutJson }).ToListAsync(ct);
        var capacities = new Dictionary<(string, string, string), int>();
        foreach (var layout in layouts) // newest first: the first value seen wins
        {
            using var doc = JsonDocument.Parse(layout.LayoutJson);
            if (!doc.RootElement.TryGetProperty("tables", out var tables))
            {
                continue;
            }
            foreach (var t in tables.EnumerateArray())
            {
                var id = t.GetProperty("id").GetString()!;
                var seats = t.TryGetProperty("seats", out var s) ? s.GetArrayLength() : 0;
                var capacity = t.TryGetProperty("capacity", out var c) && c.ValueKind == JsonValueKind.Number ? c.GetInt32() : seats;
                capacities.TryAdd((layout.PipelineId, layout.CameraId, id), capacity);
            }
        }
        return capacities;
    }

    private static ((DateTimeOffset From, DateTimeOffset To) Range, IResult? Problem) ParseRange(HttpRequest request, DateTimeOffset now)
    {
        DateTimeOffset? Parse(string name, out IResult? problem)
        {
            problem = null;
            var text = request.Query[name].ToString();
            if (text.Length == 0)
            {
                return null;
            }
            if (!PublicApi.HasOffset().IsMatch(text)
                || !DateTimeOffset.TryParse(text, CultureInfo.InvariantCulture, DateTimeStyles.None, out var value))
            {
                problem = EventsEndpoint.Error(422, "invalid_request",
                    $"'{name}' must be ISO 8601 with a time zone, e.g. 2026-12-08T00:00:00+05:00");
                return null;
            }
            return value;
        }
        var to = Parse("to", out var p1) ?? now;
        var from = Parse("from", out var p2) ?? to - DefaultRange;
        if ((p1 ?? p2) is { } problem)
        {
            return (default, problem);
        }
        if (from >= to)
        {
            return (default, EventsEndpoint.Error(422, "invalid_request", "'from' must be before 'to'"));
        }
        if (to - from > TimeSpan.FromDays(366))
        {
            return (default, EventsEndpoint.Error(422, "invalid_request", "At most one year at a time"));
        }
        return ((from, to), null);
    }

    private static (TimeZoneInfo Zone, string Name) Zone(string? name)
    {
        if (name is not null)
        {
            try
            {
                return (TimeZoneInfo.FindSystemTimeZoneById(name), name);
            }
            catch (Exception ex) when (ex is TimeZoneNotFoundException or InvalidTimeZoneException)
            {
            }
        }
        return (TimeZoneInfo.Utc, "UTC");
    }

    public static string PartyBucket(int peak) => peak >= 5 ? "5+" : peak.ToString(CultureInfo.InvariantCulture);

    private static double Percentile(List<double> sorted, double q)
    {
        if (sorted.Count == 1)
        {
            return sorted[0];
        }
        var position = q * (sorted.Count - 1); // linear interpolation between neighbours
        var low = (int)Math.Floor(position);
        var high = Math.Min(low + 1, sorted.Count - 1);
        return sorted[low] + (sorted[high] - sorted[low]) * (position - low);
    }

    private static double Round(double value, int digits = 1) => Math.Round(value, digits, MidpointRounding.AwayFromZero);
}
