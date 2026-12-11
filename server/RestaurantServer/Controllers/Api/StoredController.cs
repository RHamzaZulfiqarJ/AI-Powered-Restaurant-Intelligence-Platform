// What the server stored for a pipeline, message by message (Module 3.16): for comparing the
// server with the pipeline's own history after an outage (scripts/integration/compare_history.py).
//
//   GET /api/v1/pipelines/{pipelineId}/stored/{type}?after_id=&limit=     admin only
//
// type: camera, run, session, hourly_metrics, layout_version, state_change, party_size_change,
// camera_health. Rows in id order, in pages (next_after_id while truncated).

using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Data;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1/pipelines/{pipelineId}/stored")]
[Authorize(Policy = Auth.Admins)]
public sealed class StoredController(ServerDbContext db) : ControllerBase
{
    public const int DefaultLimit = 5000;
    public const int MaxLimit = 20000;

    private static readonly Dictionary<string, Func<ServerDbContext, IQueryable<StoredMessage>>> Types = new()
    {
        ["camera"] = d => d.Cameras,
        ["run"] = d => d.Runs,
        ["session"] = d => d.Sessions,
        ["hourly_metrics"] = d => d.HourlyMetrics,
        ["layout_version"] = d => d.LayoutVersions,
        ["state_change"] = d => d.StateChanges,
        ["party_size_change"] = d => d.PartySizeChanges,
        ["camera_health"] = d => d.CameraHealth,
    };

    [HttpGet("{type}")]
    public async Task<IResult> Get(string pipelineId, string type, [FromQuery(Name = "after_id")] long? afterId,
        [FromQuery] int? limit, CancellationToken ct)
    {
        if (!Types.TryGetValue(type, out var set))
        {
            return ApiResults.Error(404, "unknown_type", $"No message type '{type}' ({string.Join(", ", Types.Keys)})");
        }
        var take = Math.Clamp(limit ?? DefaultLimit, 1, MaxLimit);
        var after = afterId ?? 0;
        var rows = await set(db).AsNoTracking()
            .Where(x => x.PipelineId == pipelineId && x.Id > after)
            .OrderBy(x => x.Id).Take(take + 1).ToListAsync(ct);
        var truncated = rows.Count > take;
        if (truncated)
        {
            rows.RemoveAt(rows.Count - 1);
        }
        return ApiResults.Json(new
        {
            pipeline_id = pipelineId,
            type,
            count = rows.Count,
            truncated,
            next_after_id = truncated ? rows[^1].Id : (long?)null,
            items = rows.Cast<object>().ToList(), // every column of the stored row (snake_case)
        });
    }
}
