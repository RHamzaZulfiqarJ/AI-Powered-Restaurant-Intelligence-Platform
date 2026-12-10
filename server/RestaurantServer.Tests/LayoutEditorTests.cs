using System.Net;
using System.Net.Http.Json;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.TestHost;
using RestaurantServer.Contract;

namespace RestaurantServer.Tests;

/// <summary>Module 3.15: the editor's layout route, the change history, the layout in use.</summary>
public class LayoutEditorTests
{
    private const string Edited = "2222222222222222222222222222222222222222222222222222222222222222";

    /// <summary>A server with one camera (the contract example's automatic layout) and a linked "pipeline".</summary>
    private sealed class Setup : IAsyncDisposable
    {
        public ServerFactory Server { get; } = new();
        public string Camera { get; private set; } = "";
        public string Automatic { get; private set; } = "";
        public WebSocket Pipeline { get; private set; } = null!;

        public static async Task<Setup> CreateAsync()
        {
            var s = new Setup();
            var batch = Contracts.FreshBatch();
            s.Camera = (string)batch["messages"]![0]!["camera_id"]!;
            s.Automatic = (string)batch["messages"]!.AsArray().First(m => (string)m!["type"]! == "layout_version")!["layout_hash"]!;
            Assert.Equal(HttpStatusCode.OK, (await s.Server.Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(batch))).StatusCode);
            var client = s.Server.Server.CreateWebSocketClient();
            client.ConfigureRequest = r => r.Headers.Authorization = $"Bearer {ServerFactory.Key}";
            s.Pipeline = await client.ConnectAsync(new Uri(s.Server.Server.BaseAddress, "pipeline/v1/link"), CancellationToken.None);
            await s.SendAsync(new HelloMessage
            {
                Contract = "1.0", PipelineId = ServerFactory.Pipeline, SoftwareVersion = "test", StartedAt = DateTimeOffset.UtcNow,
                Cameras = [new CameraInfo(s.Camera, "Main room", "b1")],
            });
            Assert.Equal("welcome", (string)(await s.ReceiveAsync())["type"]!);
            return s;
        }

        public Task SendAsync(object message) => Pipeline.SendAsync(
            JsonSerializer.SerializeToUtf8Bytes(message, ContractJson.Options), WebSocketMessageType.Text, true, CancellationToken.None);

        public async Task<JsonObject> ReceiveAsync()
        {
            var buffer = new byte[256 * 1024];
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
            var result = await Pipeline.ReceiveAsync(buffer, timeout.Token);
            return JsonNode.Parse(Encoding.UTF8.GetString(buffer, 0, result.Count))!.AsObject();
        }

        /// <summary>The live state with this camera using the layout <paramref name="hash"/>.</summary>
        public async Task LiveAsync(string hash)
        {
            var live = JsonNode.Parse(Contracts.Example("link-live.json"))!.AsObject();
            var camera = live["state"]!["cameras"]![0]!;
            camera["camera_id"] = Camera;
            camera["layout_hash"] = hash;
            await Pipeline.SendAsync(Encoding.UTF8.GetBytes(live.ToJsonString()), WebSocketMessageType.Text, true, CancellationToken.None);
            var links = Server.Services.GetService(typeof(Services.LinkRegistry)) as Services.LinkRegistry;
            for (var i = 0; i < 100; i++)
            {
                var state = links!.GetLive(ServerFactory.Pipeline)?.State;
                if (state is { } s && s.GetProperty("cameras")[0].GetProperty("layout_hash").GetString() == hash)
                {
                    return;
                }
                await Task.Delay(20);
            }
            throw new TimeoutException("live state not received");
        }

        /// <summary>Send a command as <paramref name="client"/>; the "pipeline" answers with <paramref name="answer"/>.</summary>
        public async Task<JsonObject> CommandAsync(HttpClient client, string name, object args,
            Func<JsonObject, CommandResultMessage> answer)
        {
            var request = client.PostAsJsonAsync($"/api/v1/cameras/{Camera}/commands", new { name, args });
            var command = await ReceiveAsync();
            Assert.Equal("command", (string)command["type"]!);
            Assert.Equal(name, (string)command["name"]!);
            await SendAsync(answer(command));
            var response = await request;
            Assert.Equal(HttpStatusCode.OK, response.StatusCode);
            return await Contracts.ReadObject(response);
        }

        public async Task<HttpClient> SignInAsync(string user = ServerFactory.AdminUser, string password = ServerFactory.AdminPassword)
        {
            var client = Server.CreateClient(new WebApplicationFactoryClientOptions { HandleCookies = true });
            var r = await client.PostAsJsonAsync("/api/v1/auth/login", new { user_name = user, password });
            Assert.Equal(HttpStatusCode.OK, r.StatusCode);
            return client;
        }

        /// <summary>A hand-drawn version of the layout, stored as the pipeline would send it.</summary>
        public async Task StoreEditedVersionAsync()
        {
            var batch = Contracts.FreshBatch();
            var version = batch["messages"]!.AsArray().First(m => (string)m!["type"]! == "layout_version")!.DeepClone().AsObject();
            version["id"] = Guid.NewGuid().ToString();
            version["camera_id"] = Camera;
            version["layout_hash"] = Edited;
            version["source"] = "hand-drawn";
            version["created_at"] = "2026-12-10T10:00:00Z";
            version["layout"]!["camera_id"] = Camera;
            version["layout"]!["tables"]![0]!["label"] = "Window";
            var edited = new JsonObject { ["contract"] = batch["contract"]!.DeepClone(), ["pipeline_id"] = ServerFactory.Pipeline,
                ["batch_id"] = Guid.NewGuid().ToString(), ["sent_at"] = DateTimeOffset.UtcNow, ["messages"] = new JsonArray(version) };
            var r = await Server.Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(edited));
            Assert.Equal(HttpStatusCode.OK, r.StatusCode);
        }

        public async ValueTask DisposeAsync()
        {
            Pipeline.Dispose();
            await Server.DisposeAsync();
        }
    }

    [Fact]
    public async Task The_layout_route_gives_the_full_layout_and_who_may_edit()
    {
        await using var s = await Setup.CreateAsync();
        var admin = await s.SignInAsync();
        var r = (await admin.GetFromJsonAsync<JsonObject>($"/api/v1/cameras/{s.Camera}/layout"))!;
        Assert.True((bool)r["can_edit"]!);
        Assert.Equal(s.Automatic, (string)r["current"]!["layout_hash"]!);
        Assert.Equal("automatic", (string)r["current"]!["source"]!);
        var table = r["current"]!["layout"]!["tables"]![0]!;
        Assert.NotEmpty(table["seats"]!.AsArray()); // seats and polygons, not only the summary of /tables
        Assert.NotNull(table["seats"]![0]!["polygon"]);
        Assert.Equal(s.Automatic, (string)r["automatic"]!["layout_hash"]!);
        Assert.Empty(r["changes"]!.AsArray());

        Assert.Equal(HttpStatusCode.Created, (await admin.PostAsJsonAsync("/api/v1/users",
            new { user_name = "viewer", password = "User-pass-123!", role = "viewer", branches = new[] { "b1" } })).StatusCode);
        var viewer = await s.SignInAsync("viewer", "User-pass-123!");
        var seen = (await viewer.GetFromJsonAsync<JsonObject>($"/api/v1/cameras/{s.Camera}/layout"))!;
        Assert.False((bool)seen["can_edit"]!);
        Assert.Equal(HttpStatusCode.NotFound, (await admin.GetAsync("/api/v1/cameras/no-such/layout")).StatusCode);
        Assert.Equal(HttpStatusCode.Unauthorized, (await s.Server.CreateClient().GetAsync($"/api/v1/cameras/{s.Camera}/layout")).StatusCode);
    }

    [Fact]
    public async Task Layout_changes_are_recorded_with_their_result()
    {
        await using var s = await Setup.CreateAsync();
        var admin = await s.SignInAsync();

        var done = await s.CommandAsync(admin, "set_layout_override", new { layout = new { camera_id = s.Camera } },
            c => new CommandResultMessage
            {
                CommandId = (string)c["command_id"]!, Status = "done",
                Result = JsonDocument.Parse($"{{\"layout_hash\": \"{Edited}\", \"applied\": true}}").RootElement,
            });
        Assert.Equal("done", (string)done["status"]!);
        var refused = await s.CommandAsync(admin, "set_layout_override", new { layout = new { } },
            c => new CommandResultMessage
            {
                CommandId = (string)c["command_id"]!, Status = "refused", Code = "invalid_layout",
                Message = "polygon points must be normalised to [0, 1]",
            });
        Assert.Equal("refused", (string)refused["status"]!);
        Assert.Equal("invalid_layout", (string)refused["code"]!);
        await s.CommandAsync(admin, "reference_picture", new { clean = true }, // a picture is not a change
            c => new CommandResultMessage { CommandId = (string)c["command_id"]!, Status = "done" });

        var changes = (await admin.GetFromJsonAsync<JsonObject>($"/api/v1/cameras/{s.Camera}/layout"))!["changes"]!.AsArray();
        Assert.Equal(2, changes.Count); // newest first
        Assert.Equal(("refused", "invalid_layout", ServerFactory.AdminUser),
            ((string)changes[0]!["status"]!, (string)changes[0]!["code"]!, (string)changes[0]!["user"]!));
        Assert.Contains("normalised", (string)changes[0]!["message"]!);
        Assert.Equal(("done", Edited), ((string)changes[1]!["status"]!, (string)changes[1]!["layout_hash"]!));
        Assert.Equal("set_layout_override", (string)changes[1]!["command"]!);
    }

    [Fact]
    public async Task The_layout_in_use_follows_the_live_state()
    {
        await using var s = await Setup.CreateAsync();
        var admin = await s.SignInAsync();
        await s.StoreEditedVersionAsync(); // newer than the automatic one

        await s.LiveAsync(Edited);
        var r = (await admin.GetFromJsonAsync<JsonObject>($"/api/v1/cameras/{s.Camera}/layout"))!;
        Assert.Equal((Edited, "hand-drawn"), ((string)r["current"]!["layout_hash"]!, (string)r["current"]!["source"]!));
        Assert.Equal(s.Automatic, (string)r["automatic"]!["layout_hash"]!);

        // back to automatic: no new version arrives (same hash, same message id), the live state says so
        await s.LiveAsync(s.Automatic);
        r = (await admin.GetFromJsonAsync<JsonObject>($"/api/v1/cameras/{s.Camera}/layout"))!;
        Assert.Equal(s.Automatic, (string)r["current"]!["layout_hash"]!);
        var tables = (await admin.GetFromJsonAsync<JsonArray>($"/api/v1/tables?camera_id={s.Camera}"))!;
        Assert.Equal(s.Automatic, (string)tables[0]!["layout_hash"]!); // the dashboard's map too
    }
}
