// The state now (Module 3.12): live states, the layouts in use, the pipelines' links.
//
//   GET /api/v1/live?camera_id=
//   GET /api/v1/tables?camera_id=
//   GET /api/v1/pipelines          (admin or manager)

using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Data;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1")]
[Authorize(Policy = Auth.SignedIn)]
public sealed class LiveController(CameraDirectory cameras, LinkRegistry links) : ControllerBase
{
    [HttpGet("live")]
    public async Task<IResult> Live([FromQuery(Name = "camera_id")] string? cameraId)
    {
        var result = new JsonArray();
        int tables = 0, inUse = 0, guests = 0, unknown = 0;
        foreach (var (pipeline, snapshot) in links.AllLive())
        {
            if (!snapshot.State.TryGetProperty("cameras", out var list) || list.ValueKind != JsonValueKind.Array)
            {
                continue;
            }
            foreach (var cam in list.EnumerateArray())
            {
                var id = cam.TryGetProperty("camera_id", out var v) ? v.GetString() : null;
                if (id is null || (cameraId is not null && id != cameraId)
                    || !Access.CanSee(User, await cameras.GetAsync(pipeline, id)))
                {
                    continue;
                }
                var node = JsonNode.Parse(cam.GetRawText())!.AsObject();
                node["pipeline_id"] = pipeline;
                node["received_at"] = snapshot.ReceivedAt;
                if (cam.TryGetProperty("totals", out var t) && t.ValueKind == JsonValueKind.Object)
                {
                    tables += t.GetProperty("tables").GetInt32();
                    inUse += t.GetProperty("in_use").GetInt32();
                    guests += t.GetProperty("guests").GetInt32();
                    unknown += t.GetProperty("unknown").GetInt32();
                }
                result.Add(node);
            }
        }
        return ApiResults.Json(new JsonObject
        {
            ["time"] = DateTimeOffset.UtcNow,
            ["totals"] = new JsonObject { ["tables"] = tables, ["in_use"] = inUse, ["guests"] = guests, ["unknown"] = unknown },
            ["cameras"] = result,
        });
    }

    [HttpGet("tables")]
    public async Task<IResult> Tables([FromQuery(Name = "camera_id")] string? cameraId, [FromServices] ServerDbContext db,
        CancellationToken ct)
    {
        var output = new JsonArray();
        foreach (var cam in (await cameras.AllAsync(ct)).Where(c => Access.CanSee(User, c)
                     && (cameraId is null || c.CameraId == cameraId)))
        {
            var layout = await LayoutQueries.CurrentAsync(db, links, cam, ct); // the one in use (3.15)
            if (layout is not null)
            {
                output.Add(ApiResults.DescribeLayout(cam, layout));
            }
        }
        return ApiResults.Json(output);
    }

    [HttpGet("pipelines")]
    [Authorize(Policy = Auth.Operators)]
    public IResult Pipelines([FromServices] PipelineKeys keys)
    {
        var now = DateTimeOffset.UtcNow;
        return ApiResults.Json(keys.PipelineIds.Select(id =>
        {
            var link = links.Get(id);
            var live = links.GetLive(id);
            return new
            {
                pipeline_id = id,
                linked = link is not null,
                connected_at = link?.ConnectedAt,
                software_version = link?.Hello?.SoftwareVersion,
                live_received_at = live?.ReceivedAt,
                live_age_seconds = live is null ? (double?)null : Math.Round((now - live.ReceivedAt).TotalSeconds, 1),
            };
        }));
    }
}
