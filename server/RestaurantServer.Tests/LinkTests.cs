using System.Net;
using System.Net.Http.Json;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.TestHost;
using RestaurantServer.Contract;

namespace RestaurantServer.Tests;

/// <summary>WebSocket /pipeline/v1/link (contract §7–§8).</summary>
public class LinkTests : IClassFixture<ServerFactory>
{
    private readonly ServerFactory _server;

    public LinkTests(ServerFactory server) => _server = server;

    private async Task<WebSocket> Connect(string key = ServerFactory.Key)
    {
        var client = _server.Server.CreateWebSocketClient();
        client.ConfigureRequest = r => r.Headers.Authorization = $"Bearer {key}";
        return await client.ConnectAsync(new Uri(_server.Server.BaseAddress, "pipeline/v1/link"), CancellationToken.None);
    }

    private static Task Send(WebSocket ws, object message) => ws.SendAsync(
        JsonSerializer.SerializeToUtf8Bytes(message, ContractJson.Options), WebSocketMessageType.Text, true, CancellationToken.None);

    private static async Task<(JsonObject? Message, WebSocketCloseStatus? Closed)> Receive(WebSocket ws)
    {
        var buffer = new byte[64 * 1024];
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        var result = await ws.ReceiveAsync(buffer, timeout.Token);
        return result.MessageType == WebSocketMessageType.Close
            ? (null, result.CloseStatus)
            : (JsonNode.Parse(Encoding.UTF8.GetString(buffer, 0, result.Count))!.AsObject(), null);
    }

    private static HelloMessage Hello(string contract = "1.0") => new()
    {
        Contract = contract, PipelineId = ServerFactory.Pipeline, SoftwareVersion = "test",
        StartedAt = DateTimeOffset.UtcNow, Cameras = [new CameraInfo("cam01", "Main room", "b1")],
    };

    [Fact]
    public async Task Hello_welcome_live_and_a_command()
    {
        using var ws = await Connect();
        await Send(ws, Hello());
        var (welcome, _) = await Receive(ws);
        Assert.Equal("welcome", (string)welcome!["type"]!);
        Assert.Equal("1.1", (string)welcome["contract"]!);

        await ws.SendAsync(Encoding.UTF8.GetBytes(Contracts.Example("link-live.json")), WebSocketMessageType.Text, true, CancellationToken.None);
        var dev = _server.CreateClient();
        HttpResponseMessage live = new(HttpStatusCode.NotFound);
        for (var i = 0; i < 50 && live.StatusCode != HttpStatusCode.OK; i++)
        {
            await Task.Delay(50);
            live = await dev.GetAsync($"/api/dev/pipelines/{ServerFactory.Pipeline}/live");
        }
        var state = await Contracts.ReadObject(live);
        Assert.Equal("cam01", (string)state["state"]!["cameras"]![0]!["camera_id"]!);

        // a command from the server (dev route), answered by the "pipeline"
        var request = dev.PostAsJsonAsync($"/api/dev/pipelines/{ServerFactory.Pipeline}/commands",
            new { name = "status" });
        var (command, _) = await Receive(ws);
        Assert.Equal("command", (string)command!["type"]!);
        await Send(ws, new CommandResultMessage { CommandId = (string)command["command_id"]!, Status = "done" });
        var answer = await Contracts.ReadObject(await request);
        Assert.Equal("done", (string)answer["status"]!);
    }

    [Fact]
    public async Task Unsupported_contract_is_closed_4409()
    {
        using var ws = await Connect();
        await Send(ws, Hello("2.0"));
        var (_, closed) = await Receive(ws);
        Assert.Equal(4409, (int?)closed);
    }

    [Fact]
    public async Task A_second_link_replaces_the_first_with_4410()
    {
        using var first = await Connect();
        await Send(first, Hello());
        await Receive(first);
        using var second = await Connect();
        await Send(second, Hello());
        await Receive(second);
        var (_, closed) = await Receive(first);
        Assert.Equal(4410, (int?)closed);
    }

    [Fact]
    public async Task Wrong_key_is_refused_at_the_handshake()
    {
        var error = await Assert.ThrowsAnyAsync<Exception>(() => Connect("wrong-key"));
        Assert.Contains("401", error.Message);
    }

    [Fact]
    public async Task A_command_to_a_link_that_closes_fails_at_once()
    {
        using var ws = await Connect();
        await Send(ws, Hello());
        await Receive(ws);
        var dev = _server.CreateClient();
        var request = dev.PostAsJsonAsync($"/api/dev/pipelines/{ServerFactory.Pipeline}/commands", new { name = "status" });
        await Receive(ws); // the command arrives; the pipeline goes away without answering
        await ws.CloseAsync(WebSocketCloseStatus.NormalClosure, "bye", CancellationToken.None);
        var started = DateTime.UtcNow;
        var response = await request;
        Assert.Equal(HttpStatusCode.Conflict, response.StatusCode);
        Assert.Equal("link_closed", (string)(await Contracts.ReadObject(response))["error"]!["code"]!);
        Assert.True(DateTime.UtcNow - started < TimeSpan.FromSeconds(10));
    }
}
