// Development routes (Server:EnableDevApi; on in Development and in the tests only, 404
// otherwise): see what arrived, read stored rows, send commands without a sign-in.

using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.Filters;
using Microsoft.EntityFrameworkCore;
using System.Text.Json;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Models;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers;

/// <summary>404 unless Server:EnableDevApi is true.</summary>
public sealed class DevOnlyAttribute : Attribute, IResourceFilter
{
    public void OnResourceExecuting(ResourceExecutingContext context)
    {
        var config = context.HttpContext.RequestServices.GetRequiredService<IConfiguration>();
        if (!config.GetValue("Server:EnableDevApi", false))
        {
            context.Result = new NotFoundResult();
        }
    }

    public void OnResourceExecuted(ResourceExecutedContext context)
    {
    }
}

[Route("api/dev")]
[DevOnly]
[ApiExplorerSettings(IgnoreApi = true)]
public sealed class DevController(PipelineKeys keys, LinkRegistry links, ServerDbContext db) : ControllerBase
{
    [HttpGet("pipelines")]
    public async Task<IResult> Pipelines(CancellationToken ct)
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
    }

    [HttpGet("pipelines/{id}/live")]
    public IResult Live(string id) =>
        links.GetLive(id) is { } live
            ? Results.Json(new { received_at = live.ReceivedAt, state = live.State }, ContractJson.Options)
            : ApiResults.Error(404, "no_live_state", $"No live state from '{id}' yet");

    [HttpGet("pipelines/{id}/state-changes")]
    public async Task<IResult> StateChanges(string id, [FromQuery] int? limit, CancellationToken ct)
    {
        var rows = await db.StateChanges.Where(x => x.PipelineId == id)
            .OrderByDescending(x => x.Id).Take(Math.Clamp(limit ?? 20, 1, 500)).ToListAsync(ct);
        return Results.Json(rows, ContractJson.Options);
    }

    /// <summary>The stored rows of one table, for the acceptance tests (the database may be any SQL Server).</summary>
    [HttpGet("tables/{name}")]
    public async Task<IResult> Table(string name, [FromQuery(Name = "pipeline_id")] string? pipelineId, CancellationToken ct)
    {
        if (!Tables.TryGetValue(name, out var rows))
        {
            return ApiResults.Error(404, "unknown_table", $"No table '{name}' ({string.Join(", ", Tables.Keys)})");
        }
        return Results.Json(await rows(db, pipelineId, ct), RowJson);
    }

    [HttpPost("pipelines/{id}/commands")]
    public async Task<IResult> Command(string id, [FromBody] DevCommandRequest? request, CancellationToken ct)
    {
        if (request is null || !CommandMessage.Names.Contains(request.Name))
        {
            return ApiResults.Error(400, "unknown_command", $"Unknown command '{request?.Name}'");
        }
        if (!links.IsLinked(id))
        {
            return ApiResults.Error(409, "no_link", $"Pipeline '{id}' is not connected");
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
            return ApiResults.Error(504, "timeout", "No answer within 60 s");
        }
        catch (LinkClosedException ex)
        {
            return ApiResults.Error(409, "link_closed", ex.Message);
        }
        catch (InvalidOperationException ex)
        {
            return ApiResults.Error(409, "no_link", ex.Message);
        }
    }

    private static readonly JsonSerializerOptions RowJson = new(JsonSerializerDefaults.General); // column names as they are

    private static Func<ServerDbContext, string?, CancellationToken, Task<List<object>>> Rows<T>(
        Func<ServerDbContext, IQueryable<T>> set, Func<T, string> pipeline) where T : class =>
        async (db, id, ct) => (await set(db).AsNoTracking().ToListAsync(ct))
            .Where(x => id is null || pipeline(x) == id).Cast<object>().ToList();

    private static readonly Dictionary<string, Func<ServerDbContext, string?, CancellationToken, Task<List<object>>>> Tables =
        new(StringComparer.OrdinalIgnoreCase)
        {
            ["Cameras"] = Rows(db => db.Cameras, x => x.PipelineId),
            ["Runs"] = Rows(db => db.Runs, x => x.PipelineId),
            ["Sessions"] = Rows(db => db.Sessions, x => x.PipelineId),
            ["HourlyMetrics"] = Rows(db => db.HourlyMetrics, x => x.PipelineId),
            ["LayoutVersions"] = Rows(db => db.LayoutVersions, x => x.PipelineId),
            ["StateChanges"] = Rows(db => db.StateChanges, x => x.PipelineId),
            ["PartySizeChanges"] = Rows(db => db.PartySizeChanges, x => x.PipelineId),
            ["CameraHealth"] = Rows(db => db.CameraHealth, x => x.PipelineId),
            ["Alerts"] = Rows(db => db.Alerts, x => x.PipelineId),
            ["CommandLog"] = Rows(db => db.CommandLog, x => x.PipelineId),
        };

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
