using System.Net;
using System.Net.Http.Json;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.TestHost;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using RestaurantServer.Contract;
using RestaurantServer.Data;

namespace RestaurantServer.Tests;

/// <summary>Module 3.17: network cameras' addresses. The list comes from the pipeline (camera_sources);
/// a new address goes to the pipeline only, for admins and managers of the camera's branch; the
/// command log keeps who and the result, never the address.</summary>
public class NetworkCamerasTests
{
    private const string Typed = "rtsp://admin:Pa55-word@192.168.1.40:554/stream1";

    /// <summary>A linked "pipeline" that answers every command with <see cref="Answer"/>.</summary>
    private sealed class Setup : IAsyncDisposable
    {
        public ServerFactory Server { get; } = new();
        public WebSocket Pipeline { get; private set; } = null!;
        public List<JsonObject> Received { get; } = [];
        public Func<JsonObject, object?> Answer { get; set; } = _ => null;
        private Task _loop = Task.CompletedTask;
        private readonly CancellationTokenSource _stop = new();

        public static JsonObject Sources(params (string Camera, string Branch, bool Running, string? Address)[] cams) => new()
        {
            ["cameras"] = new JsonArray(cams.Select(c => (JsonNode)new JsonObject
            {
                ["camera_id"] = c.Camera, ["name"] = $"Camera {c.Camera}", ["branch_id"] = c.Branch, ["running"] = c.Running,
                ["camera_status"] = c.Running ? "connected" : null, ["address"] = c.Address, ["scheme"] = "rtsp",
            }).ToArray()),
        };

        public static async Task<Setup> CreateAsync()
        {
            var s = new Setup();
            var client = s.Server.Server.CreateWebSocketClient();
            client.ConfigureRequest = r => r.Headers.Authorization = $"Bearer {ServerFactory.Key}";
            s.Pipeline = await client.ConnectAsync(new Uri(s.Server.Server.BaseAddress, "pipeline/v1/link"), CancellationToken.None);
            await s.SendAsync(new HelloMessage
            {
                Contract = ContractVersion.Current, PipelineId = ServerFactory.Pipeline, SoftwareVersion = "test",
                StartedAt = DateTimeOffset.UtcNow, Cameras = [],
            });
            Assert.Equal("welcome", (string)(await s.ReceiveAsync(CancellationToken.None))["type"]!);
            s.Answer = c => (string)c["name"]! == "camera_sources"
                ? Done(c, Sources(("ipcam", "b1", true, "192.168.1.23:554"), ("door", "b2", false, null)))
                : null;
            s._loop = Task.Run(s.LoopAsync);
            return s;
        }

        public static CommandResultMessage Done(JsonObject command, JsonObject? result) => new()
        {
            CommandId = (string)command["command_id"]!, Status = "done",
            Result = result is null ? null : JsonSerializer.SerializeToElement(result),
        };

        private async Task LoopAsync()
        {
            while (!_stop.IsCancellationRequested)
            {
                JsonObject message;
                try
                {
                    message = await ReceiveAsync(_stop.Token);
                }
                catch (Exception)
                {
                    return;
                }
                if ((string)message["type"]! != "command")
                {
                    continue;
                }
                lock (Received)
                {
                    Received.Add(message);
                }
                if (Answer(message) is { } answer)
                {
                    await SendAsync(answer);
                }
            }
        }

        public Task SendAsync(object message) => Pipeline.SendAsync(
            JsonSerializer.SerializeToUtf8Bytes(message, ContractJson.Options), WebSocketMessageType.Text, true, CancellationToken.None);

        private async Task<JsonObject> ReceiveAsync(CancellationToken ct)
        {
            var buffer = new byte[64 * 1024];
            var result = await Pipeline.ReceiveAsync(buffer, ct);
            return JsonNode.Parse(Encoding.UTF8.GetString(buffer, 0, result.Count))!.AsObject();
        }

        public List<JsonObject> Commands(string name)
        {
            lock (Received)
            {
                return Received.Where(m => (string)m["name"]! == name).ToList();
            }
        }

        public async Task<HttpClient> SignInAsync(string user = ServerFactory.AdminUser, string password = ServerFactory.AdminPassword)
        {
            var client = Server.CreateClient(new WebApplicationFactoryClientOptions { HandleCookies = true });
            var r = await client.PostAsJsonAsync("/api/v1/auth/login", new { user_name = user, password });
            Assert.Equal(HttpStatusCode.OK, r.StatusCode);
            return client;
        }

        public async Task<HttpClient> UserAsync(HttpClient admin, string name, string role, params string[] branches)
        {
            const string password = "User-pass-123!";
            Assert.Equal(HttpStatusCode.Created, (await admin.PostAsJsonAsync("/api/v1/users",
                new { user_name = name, password, role, branches })).StatusCode);
            return await SignInAsync(name, password);
        }

        public async Task<List<CommandLogRecord>> LogAsync()
        {
            using var scope = Server.Services.CreateScope();
            return await scope.ServiceProvider.GetRequiredService<ServerDbContext>().CommandLog.AsNoTracking().ToListAsync();
        }

        public async ValueTask DisposeAsync()
        {
            await _stop.CancelAsync();
            Pipeline.Dispose();
            await _loop;
            await Server.DisposeAsync();
        }
    }

    private static Task<HttpResponseMessage> PutAsync(HttpClient client, string camera, object body) =>
        client.PutAsJsonAsync($"/api/v1/network-cameras/{ServerFactory.Pipeline}/{camera}", body);

    [Fact]
    public async Task The_list_shows_host_and_port_and_only_cameras_the_user_may_change()
    {
        await using var s = await Setup.CreateAsync();
        var admin = await s.SignInAsync();
        var all = (await admin.GetFromJsonAsync<JsonArray>("/api/v1/network-cameras"))!;
        Assert.Equal(["ipcam", "door"], all.Select(c => (string)c!["camera_id"]!));
        var ipcam = all[0]!;
        Assert.Equal(ServerFactory.Pipeline, (string)ipcam["pipeline_id"]!);
        Assert.Equal("192.168.1.23:554", (string)ipcam["address"]!);
        Assert.True((bool)ipcam["running"]!);
        Assert.Null(all[1]!["address"]);

        var manager = await s.UserAsync(admin, "manager-b1", "manager", "b1");
        Assert.Equal(["ipcam"], (await manager.GetFromJsonAsync<JsonArray>("/api/v1/network-cameras"))!.Select(c => (string)c!["camera_id"]!));
        var viewer = await s.UserAsync(admin, "viewer", "viewer", "*");
        Assert.Empty((await viewer.GetFromJsonAsync<JsonArray>("/api/v1/network-cameras"))!);
        Assert.Equal(HttpStatusCode.Unauthorized, (await s.Server.CreateClient().GetAsync("/api/v1/network-cameras")).StatusCode);
    }

    [Fact]
    public async Task A_new_address_goes_to_the_pipeline_only_and_the_log_keeps_who_and_the_result()
    {
        await using var s = await Setup.CreateAsync();
        var admin = await s.SignInAsync();
        var sources = s.Answer;
        s.Answer = c => (string)c["name"]! == NetworkCamerasControllerName
            ? Setup.Done(c, new JsonObject { ["address"] = "192.168.1.40:554", ["restarted"] = true, ["started"] = false, ["camera_status"] = "connected" })
            : sources(c);
        var r = await PutAsync(admin, "ipcam", new { address = $"  {Typed} " });
        Assert.Equal(HttpStatusCode.OK, r.StatusCode);
        var body = await r.Content.ReadAsStringAsync();
        Assert.Equal("192.168.1.40:554", (string)JsonNode.Parse(body)!["address"]!);
        Assert.DoesNotContain("Pa55-word", body);

        var sent = Assert.Single(s.Commands(NetworkCamerasControllerName));
        Assert.Equal("ipcam", (string)sent["camera_id"]!);
        Assert.Equal(Typed, (string)sent["args"]!["address"]!); // trimmed, otherwise as typed
        Assert.True((bool)sent["args"]!["test"]!);
        Assert.False((bool)sent["args"]!["start"]!);

        var entry = Assert.Single(await s.LogAsync());
        Assert.Equal((NetworkCamerasControllerName, "ipcam", "admin", "done"), (entry.Name, entry.CameraId, entry.UserName, entry.Status));
        Assert.DoesNotContain("Pa55-word", JsonSerializer.Serialize(entry));
        Assert.DoesNotContain("192.168.1.40", JsonSerializer.Serialize(entry));
    }

    [Fact]
    public async Task A_refusal_comes_back_as_a_plain_message()
    {
        await using var s = await Setup.CreateAsync();
        var admin = await s.SignInAsync();
        var sources = s.Answer;
        s.Answer = c => (string)c["name"]! == NetworkCamerasControllerName
            ? new CommandResultMessage { CommandId = (string)c["command_id"]!, Status = "refused", Code = "no_picture", Message = "No picture from 192.168.1.41:554." }
            : sources(c);
        var r = await PutAsync(admin, "ipcam", new { address = "192.168.1.41", start = true, test = true });
        Assert.Equal(HttpStatusCode.UnprocessableEntity, r.StatusCode);
        var error = (await Contracts.ReadObject(r))["error"]!;
        Assert.Equal("no_picture", (string)error["code"]!);
        Assert.Equal("No picture from 192.168.1.41:554.", (string)error["message"]!);
        Assert.True((bool)Assert.Single(s.Commands(NetworkCamerasControllerName))["args"]!["start"]!);
        Assert.Equal("refused", Assert.Single(await s.LogAsync()).Status);
    }

    [Fact]
    public async Task Others_cannot_change_an_address()
    {
        await using var s = await Setup.CreateAsync();
        var admin = await s.SignInAsync();
        var viewer = await s.UserAsync(admin, "viewer", "viewer", "*");
        var otherBranch = await s.UserAsync(admin, "manager-b2", "manager", "b2");
        Assert.Equal(HttpStatusCode.NotFound, (await PutAsync(viewer, "ipcam", new { address = "10.0.0.1" })).StatusCode);
        Assert.Equal(HttpStatusCode.NotFound, (await PutAsync(otherBranch, "ipcam", new { address = "10.0.0.1" })).StatusCode);
        Assert.Equal(HttpStatusCode.NotFound, (await PutAsync(admin, "nope", new { address = "10.0.0.1" })).StatusCode);
        Assert.Equal(HttpStatusCode.BadRequest, (await PutAsync(admin, "ipcam", new { address = " " })).StatusCode);
        Assert.Empty(s.Commands(NetworkCamerasControllerName));
        Assert.Empty(await s.LogAsync());
    }

    [Fact]
    public async Task The_general_command_route_does_not_take_addresses()
    {
        await using var s = await Setup.CreateAsync();
        var batch = Contracts.FreshBatch(); // a camera the server knows
        var camera = (string)batch["messages"]![0]!["camera_id"]!;
        Assert.Equal(HttpStatusCode.OK, (await s.Server.Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(batch))).StatusCode);
        var admin = await s.SignInAsync();
        foreach (var name in new[] { NetworkCamerasControllerName, "camera_sources" })
        {
            var r = await admin.PostAsJsonAsync($"/api/v1/cameras/{camera}/commands", new { name, args = new { address = "10.0.0.1" } });
            Assert.Equal(HttpStatusCode.UnprocessableEntity, r.StatusCode);
        }
        Assert.Empty(s.Commands(NetworkCamerasControllerName));
    }

    [Fact]
    public async Task Without_a_pipeline_the_list_is_empty()
    {
        await using var server = new ServerFactory();
        var client = server.CreateClient(new WebApplicationFactoryClientOptions { HandleCookies = true });
        Assert.Equal(HttpStatusCode.OK, (await client.PostAsJsonAsync("/api/v1/auth/login",
            new { user_name = ServerFactory.AdminUser, password = ServerFactory.AdminPassword })).StatusCode);
        Assert.Empty((await client.GetFromJsonAsync<JsonArray>("/api/v1/network-cameras"))!);
        var r = await PutAsync(client, "ipcam", new { address = "10.0.0.1" });
        Assert.Equal(HttpStatusCode.Conflict, r.StatusCode);
        Assert.Equal("pipeline_not_connected", (string)(await Contracts.ReadObject(r))["error"]!["code"]!);
    }

    private const string NetworkCamerasControllerName = Controllers.Api.NetworkCamerasController.SetAddress;
}
