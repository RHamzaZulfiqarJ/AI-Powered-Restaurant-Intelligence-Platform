// Development routes (Server:EnableDevApi; on in Development only): see what arrived and
// send commands. Module 3.12 replaces them with the public API, behind a login.

using System.Text.Json;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Ingest;
using RestaurantServer.Link;

namespace RestaurantServer.Dev;

public sealed record CommandRequest(string Name, string? CameraId, Dictionary<string, JsonElement>? Args);

public static class DevApi
{
    public static void MapDevApi(this IEndpointRouteBuilder app)
    {
        var dev = app.MapGroup("/api/dev");

        dev.MapGet("/pipelines", async (PipelineKeys keys, LinkRegistry links, ServerDbContext db, CancellationToken ct) =>
        {
            var list = new List<object>();
            foreach (var id in keys.PipelineIds)
            {
                var live = links.GetLive(id);
                list.Add(new
                {
                    pipeline_id = id,
                    linked = links.IsLinked(id),
                    live_received_at = live?.ReceivedAt,
                    live_messages = live?.Count ?? 0,
                    stored = await CountsAsync(db, id, ct),
                });
            }
            return Results.Json(list, ContractJson.Options);
        });

        dev.MapGet("/pipelines/{id}/live", (string id, LinkRegistry links) =>
            links.GetLive(id) is { } live
                ? Results.Json(new { received_at = live.ReceivedAt, state = live.State }, ContractJson.Options)
                : EventsEndpoint.Error(404, "no_live_state", $"No live state from '{id}' yet"));

        dev.MapGet("/pipelines/{id}/state-changes", async (string id, ServerDbContext db, int? limit, CancellationToken ct) =>
        {
            var rows = await db.StateChanges.Where(x => x.PipelineId == id)
                .OrderByDescending(x => x.Id).Take(Math.Clamp(limit ?? 20, 1, 500)).ToListAsync(ct);
            return Results.Json(rows, ContractJson.Options);
        });

        dev.MapPost("/pipelines/{id}/commands", async (string id, CommandRequest request, LinkRegistry links, CancellationToken ct) =>
        {
            if (!CommandMessage.Names.Contains(request.Name))
            {
                return EventsEndpoint.Error(400, "unknown_command", $"Unknown command '{request.Name}'");
            }
            if (!links.IsLinked(id))
            {
                return EventsEndpoint.Error(409, "no_link", $"Pipeline '{id}' is not connected");
            }
            var now = DateTimeOffset.UtcNow;
            var command = new CommandMessage
            {
                CommandId = Guid.NewGuid().ToString(), Name = request.Name, CameraId = request.CameraId,
                Args = request.Args ?? [], IssuedAt = now, ExpiresAt = now.AddMinutes(1),
            };
            try
            {
                var result = await links.SendCommandAsync(id, command, TimeSpan.FromSeconds(60), ct);
                return Results.Json(result, ContractJson.Options);
            }
            catch (TimeoutException)
            {
                return EventsEndpoint.Error(504, "timeout", "No answer within 60 s");
            }
            catch (LinkClosedException ex)
            {
                return EventsEndpoint.Error(409, "link_closed", ex.Message);
            }
            catch (InvalidOperationException ex)
            {
                return EventsEndpoint.Error(409, "no_link", ex.Message);
            }
        });
    }

    public static async Task<Dictionary<string, int>> CountsAsync(ServerDbContext db, string pipeline, CancellationToken ct) => new()
    {
        ["camera"] = await db.Cameras.CountAsync(x => x.PipelineId == pipeline, ct),
        ["run"] = await db.Runs.CountAsync(x => x.PipelineId == pipeline, ct),
        ["layout_version"] = await db.LayoutVersions.CountAsync(x => x.PipelineId == pipeline, ct),
        ["state_change"] = await db.StateChanges.CountAsync(x => x.PipelineId == pipeline, ct),
        ["party_size_change"] = await db.PartySizeChanges.CountAsync(x => x.PipelineId == pipeline, ct),
        ["session"] = await db.Sessions.CountAsync(x => x.PipelineId == pipeline, ct),
        ["hourly_metrics"] = await db.HourlyMetrics.CountAsync(x => x.PipelineId == pipeline, ct),
        ["camera_health"] = await db.CameraHealth.CountAsync(x => x.PipelineId == pipeline, ct),
    };
}
