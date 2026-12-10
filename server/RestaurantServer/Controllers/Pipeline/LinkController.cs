// WebSocket /pipeline/v1/link (contract §7): the pipeline's live link — hello and welcome,
// live states in, commands out. Authorised by the pipeline's key.

using System.Net.WebSockets;
using System.Text.Json;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Contract;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Pipeline;

[Route("pipeline/v1/link")]
public sealed class LinkController(PipelineKeys keys, LinkRegistry registry, LiveBroadcaster broadcaster,
    ILoggerFactory logs) : ControllerBase
{
    public static readonly TimeSpan HelloTimeout = TimeSpan.FromSeconds(5);
    public const int MaxMessageBytes = 8 * 1024 * 1024; // command results may carry a picture

    [Route("")] // any method: the WebSocket handshake is a GET (HTTP/1.1) or a CONNECT (HTTP/2)
    public async Task<EmptyResult> Link()
    {
        await HandleAsync(HttpContext);
        return new EmptyResult();
    }

    private async Task HandleAsync(HttpContext context)
    {
        var log = logs.CreateLogger("RestaurantServer.Link");
        if (!context.WebSockets.IsWebSocketRequest)
        {
            context.Response.StatusCode = StatusCodes.Status400BadRequest;
            return;
        }
        var pipeline = keys.PipelineFor(context.Request.Headers.Authorization);
        if (pipeline is null)
        {
            context.Response.StatusCode = StatusCodes.Status401Unauthorized; // handshake refused
            return;
        }
        using var socket = await context.WebSockets.AcceptWebSocketAsync();
        var aborted = context.RequestAborted;

        HelloMessage? hello;
        try
        {
            using var wait = CancellationTokenSource.CreateLinkedTokenSource(aborted);
            wait.CancelAfter(HelloTimeout);
            var text = await WebSocketText.ReceiveAsync(socket, MaxMessageBytes, wait.Token);
            hello = text is null ? null : JsonSerializer.Deserialize<HelloMessage>(text, ContractJson.Options);
        }
        catch (Exception ex) when (ex is OperationCanceledException or JsonException or WebSocketException)
        {
            hello = null;
        }
        if (hello is null || hello.Type != "hello")
        {
            await CloseAsync(socket, WebSocketCloseStatus.PolicyViolation, "expected hello");
            return;
        }
        if (ContractVersion.MajorOf(hello.Contract) != ContractVersion.Major)
        {
            await CloseAsync(socket, (WebSocketCloseStatus)CloseCodes.UnsupportedContract, "unsupported contract");
            return;
        }
        if (hello.PipelineId != pipeline)
        {
            await CloseAsync(socket, (WebSocketCloseStatus)CloseCodes.Unauthorized, "pipeline_id does not belong to this key");
            return;
        }

        var link = new PipelineLink(pipeline, socket) { Hello = hello };
        var old = registry.Replace(link);
        if (old is not null)
        {
            await old.CloseAsync(CloseCodes.Replaced, "replaced by a newer connection");
        }
        log.LogInformation("Pipeline {Pipeline} connected ({Software}, {Cameras} cameras)",
            pipeline, hello.SoftwareVersion, hello.Cameras.Count);
        await broadcaster.PublishPipelineAsync(pipeline, linked: true);
        try
        {
            await link.SendAsync(new WelcomeMessage(ContractVersion.Current, DateTimeOffset.UtcNow), aborted);
            while (true)
            {
                var text = await WebSocketText.ReceiveAsync(socket, MaxMessageBytes, aborted);
                if (text is null)
                {
                    break;
                }
                if (Handle(pipeline, text, registry, log) is { } live)
                {
                    await broadcaster.PublishLiveAsync(pipeline, live.State, live.ReceivedAt);
                }
            }
            await CloseAsync(socket, WebSocketCloseStatus.NormalClosure, "bye");
        }
        catch (Exception ex) when (ex is OperationCanceledException or WebSocketException or InvalidDataException)
        {
            log.LogInformation("Pipeline {Pipeline} link ended: {Reason}", pipeline, ex.Message);
        }
        finally
        {
            registry.Remove(link);
            if (!registry.IsLinked(pipeline)) // not replaced by a newer link
            {
                await broadcaster.PublishPipelineAsync(pipeline, linked: false);
            }
        }
    }

    /// <summary>Handles one message; returns the live state if it was one.</summary>
    private static LiveSnapshot? Handle(string pipeline, string text, LinkRegistry registry, ILogger log)
    {
        try
        {
            using var document = JsonDocument.Parse(text);
            var root = document.RootElement;
            var type = root.TryGetProperty("type", out var t) ? t.GetString() : null;
            switch (type)
            {
                case "live" when root.TryGetProperty("state", out var state):
                    registry.SetLive(pipeline, state);
                    return registry.GetLive(pipeline);
                case "command_result":
                    var result = root.Deserialize<CommandResultMessage>(ContractJson.Options);
                    if (result is not null)
                    {
                        registry.Complete(result);
                    }
                    break;
                default:
                    break; // unknown messages are ignored (minor versions may add some)
            }
        }
        catch (JsonException ex)
        {
            log.LogWarning("Pipeline {Pipeline} sent an unreadable message: {Error}", pipeline, ex.Message);
        }
        return null;
    }

    private static async Task CloseAsync(WebSocket socket, WebSocketCloseStatus status, string reason)
    {
        try
        {
            if (socket.State is WebSocketState.Open or WebSocketState.CloseReceived)
            {
                await socket.CloseAsync(status, reason, CancellationToken.None);
            }
        }
        catch (WebSocketException)
        {
        }
    }
}
