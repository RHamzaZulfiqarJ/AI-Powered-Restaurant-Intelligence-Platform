// Network cameras' addresses (Module 3.17), for admins and the managers of a camera's branch.
//
//   GET /api/v1/network-cameras                        the connected pipelines' network cameras,
//                                                      running or not (host:port only)
//   PUT /api/v1/network-cameras/{pipeline}/{camera}    { address, test?, start? }: the pipeline tries
//                                                      the address, keeps it in its .env, restarts
//
// The address may hold a password: it goes to the pipeline and nowhere else. It is not stored,
// not logged and not sent back; the command log records who changed it and the result only.

using System.Text.Json;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Models;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1/network-cameras")]
[Authorize(Policy = Auth.SignedIn)]
public sealed class NetworkCamerasController(LinkRegistry links, ServerDbContext db, ILogger<NetworkCamerasController> log)
    : ControllerBase
{
    public const string SetAddress = "set_camera_address";
    private static readonly TimeSpan ListTimeout = TimeSpan.FromSeconds(10);
    private static readonly TimeSpan SetTimeout = TimeSpan.FromSeconds(90); // a 10 s test, then a restart

    private sealed record Source(
        string PipelineId, string CameraId, string Name, string BranchId, bool Running,
        string? CameraStatus, string? Address, string? Scheme);

    [HttpGet]
    public async Task<IResult> List(CancellationToken ct)
    {
        var all = new List<object>();
        foreach (var pipeline in links.LinkedIds)
        {
            foreach (var s in await SourcesAsync(pipeline, ct))
            {
                if (Access.CanCommand(User, s.BranchId))
                {
                    all.Add(new
                    {
                        pipeline_id = s.PipelineId, camera_id = s.CameraId, name = s.Name, running = s.Running,
                        camera_status = s.CameraStatus, address = s.Address, scheme = s.Scheme,
                    });
                }
            }
        }
        return ApiResults.Json(all);
    }

    [HttpPut("{pipelineId}/{cameraId}")]
    public async Task<IResult> Set(string pipelineId, string cameraId, [FromBody] CameraAddressRequest? request,
        [FromServices] TimeProvider clock, CancellationToken ct)
    {
        if (string.IsNullOrWhiteSpace(request?.Address))
        {
            return ApiResults.Error(400, "invalid_request", "Enter the camera's address");
        }
        if (!links.IsLinked(pipelineId))
        {
            return ApiResults.Error(409, "pipeline_not_connected", "The pipeline is not connected");
        }
        var source = (await SourcesAsync(pipelineId, ct)).FirstOrDefault(s => s.CameraId == cameraId);
        if (source is null || !Access.CanCommand(User, source.BranchId))
        {
            return ApiResults.Error(404, "camera_not_found", "No network camera with this name that you can change");
        }
        var args = new Dictionary<string, JsonElement>
        {
            ["address"] = JsonSerializer.SerializeToElement(request.Address.Trim()),
            ["test"] = JsonSerializer.SerializeToElement(request.Test ?? true),
            ["start"] = JsonSerializer.SerializeToElement(request.Start ?? false),
        };
        var now = DateTimeOffset.UtcNow;
        var command = new CommandMessage
        {
            CommandId = Guid.NewGuid().ToString(), Name = SetAddress, CameraId = cameraId, Args = args,
            IssuedAt = now, ExpiresAt = now.AddMinutes(1),
        };
        log.LogInformation("{User} changes the address of {Pipeline}/{Camera}", User.Identity?.Name, pipelineId, cameraId);
        var entry = new CommandLogRecord
        {
            PipelineId = pipelineId, CameraId = cameraId, Name = SetAddress, UserName = User.Identity?.Name,
            At = clock.GetUtcNow(),
        };
        IResult answer;
        try
        {
            var result = await links.SendCommandAsync(pipelineId, command, SetTimeout, ct);
            (entry.Status, entry.Code, entry.Message) = (result.Status, result.Code, result.Message);
            answer = result.Status == "done"
                ? ApiResults.Json(result.Result ?? JsonSerializer.SerializeToElement(new { }))
                : ApiResults.Error(result.Status == "refused" ? 422 : 502, result.Code ?? "failed",
                    result.Message ?? "The pipeline could not change the address");
        }
        catch (TimeoutException)
        {
            (entry.Status, entry.Message) = ("timeout", "The pipeline did not answer in time");
            answer = ApiResults.Error(504, "timeout", entry.Message);
        }
        catch (Exception ex) when (ex is LinkClosedException or InvalidOperationException)
        {
            (entry.Status, entry.Message) = ("link_closed", "The pipeline disconnected");
            answer = ApiResults.Error(409, "pipeline_not_connected", entry.Message);
        }
        db.CommandLog.Add(entry);
        await db.SaveChangesAsync(CancellationToken.None);
        return answer;
    }

    private async Task<IReadOnlyList<Source>> SourcesAsync(string pipelineId, CancellationToken ct)
    {
        var command = new CommandMessage
        {
            CommandId = Guid.NewGuid().ToString(), Name = "camera_sources", IssuedAt = DateTimeOffset.UtcNow,
        };
        CommandResultMessage result;
        try
        {
            result = await links.SendCommandAsync(pipelineId, command, ListTimeout, ct);
        }
        catch (Exception ex) when (ex is TimeoutException or LinkClosedException or InvalidOperationException)
        {
            return [];
        }
        if (result.Status != "done" || result.Result is not { ValueKind: JsonValueKind.Object } r
            || !r.TryGetProperty("cameras", out var cams) || cams.ValueKind != JsonValueKind.Array)
        {
            return []; // e.g. a 1.0 pipeline: no such command
        }
        return cams.EnumerateArray().Select(c => new Source(
            pipelineId, Str(c, "camera_id") ?? "", Str(c, "name") ?? "", Str(c, "branch_id") ?? "",
            c.TryGetProperty("running", out var run) && run.ValueKind == JsonValueKind.True,
            Str(c, "camera_status"), Str(c, "address"), Str(c, "scheme"))).Where(s => s.CameraId != "").ToList();
    }

    private static string? Str(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
}
