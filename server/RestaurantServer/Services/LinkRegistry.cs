// The pipelines' links (contract §7–§8): one WebSocket per pipeline, the latest live
// state of each, and commands with their results.

using System.Collections.Concurrent;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using RestaurantServer.Contract;

namespace RestaurantServer.Services;

/// <summary>One open link. Sends are serialised: commands come from other requests.</summary>
public sealed class PipelineLink(string pipelineId, WebSocket socket)
{
    private readonly SemaphoreSlim _send = new(1, 1);

    public string PipelineId { get; } = pipelineId;
    public DateTimeOffset ConnectedAt { get; } = DateTimeOffset.UtcNow;
    public HelloMessage? Hello { get; set; }

    public async Task SendAsync<T>(T message, CancellationToken ct)
    {
        var bytes = JsonSerializer.SerializeToUtf8Bytes(message, ContractJson.Options);
        await _send.WaitAsync(ct);
        try
        {
            await socket.SendAsync(bytes, WebSocketMessageType.Text, endOfMessage: true, ct);
        }
        finally
        {
            _send.Release();
        }
    }

    /// <summary>Close from outside the link's own loop (a newer link replaced it).</summary>
    public async Task CloseAsync(int code, string reason)
    {
        try
        {
            if (socket.State == WebSocketState.Open)
            {
                await socket.CloseOutputAsync((WebSocketCloseStatus)code, reason, CancellationToken.None);
            }
        }
        catch (WebSocketException)
        {
        }
    }
}

public sealed record LiveSnapshot(JsonElement State, DateTimeOffset ReceivedAt, long Count);

public sealed class LinkRegistry(ILogger<LinkRegistry> log, TimeProvider clock)
{
    private readonly ConcurrentDictionary<string, PipelineLink> _links = new();
    private readonly ConcurrentDictionary<string, LiveSnapshot> _live = new();
    private readonly ConcurrentDictionary<string, (PipelineLink Link, TaskCompletionSource<CommandResultMessage> Result)> _pending = new();

    public bool IsLinked(string pipelineId) => _links.ContainsKey(pipelineId);

    /// <summary>The pipelines connected now.</summary>
    public IReadOnlyList<string> LinkedIds => _links.Keys.Order(StringComparer.Ordinal).ToList();

    public PipelineLink? Get(string pipelineId) => _links.GetValueOrDefault(pipelineId);

    /// <summary>Register a new link; returns the older one it replaces (to be closed 4410).</summary>
    public PipelineLink? Replace(PipelineLink link)
    {
        PipelineLink? old = null;
        _links.AddOrUpdate(link.PipelineId, link, (_, existing) =>
        {
            old = existing;
            return link;
        });
        return old;
    }

    /// <summary>The link has ended: its commands still waiting fail now, not at their timeout.</summary>
    public void Remove(PipelineLink link)
    {
        _links.TryRemove(new KeyValuePair<string, PipelineLink>(link.PipelineId, link));
        foreach (var (id, pending) in _pending)
        {
            if (ReferenceEquals(pending.Link, link))
            {
                pending.Result.TrySetException(new LinkClosedException(link.PipelineId));
            }
        }
    }

    public void SetLive(string pipelineId, JsonElement state)
    {
        var clone = state.Clone();
        var now = clock.GetUtcNow(); // the same clock as the alert checks (Module 3.14)
        _live.AddOrUpdate(pipelineId,
            _ => new LiveSnapshot(clone, now, 1),
            (_, old) => new LiveSnapshot(clone, now, old.Count + 1));
    }

    public LiveSnapshot? GetLive(string pipelineId) => _live.GetValueOrDefault(pipelineId);

    public IEnumerable<(string PipelineId, LiveSnapshot Snapshot)> AllLive() =>
        _live.OrderBy(kv => kv.Key).Select(kv => (kv.Key, kv.Value));

    /// <summary>Send a command and wait for its result (contract §8).</summary>
    public async Task<CommandResultMessage> SendCommandAsync(
        string pipelineId, CommandMessage command, TimeSpan timeout, CancellationToken ct)
    {
        var link = Get(pipelineId) ?? throw new InvalidOperationException($"Pipeline '{pipelineId}' has no link");
        var pending = new TaskCompletionSource<CommandResultMessage>(TaskCreationOptions.RunContinuationsAsynchronously);
        if (!_pending.TryAdd(command.CommandId, (link, pending)))
        {
            throw new InvalidOperationException($"Command '{command.CommandId}' is already waiting");
        }
        try
        {
            await link.SendAsync(command, ct);
            return await pending.Task.WaitAsync(timeout, ct);
        }
        finally
        {
            _pending.TryRemove(command.CommandId, out _);
        }
    }

    public void Complete(CommandResultMessage result)
    {
        if (_pending.TryGetValue(result.CommandId, out var pending))
        {
            pending.Result.TrySetResult(result);
        }
        else
        {
            log.LogInformation("Result for command {Command} that nobody waits for", result.CommandId);
        }
    }
}

public sealed class LinkClosedException(string pipelineId)
    : Exception($"The link of pipeline '{pipelineId}' closed before the command was answered");

public static class WebSocketText
{
    /// <summary>The next text message (frames joined), or null when the socket closes.</summary>
    public static async Task<string?> ReceiveAsync(WebSocket socket, int maxBytes, CancellationToken ct)
    {
        var buffer = new byte[16 * 1024];
        using var message = new MemoryStream();
        while (true)
        {
            var result = await socket.ReceiveAsync(buffer, ct);
            if (result.MessageType == WebSocketMessageType.Close)
            {
                return null;
            }
            message.Write(buffer, 0, result.Count);
            if (message.Length > maxBytes)
            {
                throw new InvalidDataException($"message larger than {maxBytes} bytes");
            }
            if (result.EndOfMessage)
            {
                return Encoding.UTF8.GetString(message.GetBuffer(), 0, (int)message.Length);
            }
        }
    }
}
