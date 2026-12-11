// Cameras (Modules 3.12–3.15), for signed-in users, filtered to their branches.
//
//   GET  /api/v1/cameras
//   GET  /api/v1/cameras/{id}?pipeline_id=
//   GET  /api/v1/cameras/{id}/health?limit=           newest first
//   GET  /api/v1/cameras/{id}/layout                  the editor's data (3.15)
//   POST /api/v1/cameras/{id}/commands { name, args } admin or manager of the branch; recorded

using System.Text.Json;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Models;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1/cameras")]
[Authorize(Policy = Auth.SignedIn)]
public sealed class CamerasController(CameraDirectory cameras, LinkRegistry links, ServerDbContext db) : ControllerBase
{
    [HttpGet]
    public async Task<IResult> List(CancellationToken ct)
    {
        var list = (await cameras.AllAsync(ct)).Where(c => Access.CanSee(User, c)).Select(c => ApiResults.DescribeCamera(c, links));
        return ApiResults.Json(list);
    }

    [HttpGet("{cameraId}")]
    public async Task<IResult> Get(string cameraId, [FromQuery(Name = "pipeline_id")] string? pipelineId)
    {
        var (camera, problem) = await ApiResults.ResolveCameraAsync(cameras, User, cameraId, pipelineId);
        return camera is null ? problem! : ApiResults.Json(ApiResults.DescribeCamera(camera, links));
    }

    [HttpGet("{cameraId}/health")]
    public async Task<IResult> Health(string cameraId, [FromQuery(Name = "pipeline_id")] string? pipelineId,
        [FromQuery] int? limit, CancellationToken ct)
    {
        var (camera, problem) = await ApiResults.ResolveCameraAsync(cameras, User, cameraId, pipelineId);
        if (camera is null)
        {
            return problem!;
        }
        var rows = await db.CameraHealth.AsNoTracking()
            .Where(x => x.PipelineId == camera.PipelineId && x.CameraId == camera.CameraId)
            .OrderByDescending(x => x.At).ThenByDescending(x => x.Id)
            .Take(Math.Clamp(limit ?? 30, 1, 500))
            .Select(x => new { x.At, x.Status, x.Fps, x.LatencyMs })
            .ToListAsync(ct);
        return ApiResults.Json(rows); // newest first: the camera's status, processing rate and delay
    }

    [HttpGet("{cameraId}/layout")]
    public async Task<IResult> Layout(string cameraId, [FromQuery(Name = "pipeline_id")] string? pipelineId, CancellationToken ct)
    {
        var (camera, problem) = await ApiResults.ResolveCameraAsync(cameras, User, cameraId, pipelineId);
        if (camera is null)
        {
            return problem!;
        }
        var current = await LayoutQueries.CurrentAsync(db, links, camera, ct);
        var automatic = await LayoutQueries.Versions(db, camera).Where(x => x.Source == "automatic").FirstOrDefaultAsync(ct);
        var changes = await db.CommandLog.AsNoTracking()
            .Where(x => x.PipelineId == camera.PipelineId && x.CameraId == camera.CameraId
                        && LayoutQueries.LayoutCommands.Contains(x.Name))
            .OrderByDescending(x => x.At).ThenByDescending(x => x.Id).Take(20)
            .ToListAsync(ct);
        return ApiResults.Json(new
        {
            pipeline_id = camera.PipelineId,
            camera_id = camera.CameraId,
            name = camera.Name,
            can_edit = Access.CanCommand(User, camera.BranchId),
            current = LayoutQueries.Describe(current),
            automatic = LayoutQueries.Describe(automatic),
            changes = changes.Select(c => new
            {
                at = c.At, user = c.UserName, command = c.Name, status = c.Status, code = c.Code,
                message = c.Message, layout_hash = c.LayoutHash,
            }),
        });
    }

    [HttpPost("{cameraId}/commands")]
    public async Task<IResult> Command(string cameraId, [FromQuery(Name = "pipeline_id")] string? pipelineId,
        [FromBody] CameraCommandRequest? request, [FromServices] ILoggerFactory logs, [FromServices] TimeProvider clock,
        CancellationToken ct)
    {
        var (camera, problem) = await ApiResults.ResolveCameraAsync(cameras, User, cameraId, pipelineId);
        if (camera is null)
        {
            return problem!;
        }
        if (!Access.CanCommand(User, camera.BranchId))
        {
            return ApiResults.Error(403, "forbidden", "Commands need the admin or manager role for this branch");
        }
        if (request is null)
        {
            return ApiResults.Error(400, "invalid_request", "Send { name, args }");
        }
        // status and camera_sources are for the server; addresses go through /api/v1/network-cameras only
        if (!CommandMessage.Names.Contains(request.Name) || request.Name is "status" or "camera_sources"
            || request.Name == NetworkCamerasController.SetAddress)
        {
            return ApiResults.Error(422, "invalid_request", $"Unknown camera command '{request.Name}'");
        }
        var now = DateTimeOffset.UtcNow;
        var command = new CommandMessage
        {
            CommandId = Guid.NewGuid().ToString(), Name = request.Name, CameraId = camera.CameraId,
            Args = request.Args ?? [], IssuedAt = now, ExpiresAt = now.AddMinutes(1),
        };
        logs.CreateLogger("RestaurantServer.Commands").LogInformation(
            "{User} sends {Command} to {Pipeline}/{Camera}", User.Identity?.Name, request.Name, camera.PipelineId, camera.CameraId);
        // every command is recorded: who changed a layout, and with what result (Module 3.15)
        var entry = new CommandLogRecord
        {
            PipelineId = camera.PipelineId, CameraId = camera.CameraId, Name = request.Name,
            UserName = User.Identity?.Name, At = clock.GetUtcNow(),
        };
        IResult answer;
        try
        {
            var result = await links.SendCommandAsync(camera.PipelineId, command, TimeSpan.FromSeconds(60), ct);
            (entry.Status, entry.Code, entry.Message) = (result.Status, result.Code, result.Message);
            if (result.Result is { ValueKind: JsonValueKind.Object } r && r.TryGetProperty("layout_hash", out var h)
                && h.ValueKind == JsonValueKind.String)
            {
                entry.LayoutHash = h.GetString();
            }
            answer = ApiResults.Json(result);
        }
        catch (TimeoutException)
        {
            (entry.Status, entry.Message) = ("timeout", "The pipeline did not answer within 60 s");
            answer = ApiResults.Error(504, "timeout", entry.Message);
        }
        catch (LinkClosedException ex)
        {
            (entry.Status, entry.Message) = ("link_closed", ex.Message);
            answer = ApiResults.Error(409, "link_closed", ex.Message);
        }
        catch (InvalidOperationException ex)
        {
            (entry.Status, entry.Message) = ("not_connected", ex.Message);
            answer = ApiResults.Error(409, "pipeline_not_connected", ex.Message);
        }
        if (request.Name != "reference_picture") // pictures are not changes
        {
            db.CommandLog.Add(entry);
            await db.SaveChangesAsync(CancellationToken.None);
        }
        return answer;
    }
}
