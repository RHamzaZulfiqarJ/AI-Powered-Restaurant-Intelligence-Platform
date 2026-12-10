// Business analytics (Module 3.14): GET /api/v1/analytics/summary?from=&to=&camera_id=&pipeline_id=
// The figures are worked out by Services/AnalyticsCalculator (definitions there).

using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Data;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1/analytics")]
[Authorize(Policy = Auth.SignedIn)]
public sealed class AnalyticsApiController(CameraDirectory cameras, ServerDbContext db, TimeProvider clock) : ControllerBase
{
    [HttpGet("summary")]
    public async Task<IResult> Summary([FromQuery(Name = "pipeline_id")] string? pipeline,
        [FromQuery(Name = "camera_id")] string? cameraId, CancellationToken ct)
    {
        var (range, problem) = AnalyticsCalculator.ParseRange(Request, clock.GetUtcNow());
        if (problem is not null)
        {
            return problem;
        }
        var (from, to) = range;
        pipeline = string.IsNullOrEmpty(pipeline) ? null : pipeline;
        cameraId = string.IsNullOrEmpty(cameraId) ? null : cameraId;
        var visible = (await cameras.AllAsync(ct))
            .Where(x => Access.CanSee(User, x) && (pipeline is null || x.PipelineId == pipeline)
                        && (cameraId is null || x.CameraId == cameraId))
            .ToList();
        if (cameraId is not null && visible.Count == 0)
        {
            return ApiResults.Error(404, "camera_not_found", $"No camera '{cameraId}'");
        }
        var keys = visible.Select(x => $"{x.PipelineId}|{x.CameraId}").ToList();

        var sessions = await db.Sessions.AsNoTracking()
            .Where(s => keys.Contains(s.PipelineId + "|" + s.CameraId) && s.StartedAt >= from && s.StartedAt < to)
            .ToListAsync(ct);
        var hourly = await db.HourlyMetrics.AsNoTracking()
            .Where(h => keys.Contains(h.PipelineId + "|" + h.CameraId) && h.Hour >= from && h.Hour < to)
            .ToListAsync(ct);
        var capacities = await AnalyticsCalculator.CapacitiesAsync(db, keys, ct);
        var timezone = AnalyticsCalculator.Zone(await db.Cameras.AsNoTracking()
            .Where(x => keys.Contains(x.PipelineId + "|" + x.CameraId)).Select(x => x.Timezone).FirstOrDefaultAsync(ct));

        var result = AnalyticsCalculator.Compute(sessions, hourly, capacities, timezone.Zone);
        result["from"] = from;
        result["to"] = to;
        result["timezone"] = timezone.Name;
        result["cameras"] = visible.Select(x => new { pipeline_id = x.PipelineId, camera_id = x.CameraId, name = x.Name }).ToList();
        return ApiResults.Json(result);
    }
}
