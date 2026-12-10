// Settings changed in the browser (Module 3.15). The defaults come from appsettings.json
// (section "Alerts"); the Settings page stores only the values that differ, so a changed
// default in appsettings.json still applies to everything not changed in the browser.
//
//   GET    /api/v1/settings/alerts   values, defaults, and how to show each (signed in)
//   PUT    /api/v1/settings/alerts   change some values (admin): checked, stored, applied at once
//   DELETE /api/v1/settings/alerts   back to the defaults (admin)
//
// The page draws itself from the "fields" list, so a setting added here appears there.

using System.Security.Claims;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Extensions.Options;
using RestaurantServer.Contract;
using RestaurantServer.Data;

namespace RestaurantServer.Api;

/// <summary>How one setting is shown and checked.</summary>
public sealed record SettingField(
    string Key, string Label, string Help, string Kind, string? Unit = null, double? Min = null, double? Max = null,
    double? Step = null, string? Group = null, string? EnabledBy = null);

public sealed class AlertSettings(IOptions<AlertOptions> defaults, ILogger<AlertSettings> log)
{
    public const string StoreKey = "alerts";

    public static readonly IReadOnlyList<SettingField> Fields =
    [
        new("enabled", "Alerts on", "Switch every alert on or off", "bool", Group: "General"),
        new("check_interval_seconds", "Check every", "How often the server looks at the live states", "number",
            "s", 1, 300, 1, "General"),
        new("link_lost_enabled", "Pipeline connection lost", "Nothing arrives from a pipeline", "bool", Group: "link_lost"),
        new("link_lost_seconds", "after", "", "number", "s", 5, 3600, 1, "link_lost", "link_lost_enabled"),
        new("camera_offline_enabled", "Camera offline", "A camera is not connected", "bool", Group: "camera_offline"),
        new("camera_offline_seconds", "after", "", "number", "s", 10, 3600, 5, "camera_offline", "camera_offline_enabled"),
        new("needs_cleaning_enabled", "Table waits for cleaning", "A table stays in Needs cleaning", "bool",
            Group: "needs_cleaning"),
        new("needs_cleaning_minutes", "after", "", "number", "min", 1, 240, 1, "needs_cleaning", "needs_cleaning_enabled"),
        new("long_occupancy_enabled", "Long stay", "A session lasts very long", "bool", Group: "long_occupancy"),
        new("long_occupancy_minutes", "after", "", "number", "min", 10, 720, 5, "long_occupancy", "long_occupancy_enabled"),
        new("over_capacity_enabled", "Over capacity", "More people than seats", "bool", Group: "over_capacity"),
        new("over_capacity_minutes", "after", "", "number", "min", 0.5, 60, 0.5, "over_capacity", "over_capacity_enabled"),
    ];

    private volatile AlertOptions _current = defaults.Value;

    public AlertOptions Current => _current;
    public AlertOptions Defaults => defaults.Value;
    public DateTimeOffset? UpdatedAt { get; private set; }
    public string? UpdatedBy { get; private set; }

    /// <summary>The stored changes, applied at start-up. A broken row is ignored (defaults used).</summary>
    public void Load(ServerDbContext db)
    {
        var row = db.Settings.Find(StoreKey);
        if (row is null)
        {
            return;
        }
        try
        {
            var changes = JsonNode.Parse(row.ValueJson)?.AsObject() ?? [];
            if (Check(changes) is { Count: > 0 } problems)
            {
                log.LogWarning("Stored alert settings ignored: {Problems}", string.Join("; ", problems.Values));
                return;
            }
            Apply(changes, row.UpdatedAt, row.UpdatedBy);
        }
        catch (JsonException ex)
        {
            log.LogWarning(ex, "Stored alert settings ignored");
        }
    }

    public static JsonObject ToJson(AlertOptions options) =>
        JsonSerializer.SerializeToNode(options, ContractJson.Options)!.AsObject();

    /// <summary>The values different from the defaults (what is stored).</summary>
    public JsonObject Changes(AlertOptions options)
    {
        var values = ToJson(options);
        var baseline = ToJson(Defaults);
        var changes = new JsonObject();
        foreach (var (key, value) in values)
        {
            if (!JsonNode.DeepEquals(value, baseline[key]))
            {
                changes[key] = value?.DeepClone();
            }
        }
        return changes;
    }

    /// <summary>The current values with <paramref name="changes"/> on top (not applied).</summary>
    public AlertOptions Merge(JsonObject changes, AlertOptions? onto = null)
    {
        var values = ToJson(onto ?? Defaults);
        foreach (var (key, value) in changes)
        {
            values[key] = value?.DeepClone();
        }
        return values.Deserialize<AlertOptions>(ContractJson.Options)!;
    }

    public void Apply(JsonObject changes, DateTimeOffset? at, string? by)
    {
        _current = Merge(changes);
        UpdatedAt = at;
        UpdatedBy = by;
    }

    /// <summary>Problems per field: unknown names, wrong types, values outside the range.</summary>
    public static Dictionary<string, string> Check(JsonObject changes)
    {
        var problems = new Dictionary<string, string>();
        foreach (var (key, value) in changes)
        {
            var field = Fields.FirstOrDefault(f => f.Key == key);
            if (field is null)
            {
                problems[key] = $"Unknown setting '{key}'";
                continue;
            }
            if (field.Kind == "bool")
            {
                if (value?.GetValueKind() is not (JsonValueKind.True or JsonValueKind.False))
                {
                    problems[key] = $"{field.Label}: on or off (true or false)";
                }
                continue;
            }
            if (value?.GetValueKind() != JsonValueKind.Number)
            {
                problems[key] = $"{field.Label}: a number";
                continue;
            }
            var number = value.GetValue<double>();
            if (number < field.Min || number > field.Max || double.IsNaN(number))
            {
                problems[key] = $"Between {field.Min} and {field.Max} {field.Unit}".TrimEnd();
            }
        }
        return problems;
    }
}

public static class SettingsApi
{
    public static void MapSettings(this IEndpointRouteBuilder app)
    {
        var settings = app.MapGroup("/api/v1/settings/alerts");

        settings.MapGet("/", (ClaimsPrincipal user, AlertSettings alerts) => Describe(alerts, user))
            .RequireAuthorization(Auth.SignedIn);

        settings.MapPut("/", async (JsonObject changes, ClaimsPrincipal user, AlertSettings alerts, AlertMonitor monitor,
            ServerDbContext db, TimeProvider clock, ILogger<AlertSettings> log, CancellationToken ct) =>
        {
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
            await SaveAsync(db, stored, now, user.Identity?.Name, ct);
            alerts.Apply(stored, now, user.Identity?.Name);
            log.LogInformation("{User} changed alert settings: {Changes}", user.Identity?.Name, changes.ToJsonString());
            await monitor.EvaluateAsync(ct); // the effect is visible at once
            return Describe(alerts, user);
        }).RequireAuthorization(Auth.Admins);

        settings.MapDelete("/", async (ClaimsPrincipal user, AlertSettings alerts, AlertMonitor monitor,
            ServerDbContext db, TimeProvider clock, CancellationToken ct) =>
        {
            if (await db.Settings.FindAsync([AlertSettings.StoreKey], ct) is { } row)
            {
                db.Settings.Remove(row);
                await db.SaveChangesAsync(ct);
            }
            alerts.Apply([], clock.GetUtcNow(), user.Identity?.Name);
            await monitor.EvaluateAsync(ct);
            return Describe(alerts, user);
        }).RequireAuthorization(Auth.Admins);
    }

    private static async Task SaveAsync(ServerDbContext db, JsonObject stored, DateTimeOffset at, string? by, CancellationToken ct)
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

    private static IResult Describe(AlertSettings alerts, ClaimsPrincipal user) => Results.Json(new
    {
        values = AlertSettings.ToJson(alerts.Current),
        defaults = AlertSettings.ToJson(alerts.Defaults),
        changed = alerts.Changes(alerts.Current).Select(kv => kv.Key).ToList(),
        fields = AlertSettings.Fields,
        updated_at = alerts.UpdatedAt,
        updated_by = alerts.UpdatedBy,
        can_edit = Access.IsAdmin(user),
    }, ContractJson.Options);
}
