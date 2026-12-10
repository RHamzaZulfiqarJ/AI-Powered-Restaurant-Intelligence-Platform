// Alerts (Module 3.14), raised and cleared by Services/AlertMonitor.
//
//   GET  /api/v1/alerts?active=true|false&limit=      the user's branches; newest first
//   POST /api/v1/alerts/{id}/acknowledge              admin, or a manager of the branch

using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using System.Text.Json.Nodes;
using RestaurantServer.Data;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1/alerts")]
[Authorize(Policy = Auth.SignedIn)]
public sealed class AlertsController(CameraDirectory cameras, ServerDbContext db) : ControllerBase
{
    [HttpGet]
    public async Task<IResult> List([FromQuery] bool? active, [FromQuery] int? limit, CancellationToken ct)
    {
        var query = db.Alerts.AsNoTracking();
        if (active ?? true)
        {
            query = query.Where(a => a.ClearedAt == null);
        }
        var rows = await query.OrderByDescending(a => a.RaisedAt).ThenByDescending(a => a.Id)
            .Take(Math.Clamp(limit ?? 100, 1, 1000)).ToListAsync(ct);
        var visible = new List<JsonObject>();
        foreach (var a in rows)
        {
            if (await AlertQueries.VisibleAsync(User, cameras, a, ct))
            {
                visible.Add(AlertQueries.Describe(a));
            }
        }
        return ApiResults.Json(visible);
    }

    [HttpPost("{id:long}/acknowledge")]
    public async Task<IResult> Acknowledge(long id, [FromServices] TimeProvider clock, CancellationToken ct)
    {
        var alert = await db.Alerts.FindAsync([id], ct);
        if (alert is null || !await AlertQueries.VisibleAsync(User, cameras, alert, ct))
        {
            return ApiResults.Error(404, "alert_not_found", $"No alert {id}");
        }
        var branch = alert.CameraId is null ? null : (await cameras.GetAsync(alert.PipelineId, alert.CameraId))?.BranchId;
        var allowed = branch is null ? Access.IsAdmin(User) || User.IsInRole(Roles.Manager) : Access.CanCommand(User, branch);
        if (!allowed)
        {
            return ApiResults.Error(403, "forbidden", "Acknowledging needs the admin or manager role");
        }
        alert.AcknowledgedAt ??= clock.GetUtcNow();
        alert.AcknowledgedBy ??= User.Identity?.Name;
        await db.SaveChangesAsync(ct);
        return ApiResults.Json(AlertQueries.Describe(alert));
    }
}
