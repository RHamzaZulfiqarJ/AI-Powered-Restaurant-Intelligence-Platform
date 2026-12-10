using System.Net;
using System.Net.Http.Json;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Hosting.Server;
using Microsoft.AspNetCore.Hosting.Server.Features;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Http.Connections;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.SignalR.Client;
using Microsoft.Extensions.DependencyInjection;
using RestaurantServer.Contract;

namespace RestaurantServer.Tests;

/// <summary>Module 3.12: login, users, branch filtering, the public API, live hub, video.</summary>
public class ApiTests : IClassFixture<ServerFactory>
{
    private readonly ServerFactory _server;

    public ApiTests(ServerFactory server) => _server = server;

    // ------------------------------------------------------------------ helpers

    private async Task<HttpClient> SignIn(string user = ServerFactory.AdminUser, string password = ServerFactory.AdminPassword,
        WebApplicationFactory<Program>? factory = null)
    {
        var client = (factory ?? _server).CreateClient(new WebApplicationFactoryClientOptions { HandleCookies = true });
        var response = await client.PostAsJsonAsync("/api/v1/auth/login", new { user_name = user, password });
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        return client;
    }

    private async Task CreateUser(string name, string role, params string[] branches)
    {
        var admin = await SignIn();
        var response = await admin.PostAsJsonAsync("/api/v1/users",
            new { user_name = name, password = "User-pass-123!", role, branches });
        Assert.True(response.StatusCode is HttpStatusCode.Created, await response.Content.ReadAsStringAsync());
    }

    /// <summary>Ingest the example batch for a new camera in a branch; returns the camera id.</summary>
    private async Task<string> AddCamera(string branch)
    {
        var batch = Contracts.FreshBatch();
        foreach (var m in batch["messages"]!.AsArray())
        {
            if ((string)m!["type"]! == "camera")
            {
                m["branch_id"] = branch;
            }
        }
        var result = await _server.Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(batch));
        Assert.Equal(HttpStatusCode.OK, result.StatusCode);
        return (string)batch["messages"]![0]!["camera_id"]!;
    }

    private async Task<WebSocket> Link()
    {
        var client = _server.Server.CreateWebSocketClient();
        client.ConfigureRequest = r => r.Headers.Authorization = $"Bearer {ServerFactory.Key}";
        var ws = await client.ConnectAsync(new Uri(_server.Server.BaseAddress, "pipeline/v1/link"), CancellationToken.None);
        var hello = new HelloMessage
        {
            Contract = "1.0", PipelineId = ServerFactory.Pipeline, SoftwareVersion = "test",
            StartedAt = DateTimeOffset.UtcNow, Cameras = [],
        };
        await ws.SendAsync(JsonSerializer.SerializeToUtf8Bytes(hello, ContractJson.Options), WebSocketMessageType.Text, true, CancellationToken.None);
        await ws.ReceiveAsync(new byte[4096], CancellationToken.None); // welcome
        return ws;
    }

    private static async Task SendLive(WebSocket ws, string cameraId)
    {
        var live = JsonNode.Parse(Contracts.Example("link-live.json"))!;
        live["state"]!["cameras"]![0]!["camera_id"] = cameraId;
        await ws.SendAsync(Encoding.UTF8.GetBytes(live.ToJsonString()), WebSocketMessageType.Text, true, CancellationToken.None);
    }

    private static async Task<T> Eventually<T>(Func<Task<T?>> probe) where T : class
    {
        for (var i = 0; i < 100; i++)
        {
            if (await probe() is { } value)
            {
                return value;
            }
            await Task.Delay(50);
        }
        throw new TimeoutException("condition not reached");
    }

    // ------------------------------------------------------------------ login and users

    [Fact]
    public async Task Signed_out_requests_get_401_in_the_error_format()
    {
        var anonymous = _server.CreateClient();
        var response = await anonymous.GetAsync("/api/v1/cameras");
        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
        Assert.Equal("unauthorized", (string)(await Contracts.ReadObject(response))["error"]!["code"]!);
        var wrong = await anonymous.PostAsJsonAsync("/api/v1/auth/login", new { user_name = "admin", password = "nope" });
        Assert.Equal("invalid_login", (string)(await Contracts.ReadObject(wrong))["error"]!["code"]!);
    }

    [Fact]
    public async Task Admin_signs_in_and_out()
    {
        var admin = await SignIn();
        var me = await Contracts.ReadObject(await admin.GetAsync("/api/v1/auth/me"));
        Assert.Equal("admin", (string)me["user_name"]!);
        Assert.Equal("admin", (string)me["roles"]![0]!);
        Assert.Equal(HttpStatusCode.NoContent, (await admin.PostAsync("/api/v1/auth/logout", null)).StatusCode);
        Assert.Equal(HttpStatusCode.Unauthorized, (await admin.GetAsync("/api/v1/auth/me")).StatusCode);
    }

    [Fact]
    public async Task Only_admins_manage_users_and_passwords_are_checked()
    {
        await CreateUser("viewer-u1", "viewer", "b1");
        var viewer = await SignIn("viewer-u1", "User-pass-123!");
        Assert.Equal(HttpStatusCode.Forbidden, (await viewer.GetAsync("/api/v1/users")).StatusCode);
        var admin = await SignIn();
        var weak = await admin.PostAsJsonAsync("/api/v1/users", new { user_name = "weak", password = "short", role = "viewer" });
        Assert.Equal((HttpStatusCode)422, weak.StatusCode);
        var badRole = await admin.PostAsJsonAsync("/api/v1/users",
            new { user_name = "x", password = "User-pass-123!", role = "owner" });
        Assert.Equal((HttpStatusCode)422, badRole.StatusCode);
        Assert.Equal(HttpStatusCode.Conflict, (await admin.DeleteAsync("/api/v1/users/admin")).StatusCode);
    }

    // ------------------------------------------------------------------ branches and data

    [Fact]
    public async Task Users_see_only_their_branches()
    {
        var mine = await AddCamera("branch-a");
        var other = await AddCamera("branch-b");
        await CreateUser("viewer-a", "viewer", "branch-a");
        var viewer = await SignIn("viewer-a", "User-pass-123!");

        var cameras = JsonNode.Parse(await viewer.GetStringAsync("/api/v1/cameras"))!.AsArray();
        var ids = cameras.Select(c => (string)c!["camera_id"]!).ToList();
        Assert.Contains(mine, ids);
        Assert.DoesNotContain(other, ids);
        Assert.Equal(HttpStatusCode.NotFound, (await viewer.GetAsync($"/api/v1/cameras/{other}")).StatusCode);

        var changes = await Contracts.ReadObject(await viewer.GetAsync("/api/v1/history/state-changes"));
        Assert.All(changes["items"]!.AsArray(), r => Assert.NotEqual(other, (string)r!["camera_id"]!));
        Assert.Contains(changes["items"]!.AsArray(), r => (string)r!["camera_id"]! == mine);

        var admin = await SignIn();
        var all = JsonNode.Parse(await admin.GetStringAsync("/api/v1/cameras"))!.AsArray().Select(c => (string)c!["camera_id"]!);
        Assert.Contains(other, all);
    }

    [Fact]
    public async Task History_filters()
    {
        var camera = await AddCamera("branch-h");
        var admin = await SignIn();
        var sessions = await Contracts.ReadObject(await admin.GetAsync($"/api/v1/history/sessions?camera_id={camera}"));
        Assert.Equal(1, (int)sessions["count"]!);
        Assert.Equal("completed", (string)sessions["items"]![0]!["status"]!);
        var started = DateTimeOffset.Parse((string)sessions["items"]![0]!["started_at"]!);
        var after = await Contracts.ReadObject(await admin.GetAsync(
            $"/api/v1/history/sessions?camera_id={camera}&from={Uri.EscapeDataString(started.AddSeconds(1).ToString("O"))}"));
        Assert.Equal(0, (int)after["count"]!);
        var noZone = await admin.GetAsync("/api/v1/history/sessions?from=2026-12-08T18:00:00");
        Assert.Equal((HttpStatusCode)422, noZone.StatusCode);
        var page = await Contracts.ReadObject(await admin.GetAsync("/api/v1/history/hourly?limit=1"));
        Assert.Equal(1, (int)page["count"]!);
        Assert.True((bool)page["truncated"]!);
    }

    [Fact]
    public async Task Tables_from_the_newest_layout()
    {
        var camera = await AddCamera("branch-t");
        var admin = await SignIn();
        var tables = JsonNode.Parse(await admin.GetStringAsync($"/api/v1/tables?camera_id={camera}"))!.AsArray();
        var layout = Assert.Single(tables)!;
        Assert.Equal("automatic", (string)layout["source"]!);
        var table = layout["tables"]![0]!;
        Assert.Equal("A1", (string)table["table_id"]!);
        Assert.Equal(2, (int)table["capacity"]!);
    }

    // ------------------------------------------------------------------ live, commands

    [Fact]
    public async Task Live_state_and_commands()
    {
        var camera = await AddCamera("branch-l");
        using var ws = await Link();
        await SendLive(ws, camera);
        var admin = await SignIn();
        var live = await Eventually(async () =>
        {
            var body = await Contracts.ReadObject(await admin.GetAsync($"/api/v1/live?camera_id={camera}"));
            return body["cameras"]!.AsArray().Count == 1 ? body : null;
        });
        Assert.Equal(ServerFactory.Pipeline, (string)live["cameras"]![0]!["pipeline_id"]!);
        Assert.Equal(1, (int)live["totals"]!["in_use"]!);

        await CreateUser("viewer-l", "viewer", "branch-l");
        var viewer = await SignIn("viewer-l", "User-pass-123!");
        var refused = await viewer.PostAsJsonAsync($"/api/v1/cameras/{camera}/commands", new { name = "reset_auto_layout" });
        Assert.Equal(HttpStatusCode.Forbidden, refused.StatusCode);

        var request = admin.PostAsJsonAsync($"/api/v1/cameras/{camera}/commands", new { name = "reset_auto_layout" });
        var buffer = new byte[64 * 1024];
        var received = await ws.ReceiveAsync(buffer, CancellationToken.None);
        var command = JsonNode.Parse(Encoding.UTF8.GetString(buffer, 0, received.Count))!;
        Assert.Equal(camera, (string)command["camera_id"]!);
        var result = new CommandResultMessage { CommandId = (string)command["command_id"]!, Status = "done" };
        await ws.SendAsync(JsonSerializer.SerializeToUtf8Bytes(result, ContractJson.Options), WebSocketMessageType.Text, true, CancellationToken.None);
        var answer = await Contracts.ReadObject(await request);
        Assert.Equal("done", (string)answer["status"]!);
    }

    [Fact]
    public async Task Live_updates_reach_signed_in_browsers_of_the_branch()
    {
        var camera = await AddCamera("branch-s");
        await CreateUser("viewer-s", "viewer", "branch-s");
        await CreateUser("viewer-x", "viewer", "branch-x");
        var mine = new TaskCompletionSource<JsonElement>(TaskCreationOptions.RunContinuationsAsynchronously);
        var others = new List<JsonElement>();
        await using var hub = await Hub("viewer-s", e => { if (e.GetProperty("camera").GetProperty("camera_id").GetString() == camera) mine.TrySetResult(e); });
        await using var foreign = await Hub("viewer-x", e => others.Add(e));
        using var ws = await Link();
        await SendLive(ws, camera);
        var message = await mine.Task.WaitAsync(TimeSpan.FromSeconds(10));
        Assert.Equal(ServerFactory.Pipeline, message.GetProperty("pipeline_id").GetString());
        await Task.Delay(300);
        Assert.DoesNotContain(others, e => e.GetProperty("camera").GetProperty("camera_id").GetString() == camera);
    }

    private async Task<HubConnection> Hub(string user, Action<JsonElement> onLive)
    {
        var login = await _server.CreateClient().PostAsJsonAsync("/api/v1/auth/login",
            new { user_name = user, password = "User-pass-123!" });
        var cookie = string.Join("; ", login.Headers.GetValues("Set-Cookie").Select(c => c.Split(';')[0]));
        var connection = new HubConnectionBuilder()
            .WithUrl(new Uri(_server.Server.BaseAddress, "hubs/live"), o =>
            {
                o.Transports = HttpTransportType.LongPolling;
                o.HttpMessageHandlerFactory = _ => _server.Server.CreateHandler();
                o.Headers["Cookie"] = cookie;
            })
            .Build();
        connection.On<JsonElement>("live", onLive);
        await connection.StartAsync();
        return connection;
    }

    [Fact]
    public async Task Hub_needs_a_login()
    {
        var connection = new HubConnectionBuilder()
            .WithUrl(new Uri(_server.Server.BaseAddress, "hubs/live"), o =>
            {
                o.Transports = HttpTransportType.LongPolling;
                o.HttpMessageHandlerFactory = _ => _server.Server.CreateHandler();
            })
            .Build();
        var error = await Assert.ThrowsAnyAsync<Exception>(() => connection.StartAsync());
        Assert.Contains("401", error.Message);
    }

    // ------------------------------------------------------------------ dashboard (3.13)

    [Fact]
    public async Task Dashboard_pages_are_served_with_a_strict_policy()
    {
        var client = _server.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });
        foreach (var path in new[] { "/account/login", "/js/dashboard.js", "/css/app.css", "/lib/signalr/signalr.min.js" })
        {
            var response = await client.GetAsync(path);
            Assert.Equal(HttpStatusCode.OK, response.StatusCode);
            var csp = string.Join(";", response.Headers.GetValues("Content-Security-Policy"));
            Assert.Contains("default-src 'self'", csp);
            Assert.Contains("frame-ancestors 'none'", csp);
        }
        var signedOut = await client.GetAsync("/"); // 3.15b: pages need a sign-in first
        Assert.Equal(HttpStatusCode.Redirect, signedOut.StatusCode);
        Assert.Contains("default-src 'self'", string.Join(";", signedOut.Headers.GetValues("Content-Security-Policy")));
        Assert.Contains("Restaurant monitor", await (await SignIn()).GetStringAsync("/"));
    }

    [Fact]
    public async Task Camera_health_newest_first()
    {
        var camera = await AddCamera("branch-health");
        var admin = await SignIn();
        var rows = JsonNode.Parse(await admin.GetStringAsync($"/api/v1/cameras/{camera}/health"))!.AsArray();
        var latest = Assert.Single(rows)!;
        Assert.Equal("connected", (string)latest["status"]!);
        Assert.Equal(3.0, (double)latest["fps"]!);
        Assert.Equal(HttpStatusCode.NotFound, (await admin.GetAsync("/api/v1/cameras/nope/health")).StatusCode);
    }

    // ------------------------------------------------------------------ video

    [Fact]
    public async Task Video_is_passed_on_only_after_login_and_without_the_cookie()
    {
        await using var upstream = await FakePipelineVideo.StartAsync();
        var factory = _server.WithWebHostBuilder(b =>
            b.UseSetting($"Pipelines:{ServerFactory.Pipeline}:VideoUrl", upstream.Url));
        var camera = await AddCameraVia(factory, "branch-v");

        Assert.Equal(HttpStatusCode.Unauthorized, (await factory.CreateClient().GetAsync($"/video/{camera}")).StatusCode);
        var admin = await SignIn(factory: factory);
        using var response = await admin.GetAsync($"/video/{camera}?max_frames=2", HttpCompletionOption.ResponseHeadersRead);
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.StartsWith("multipart/x-mixed-replace", response.Content.Headers.ContentType!.ToString());
        var body = await response.Content.ReadAsStringAsync();
        Assert.Contains("--frame", body);
        Assert.Equal($"/stream/{camera}", upstream.LastPath);
        Assert.Equal("?max_frames=2", upstream.LastQuery);
        Assert.False(upstream.SawCookie); // the user's session never leaves the server
        var snapshot = await admin.GetAsync($"/video/{camera}/snapshot.jpg");
        Assert.Equal("image/jpeg", snapshot.Content.Headers.ContentType!.MediaType);
    }

    [Fact]
    public async Task Video_without_an_address_is_503()
    {
        var camera = await AddCamera("branch-n");
        var admin = await SignIn();
        var response = await admin.GetAsync($"/video/{camera}");
        Assert.Equal(HttpStatusCode.ServiceUnavailable, response.StatusCode);
        Assert.Equal("video_not_configured", (string)(await Contracts.ReadObject(response))["error"]!["code"]!);
    }

    private static async Task<string> AddCameraVia(WebApplicationFactory<Program> factory, string branch)
    {
        var batch = Contracts.FreshBatch();
        foreach (var m in batch["messages"]!.AsArray())
        {
            if ((string)m!["type"]! == "camera")
            {
                m["branch_id"] = branch;
            }
        }
        var client = factory.CreateClient();
        client.DefaultRequestHeaders.Authorization = new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", ServerFactory.Key);
        Assert.Equal(HttpStatusCode.OK, (await client.PostAsync("/pipeline/v1/events", Contracts.Json(batch))).StatusCode);
        return (string)batch["messages"]![0]!["camera_id"]!;
    }
}

/// <summary>A stand-in for the pipeline's local API: MJPEG at /stream/{id}, a JPEG snapshot.</summary>
public sealed class FakePipelineVideo : IAsyncDisposable
{
    private readonly WebApplication _app;

    private FakePipelineVideo(WebApplication app) => _app = app;

    public string Url { get; private set; } = "";
    public string? LastPath { get; private set; }
    public string? LastQuery { get; private set; }
    public bool SawCookie { get; private set; }

    public static async Task<FakePipelineVideo> StartAsync()
    {
        var builder = WebApplication.CreateSlimBuilder();
        builder.WebHost.UseUrls("http://127.0.0.1:0");
        var app = builder.Build();
        var fake = new FakePipelineVideo(app);
        app.Use(async (context, next) =>
        {
            fake.LastPath ??= context.Request.Path;
            fake.LastQuery ??= context.Request.QueryString.Value;
            fake.SawCookie |= context.Request.Headers.ContainsKey("Cookie");
            await next();
        });
        app.MapGet("/stream/{id}/snapshot.jpg", () => Results.Bytes(new byte[] { 0xFF, 0xD8, 0xFF, 0xD9 }, "image/jpeg"));
        app.MapGet("/stream/{id}", async (HttpContext context) =>
        {
            context.Response.ContentType = "multipart/x-mixed-replace; boundary=frame";
            for (var i = 0; i < 2; i++)
            {
                await context.Response.WriteAsync("--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 4\r\n\r\n");
                await context.Response.Body.WriteAsync(new byte[] { 0xFF, 0xD8, 0xFF, 0xD9 });
                await context.Response.WriteAsync("\r\n");
                await context.Response.Body.FlushAsync();
            }
        });
        await app.StartAsync();
        fake.Url = app.Services.GetRequiredService<IServer>().Features.Get<IServerAddressesFeature>()!.Addresses.First();
        return fake;
    }

    public async ValueTask DisposeAsync() => await _app.DisposeAsync();
}
