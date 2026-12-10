using System.Net;
using System.Net.Http.Json;
using System.Text.Json.Nodes;
using Microsoft.Extensions.DependencyInjection;
using RestaurantServer.Api;
using RestaurantServer.Data;

namespace RestaurantServer.Tests;

/// <summary>Module 3.15: alert settings changed in the browser.</summary>
public class SettingsTests
{
    private const string Route = "/api/v1/settings/alerts";

    private static async Task<HttpClient> Viewer(AlertFactory server, HttpClient admin)
    {
        var made = await admin.PostAsJsonAsync("/api/v1/users",
            new { user_name = "viewer", password = "User-pass-123!", role = "viewer", branches = new[] { "b1" } });
        Assert.Equal(HttpStatusCode.Created, made.StatusCode);
        return await server.SignInAsync("viewer", "User-pass-123!");
    }

    private static HttpContent Body(object value) => JsonContent.Create(value);

    [Fact]
    public async Task Everyone_sees_the_settings_only_admins_change_them()
    {
        using var server = new AlertFactory();
        var admin = await server.SignInAsync();
        var viewer = await Viewer(server, admin);

        var seen = (await viewer.GetFromJsonAsync<JsonObject>(Route))!;
        Assert.False((bool)seen["can_edit"]!);
        Assert.Equal(15, (double)seen["values"]!["link_lost_seconds"]!);
        Assert.Equal(15, (double)seen["defaults"]!["link_lost_seconds"]!);
        Assert.Empty(seen["changed"]!.AsArray());
        var field = seen["fields"]!.AsArray().First(f => (string)f!["key"]! == "link_lost_seconds")!;
        Assert.Equal((5.0, 3600.0, "s"), ((double)field["min"]!, (double)field["max"]!, (string)field["unit"]!));
        // every option of AlertOptions is on the page
        Assert.Equal(AlertSettings.ToJson(new AlertOptions()).Select(kv => kv.Key).Order(),
            seen["fields"]!.AsArray().Select(f => (string)f!["key"]!).Order());

        Assert.Equal(HttpStatusCode.Forbidden, (await viewer.PutAsync(Route, Body(new { link_lost_seconds = 30 }))).StatusCode);
        Assert.Equal(HttpStatusCode.Forbidden, (await viewer.DeleteAsync(Route)).StatusCode);
        Assert.True((bool)(await admin.GetFromJsonAsync<JsonObject>(Route))!["can_edit"]!);
    }

    [Fact]
    public async Task Wrong_values_are_refused_field_by_field()
    {
        using var server = new AlertFactory();
        var admin = await server.SignInAsync();
        var r = await admin.PutAsync(Route, Body(new { link_lost_seconds = 2, enabled = "yes", bogus = 1, needs_cleaning_minutes = "ten" }));
        Assert.Equal(HttpStatusCode.UnprocessableEntity, r.StatusCode);
        var fields = (await Contracts.ReadObject(r))["error"]!["fields"]!.AsObject();
        Assert.Equal(new[] { "bogus", "enabled", "link_lost_seconds", "needs_cleaning_minutes" }, fields.Select(f => f.Key).Order());
        Assert.Contains("Between 5 and 3600", (string)fields["link_lost_seconds"]!);
        Assert.Equal(15, server.Services.GetRequiredService<AlertSettings>().Current.LinkLostSeconds); // nothing applied
    }

    [Fact]
    public async Task A_change_is_stored_applied_at_once_and_kept_after_a_restart()
    {
        var path = Path.Combine(Path.GetTempPath(), $"restaurant-server-test-{Guid.NewGuid():N}.db");
        using (var server = new AlertFactory { DatabasePath = path, KeepDatabase = true })
        {
            var admin = await server.SignInAsync();
            var r = await admin.PutAsync(Route, Body(new { needs_cleaning_minutes = 5, over_capacity_enabled = false }));
            Assert.Equal(HttpStatusCode.OK, r.StatusCode);
            var body = await Contracts.ReadObject(r);
            Assert.Equal(new[] { "needs_cleaning_minutes", "over_capacity_enabled" }, body["changed"]!.AsArray().Select(x => (string)x!).Order());
            Assert.Equal(ServerFactory.AdminUser, (string)body["updated_by"]!);
            var current = server.Services.GetRequiredService<AlertSettings>().Current;
            Assert.Equal((5.0, false, 15.0), (current.NeedsCleaningMinutes, current.OverCapacityEnabled, current.LinkLostSeconds));

            // back to a default value: no longer stored as a change
            await admin.PutAsync(Route, Body(new { over_capacity_enabled = true }));
            using var scope = server.Services.CreateScope();
            var row = scope.ServiceProvider.GetRequiredService<ServerDbContext>().Settings.Single();
            Assert.Equal("""{"needs_cleaning_minutes":5}""", row.ValueJson);
        }
        using var again = new AlertFactory { DatabasePath = path };
        var after = (await (await again.SignInAsync()).GetFromJsonAsync<JsonObject>(Route))!;
        Assert.Equal(5, (double)after["values"]!["needs_cleaning_minutes"]!);
        Assert.Equal(ServerFactory.AdminUser, (string)after["updated_by"]!);
    }

    [Fact]
    public async Task Switching_an_alert_off_clears_it_and_thresholds_take_effect()
    {
        using var server = new AlertFactory();
        var camera = await server.AddCameraAsync();
        server.Connect();
        server.Clock.Advance(TimeSpan.FromSeconds(20));
        server.Live(camera, tables: AlertFactory.Table("A1", "needs_cleaning", 13 * 60));
        await server.Monitor.EvaluateAsync();
        Assert.Equal("needs_cleaning", Assert.Single(await server.AlertsAsync()).Type); // 13 min > 10

        var admin = await server.SignInAsync();
        await admin.PutAsync(Route, Body(new { needs_cleaning_enabled = false })); // checked at once
        Assert.NotNull(Assert.Single(await server.AlertsAsync()).ClearedAt);

        await admin.PutAsync(Route, Body(new { needs_cleaning_enabled = true, needs_cleaning_minutes = 20 }));
        server.Live(camera, tables: AlertFactory.Table("A1", "needs_cleaning", 13 * 60));
        await server.Monitor.EvaluateAsync();
        Assert.Single(await server.AlertsAsync()); // 13 min < 20: nothing new

        await admin.PutAsync(Route, Body(new { enabled = false, needs_cleaning_minutes = 5 }));
        await server.Monitor.EvaluateAsync();
        Assert.Single(await server.AlertsAsync()); // all alerts off

        var reset = await admin.DeleteAsync(Route);
        Assert.Equal(HttpStatusCode.OK, reset.StatusCode);
        Assert.Empty((await Contracts.ReadObject(reset))["changed"]!.AsArray());
        Assert.Equal(10, server.Services.GetRequiredService<AlertSettings>().Current.NeedsCleaningMinutes);
        Assert.Equal(2, (await server.AlertsAsync()).Count); // defaults again: 13 min > 10, raised once more
    }

    [Fact]
    public async Task A_broken_stored_setting_is_ignored_at_start()
    {
        var path = Path.Combine(Path.GetTempPath(), $"restaurant-server-test-{Guid.NewGuid():N}.db");
        using (var first = new AlertFactory { DatabasePath = path, KeepDatabase = true })
        {
            using var scope = first.Services.CreateScope();
            var db = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
            db.Settings.Add(new SettingRecord { Key = AlertSettings.StoreKey, ValueJson = """{"link_lost_seconds": 1}""" });
            await db.SaveChangesAsync();
        }
        using var second = new AlertFactory { DatabasePath = path };
        var admin = await second.SignInAsync(); // started
        Assert.Equal(15, second.Services.GetRequiredService<AlertSettings>().Current.LinkLostSeconds);
    }
}
