using System.Net;
using System.Net.Http.Json;
using System.Net.WebSockets;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Extensions.DependencyInjection;
using RestaurantServer.Api;
using RestaurantServer.Data;
using RestaurantServer.Link;

namespace RestaurantServer.Tests;

/// <summary>A clock the test moves by hand.</summary>
public sealed class ManualClock(DateTimeOffset start) : TimeProvider
{
    public DateTimeOffset Now { get; set; } = start;
    public override DateTimeOffset GetUtcNow() => Now;
    public void Advance(TimeSpan by) => Now += by;
}

/// <summary>The server with a hand-moved clock; the timer never fires during a test, each check is run by the test.</summary>
public sealed class AlertFactory : ServerFactory
{
    public ManualClock Clock { get; } = new(new DateTimeOffset(2026, 12, 9, 13, 15, 0, TimeSpan.Zero));

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        base.ConfigureWebHost(builder);
        builder.UseSetting("Alerts:CheckIntervalSeconds", "86400"); // checks only when the test runs one
        builder.ConfigureTestServices(services => services.AddSingleton<TimeProvider>(Clock));
    }

    public AlertMonitor Monitor => Services.GetRequiredService<AlertMonitor>();
    public LinkRegistry Links => Services.GetRequiredService<LinkRegistry>();

    public PipelineLink Connect()
    {
        var socket = WebSocket.CreateFromStream(new MemoryStream(), new WebSocketCreationOptions { IsServer = true });
        var link = new PipelineLink(Pipeline, socket);
        Links.Replace(link);
        return link;
    }

    /// <summary>A live state for one camera (the 3.10 live message), received now.</summary>
    public void Live(string camera, string cameraStatus = "connected", string capacity = "full", params JsonObject[] tables)
    {
        var state = new JsonObject
        {
            ["time"] = Clock.Now,
            ["cameras"] = new JsonArray(new JsonObject
            {
                ["camera_id"] = camera,
                ["camera_status"] = cameraStatus,
                ["timestamp"] = Clock.Now,
                ["capacity"] = new JsonObject { ["status"] = capacity },
                ["tables"] = new JsonArray(tables.Select(t => (JsonNode)t.DeepClone()).ToArray()),
            }),
        };
        Links.SetLive(Pipeline, JsonDocument.Parse(state.ToJsonString()).RootElement);
    }

    public static JsonObject Table(string id, string state, double seconds, DateTimeOffset? sessionStart = null) => new()
    {
        ["table"] = id, ["state"] = state, ["state_seconds"] = seconds,
        ["session_start"] = sessionStart?.ToString("O"),
    };

    public Task<List<AlertRecord>> AlertsAsync()
    {
        using var scope = Services.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
        return Task.FromResult(db.Alerts.OrderBy(a => a.Id).ToList());
    }

    public async Task<string> AddCameraAsync(string branch = "b1")
    {
        var batch = Contracts.FreshBatch();
        foreach (var m in batch["messages"]!.AsArray())
        {
            if ((string)m!["type"]! == "camera")
            {
                m["branch_id"] = branch;
            }
        }
        var result = await Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(batch));
        Assert.Equal(HttpStatusCode.OK, result.StatusCode);
        return (string)batch["messages"]![0]!["camera_id"]!;
    }

    public async Task<HttpClient> SignInAsync(string user = AdminUser, string password = AdminPassword)
    {
        var client = CreateClient(new WebApplicationFactoryClientOptions { HandleCookies = true });
        var response = await client.PostAsJsonAsync("/api/v1/auth/login", new { user_name = user, password });
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        return client;
    }
}

/// <summary>Module 3.14: alerts raised, kept, cleared, published and acknowledged.</summary>
public class AlertsTests
{
    private static readonly TimeSpan Grace = TimeSpan.FromSeconds(20); // past LinkLostSeconds after start

    [Fact]
    public async Task Link_lost_is_raised_once_cleared_on_reconnect_and_acknowledged()
    {
        using var server = new AlertFactory();
        await server.AddCameraAsync();
        await server.Monitor.EvaluateAsync();
        Assert.Empty(await server.AlertsAsync()); // just started: pipelines get time to connect

        server.Clock.Advance(Grace);
        await server.Monitor.EvaluateAsync();
        await server.Monitor.EvaluateAsync(); // the same condition: no second alert
        var alerts = await server.AlertsAsync();
        var alert = Assert.Single(alerts); // "other" has no cameras: nothing to lose
        Assert.Equal(("link_lost", "critical", ServerFactory.Pipeline), (alert.Type, alert.Severity, alert.PipelineId));
        Assert.Null(alert.ClearedAt);

        var admin = await server.SignInAsync();
        var active = (await admin.GetFromJsonAsync<JsonArray>("/api/v1/alerts"))!;
        Assert.Equal("link_lost", (string)Assert.Single(active)!["type"]!);

        server.Connect();
        server.Live("cam01");
        server.Clock.Advance(TimeSpan.FromSeconds(1));
        await server.Monitor.EvaluateAsync();
        alert = Assert.Single(await server.AlertsAsync());
        Assert.Equal(server.Clock.Now, alert.ClearedAt);
        Assert.Empty((await admin.GetFromJsonAsync<JsonArray>("/api/v1/alerts?active=true"))!);
        var history = (await admin.GetFromJsonAsync<JsonArray>("/api/v1/alerts?active=false"))!;
        Assert.False((bool)Assert.Single(history)!["active"]!);

        var ack = await admin.PostAsync($"/api/v1/alerts/{alert.Id}/acknowledge", null);
        Assert.Equal(HttpStatusCode.OK, ack.StatusCode);
        var body = await Contracts.ReadObject(ack);
        Assert.Equal(ServerFactory.AdminUser, (string)body["acknowledged_by"]!);
        Assert.Equal(HttpStatusCode.NotFound, (await admin.PostAsync("/api/v1/alerts/999999/acknowledge", null)).StatusCode);
    }

    [Fact]
    public async Task A_live_state_that_stops_arriving_is_a_lost_link()
    {
        using var server = new AlertFactory();
        await server.AddCameraAsync();
        server.Connect();
        server.Clock.Advance(Grace);
        server.Live("cam01");
        await server.Monitor.EvaluateAsync();
        Assert.Empty(await server.AlertsAsync());

        server.Clock.Advance(TimeSpan.FromSeconds(16)); // linked, but silent for longer than LinkLostSeconds
        await server.Monitor.EvaluateAsync();
        Assert.Equal("link_lost", Assert.Single(await server.AlertsAsync()).Type);
    }

    [Fact]
    public async Task Table_and_camera_conditions_are_raised_and_cleared()
    {
        using var server = new AlertFactory();
        var camera = await server.AddCameraAsync();
        server.Connect();
        server.Clock.Advance(Grace);
        var now = server.Clock.Now;
        JsonObject[] bad =
        [
            AlertFactory.Table("A1", "needs_cleaning", 11 * 60),
            AlertFactory.Table("A2", "occupied", 600, now - TimeSpan.FromMinutes(125)),
            AlertFactory.Table("A3", "needs_cleaning", 5 * 60), // not yet long enough
            AlertFactory.Table("A4", "away", 60, now - TimeSpan.FromMinutes(30)),
        ];
        server.Live(camera, "disconnected", "over_capacity", bad);
        await server.Monitor.EvaluateAsync();
        var raised = (await server.AlertsAsync()).Select(a => (a.Type, a.TableId)).ToHashSet();
        Assert.Equal(new HashSet<(string, string?)> { ("needs_cleaning", "A1"), ("long_occupancy", "A2") }, raised);

        // durational: camera offline 60 s, more people than seats 2 min
        server.Clock.Advance(TimeSpan.FromSeconds(61));
        server.Live(camera, "disconnected", "over_capacity", bad);
        await server.Monitor.EvaluateAsync();
        Assert.Contains("camera_offline", (await server.AlertsAsync()).Select(a => a.Type));
        Assert.DoesNotContain("over_capacity", (await server.AlertsAsync()).Select(a => a.Type));
        server.Clock.Advance(TimeSpan.FromSeconds(60));
        server.Live(camera, "disconnected", "over_capacity", bad);
        await server.Monitor.EvaluateAsync();
        var alerts = await server.AlertsAsync();
        Assert.Equal(4, alerts.Count);
        Assert.Contains(alerts, a => a.Type == "over_capacity" && a.CameraId == camera && a.Severity == "warning");
        Assert.All(alerts, a => Assert.Null(a.ClearedAt));

        // everything back to normal: every alert clears
        server.Clock.Advance(TimeSpan.FromSeconds(5));
        server.Live(camera, "connected", "available", AlertFactory.Table("A1", "empty", 30));
        await server.Monitor.EvaluateAsync();
        Assert.All(await server.AlertsAsync(), a => Assert.Equal(server.Clock.Now, a.ClearedAt));
    }

    [Fact]
    public async Task A_brief_reconnect_is_not_an_alert()
    {
        using var server = new AlertFactory();
        var camera = await server.AddCameraAsync();
        var link = server.Connect();
        server.Clock.Advance(Grace);
        server.Live(camera);
        await server.Monitor.EvaluateAsync();

        server.Links.Remove(link); // e.g. a network blip: back within LinkLostSeconds
        for (var i = 0; i < 3; i++)
        {
            server.Clock.Advance(TimeSpan.FromSeconds(4));
            await server.Monitor.EvaluateAsync();
        }
        server.Connect();
        server.Live(camera);
        await server.Monitor.EvaluateAsync();
        Assert.Empty(await server.AlertsAsync());

        // a second drop-out starts its own count: it is not added to the first
        server.Links.Remove(server.Links.Get(ServerFactory.Pipeline)!);
        server.Clock.Advance(TimeSpan.FromSeconds(10));
        await server.Monitor.EvaluateAsync();
        Assert.Empty(await server.AlertsAsync());
        server.Clock.Advance(TimeSpan.FromSeconds(6));
        await server.Monitor.EvaluateAsync();
        Assert.Equal("Pipeline restaurant-01: no connection for 16 s", Assert.Single(await server.AlertsAsync()).Message);
    }

    [Fact]
    public async Task While_the_link_is_lost_table_alerts_are_kept()
    {
        using var server = new AlertFactory();
        var camera = await server.AddCameraAsync();
        var link = server.Connect();
        server.Clock.Advance(Grace);
        server.Live(camera, tables: AlertFactory.Table("A1", "needs_cleaning", 15 * 60));
        await server.Monitor.EvaluateAsync();
        Assert.Equal("needs_cleaning", Assert.Single(await server.AlertsAsync()).Type);

        server.Links.Remove(link); // the pipeline goes away: its last state is stale, not "solved"
        server.Clock.Advance(TimeSpan.FromSeconds(5));
        await server.Monitor.EvaluateAsync();
        Assert.Single(await server.AlertsAsync()); // gone 5 s: not yet a lost link (15 s)
        server.Clock.Advance(TimeSpan.FromSeconds(11));
        await server.Monitor.EvaluateAsync();
        var alerts = await server.AlertsAsync();
        Assert.Equal(new[] { "needs_cleaning", "link_lost" }, alerts.Select(a => a.Type));
        Assert.All(alerts, a => Assert.Null(a.ClearedAt));

        server.Connect();
        server.Live(camera, tables: AlertFactory.Table("A1", "empty", 2));
        await server.Monitor.EvaluateAsync();
        Assert.All(await server.AlertsAsync(), a => Assert.NotNull(a.ClearedAt));
    }

    [Fact]
    public async Task Alerts_are_pushed_live_and_filtered_by_branch()
    {
        using var server = new AlertFactory();
        var camera = await server.AddCameraAsync("b1");
        server.Connect();
        server.Clock.Advance(Grace);
        var admin = await server.SignInAsync();
        foreach (var (name, role, branch) in new[] { ("viewer-b1", "viewer", "b1"), ("manager-b2", "manager", "b2") })
        {
            var made = await admin.PostAsJsonAsync("/api/v1/users",
                new { user_name = name, password = "User-pass-123!", role, branches = new[] { branch } });
            Assert.Equal(HttpStatusCode.Created, made.StatusCode);
        }

        server.Live(camera, tables: AlertFactory.Table("A1", "needs_cleaning", 15 * 60));
        await server.Monitor.EvaluateAsync();
        var id = Assert.Single(await server.AlertsAsync()).Id;

        var viewer = await server.SignInAsync("viewer-b1", "User-pass-123!");
        Assert.Single((await viewer.GetFromJsonAsync<JsonArray>("/api/v1/alerts"))!);
        Assert.Equal(HttpStatusCode.Forbidden, (await viewer.PostAsync($"/api/v1/alerts/{id}/acknowledge", null)).StatusCode);

        var other = await server.SignInAsync("manager-b2", "User-pass-123!");
        Assert.Empty((await other.GetFromJsonAsync<JsonArray>("/api/v1/alerts"))!);
        Assert.Equal(HttpStatusCode.NotFound, (await other.PostAsync($"/api/v1/alerts/{id}/acknowledge", null)).StatusCode);
    }

    [Fact]
    public async Task An_older_database_gets_the_new_table_and_keeps_its_data()
    {
        var path = Path.Combine(Path.GetTempPath(), $"restaurant-server-test-{Guid.NewGuid():N}.db");
        string camera;
        using (var first = new ServerFactory { DatabasePath = path, KeepDatabase = true })
        {
            var batch = Contracts.FreshBatch();
            camera = (string)batch["messages"]![0]!["camera_id"]!;
            Assert.Equal(HttpStatusCode.OK, (await first.Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(batch))).StatusCode);
        }
        using (var connection = new Microsoft.Data.Sqlite.SqliteConnection($"Data Source={path}"))
        {
            connection.Open(); // as a 3.13 database: no Alerts table
            using var drop = connection.CreateCommand();
            drop.CommandText = "DROP TABLE Alerts";
            drop.ExecuteNonQuery();
        }
        Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools();

        using var second = new AlertFactory { DatabasePath = path };
        var admin = await second.SignInAsync();
        var cameras = (await admin.GetFromJsonAsync<JsonArray>("/api/v1/cameras"))!;
        Assert.Contains(cameras, c => (string)c!["camera_id"]! == camera);
        var sessions = (await admin.GetFromJsonAsync<JsonObject>($"/api/v1/history/sessions?camera_id={camera}"))!;
        Assert.Equal(1, (int)sessions["count"]!);
        Assert.Equal(HttpStatusCode.OK, (await admin.GetAsync("/api/v1/alerts")).StatusCode);
        second.Clock.Advance(Grace);
        await second.Monitor.EvaluateAsync();
        Assert.Single(await second.AlertsAsync());
    }
}
