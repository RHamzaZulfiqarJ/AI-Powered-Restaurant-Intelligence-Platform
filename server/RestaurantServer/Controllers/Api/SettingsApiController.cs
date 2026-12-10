// Alert settings changed in the browser (Module 3.15); the logic is Services/AlertSettings.
//
//   GET    /api/v1/settings/alerts   values, defaults, and how to show each (signed in)
//   PUT    /api/v1/settings/alerts   change some values (admin): checked, stored, applied at once
//   DELETE /api/v1/settings/alerts   back to the defaults (admin)

using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1/settings/alerts")]
[Authorize(Policy = Auth.SignedIn)]
public sealed class SettingsApiController(AlertSettings alerts, AlertMonitor monitor, ServerDbContext db, TimeProvider clock)
    : ControllerBase
{
    [HttpGet]
    public IResult Get() => Describe();

    [HttpPut]
    [Authorize(Policy = Auth.Admins)]
    public async Task<IResult> Put([FromBody] JsonObject? changes, [FromServices] ILogger<AlertSettings> log, CancellationToken ct)
    {
        if (changes is null)
        {
            return ApiResults.Error(400, "invalid_request", "Send the settings to change as a JSON object");
        }
        if (AlertSettings.Check(changes) is { Count: > 0 } problems)
        {
            return Results.Json(new
            {
                error = new { code = "invalid_settings", message = string.Join("; ", problems.Values), fields = problems },
            }, ContractJson.Options, statusCode: 422);
        }
        var next = alerts.Merge(changes, alerts.Current);
        var stored = alerts.Changes(next);
        var now = clock.GetUtcNow();
        await SaveAsync(stored, now, User.Identity?.Name, ct);
        alerts.Apply(stored, now, User.Identity?.Name);
        log.LogInformation("{User} changed alert settings: {Changes}", User.Identity?.Name, changes.ToJsonString());
        await monitor.EvaluateAsync(ct); // the effect is visible at once
        return Describe();
    }

    [HttpDelete]
    [Authorize(Policy = Auth.Admins)]
    public async Task<IResult> Reset(CancellationToken ct)
    {
        if (await db.Settings.FindAsync([AlertSettings.StoreKey], ct) is { } row)
        {
            db.Settings.Remove(row);
            await db.SaveChangesAsync(ct);
        }
        alerts.Apply([], clock.GetUtcNow(), User.Identity?.Name);
        await monitor.EvaluateAsync(ct);
        return Describe();
    }

    private async Task SaveAsync(JsonObject stored, DateTimeOffset at, string? by, CancellationToken ct)
    {
        var row = await db.Settings.FindAsync([AlertSettings.StoreKey], ct);
        if (row is null)
        {
            row = new SettingRecord { Key = AlertSettings.StoreKey };
            db.Settings.Add(row);
        }
        row.ValueJson = stored.ToJsonString();
        row.UpdatedAt = at;
        row.UpdatedBy = by;
        await db.SaveChangesAsync(ct);
    }

    private IResult Describe() => Results.Json(new
    {
        values = AlertSettings.ToJson(alerts.Current),
        defaults = AlertSettings.ToJson(alerts.Defaults),
        changed = alerts.Changes(alerts.Current).Select(kv => kv.Key).ToList(),
        fields = AlertSettings.Fields,
        updated_at = alerts.UpdatedAt,
        updated_by = alerts.UpdatedBy,
        can_edit = Access.IsAdmin(User),
    }, ContractJson.Options);
}
