// Live updates to browsers (Module 3.12): a SignalR hub at /hubs/live.
//
// Messages (JSON, snake_case):
//   "live"     { pipeline_id, received_at, camera }  — a camera's live state as the pipeline
//              sent it (the /ws/live camera object: status, people, capacity, tables, ...)
//   "pipeline" { pipeline_id, linked, at }           — a pipeline connected or its link ended
// A user receives only the cameras of their branches (admins and "*": all).

using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.SignalR;

namespace RestaurantServer.Api;

[Authorize(Policy = Auth.SignedIn)]
public sealed class LiveHub : Hub
{
    public const string Path = "/hubs/live";
    public const string AllGroup = "all";

    public static string BranchGroup(string branch) => $"branch:{branch}";

    public override async Task OnConnectedAsync()
    {
        var user = Context.User!;
        if (Access.SeesAll(user))
        {
            await Groups.AddToGroupAsync(Context.ConnectionId, AllGroup);
        }
        else
        {
            foreach (var claim in user.FindAll(Access.BranchClaim))
            {
                await Groups.AddToGroupAsync(Context.ConnectionId, BranchGroup(claim.Value));
            }
        }
        await base.OnConnectedAsync();
    }
}

public sealed class LiveBroadcaster(IHubContext<LiveHub> hub, CameraDirectory cameras, ILogger<LiveBroadcaster> log)
{
    public async Task PublishLiveAsync(string pipelineId, JsonElement state, DateTimeOffset receivedAt)
    {
        if (!state.TryGetProperty("cameras", out var list) || list.ValueKind != JsonValueKind.Array)
        {
            return;
        }
        foreach (var camera in list.EnumerateArray())
        {
            var cameraId = camera.TryGetProperty("camera_id", out var id) ? id.GetString() : null;
            if (cameraId is null)
            {
                continue;
            }
            var entry = await cameras.GetAsync(pipelineId, cameraId);
            var payload = new JsonObject
            {
                ["pipeline_id"] = pipelineId,
                ["received_at"] = receivedAt,
                ["camera"] = JsonNode.Parse(camera.GetRawText()),
            };
            await SendAsync("live", payload, Groups(entry));
        }
    }

    public async Task PublishPipelineAsync(string pipelineId, bool linked)
    {
        var branches = (await cameras.AllAsync())
            .Where(c => c.PipelineId == pipelineId).Select(c => LiveHub.BranchGroup(c.BranchId));
        var payload = new JsonObject
        {
            ["pipeline_id"] = pipelineId,
            ["linked"] = linked,
            ["at"] = DateTimeOffset.UtcNow,
        };
        await SendAsync("pipeline", payload, [LiveHub.AllGroup, .. branches.Distinct()]);
    }

    private static List<string> Groups(CameraEntry? camera) => camera is null
        ? [LiveHub.AllGroup]
        : [LiveHub.AllGroup, LiveHub.BranchGroup(camera.BranchId)];

    private async Task SendAsync(string method, JsonObject payload, IReadOnlyList<string> groups)
    {
        try
        {
            await hub.Clients.Groups(groups).SendAsync(method, payload);
        }
        catch (Exception ex) // a browser problem never disturbs the pipeline's link
        {
            log.LogWarning(ex, "Could not publish {Method}", method);
        }
    }
}
