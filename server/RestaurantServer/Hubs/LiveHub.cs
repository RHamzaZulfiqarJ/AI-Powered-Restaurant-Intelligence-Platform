// Live updates to browsers (Module 3.12): the SignalR hub at /hubs/live. Messages are
// published by Services/LiveBroadcaster ("live", "pipeline") and Services/AlertMonitor ("alert").
// A user receives only the cameras of their branches (admins and "*": all).

using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.SignalR;
using RestaurantServer.Services;

namespace RestaurantServer.Hubs;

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
