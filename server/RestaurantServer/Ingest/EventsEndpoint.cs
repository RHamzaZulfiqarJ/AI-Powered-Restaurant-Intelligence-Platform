// POST /pipeline/v1/events (contract §4).

using System.Text.Json;
using RestaurantServer.Contract;

namespace RestaurantServer.Ingest;

public static class EventsEndpoint
{
    public const int MaxMessages = 500;

    public static void MapEvents(this IEndpointRouteBuilder app) =>
        app.MapPost("/pipeline/v1/events", HandleAsync);

    private static async Task<IResult> HandleAsync(
        HttpRequest request, PipelineKeys keys, EventIngestor ingestor, CancellationToken ct)
    {
        var pipeline = keys.PipelineFor(request.Headers.Authorization);
        if (pipeline is null)
        {
            return Error(401, "unauthorized", "Unknown or missing pipeline key");
        }
        JsonDocument document;
        try
        {
            document = await JsonDocument.ParseAsync(request.Body, cancellationToken: ct);
        }
        catch (JsonException)
        {
            return Error(400, "invalid", "The body is not JSON");
        }
        using (document)
        {
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object
                || !root.TryGetProperty("messages", out var messages)
                || messages.ValueKind != JsonValueKind.Array)
            {
                return Error(400, "invalid", "The body is not an EventBatch (no 'messages' list)");
            }
            var contract = root.TryGetProperty("contract", out var c) && c.ValueKind == JsonValueKind.String
                ? c.GetString()
                : null;
            if (ContractVersion.MajorOf(contract) != ContractVersion.Major)
            {
                return Error(409, "unsupported_contract", $"Contract '{contract}' is not supported");
            }
            var claimed = root.TryGetProperty("pipeline_id", out var p) && p.ValueKind == JsonValueKind.String
                ? p.GetString()
                : null;
            if (claimed != pipeline)
            {
                return Error(401, "unauthorized", "pipeline_id does not belong to this key");
            }
            if (messages.GetArrayLength() > MaxMessages)
            {
                return Error(413, "too_large", $"At most {MaxMessages} messages per batch");
            }
            var result = await ingestor.IngestAsync(pipeline, messages, ct);
            return Results.Json(result, ContractJson.Options);
        }
    }

    public static IResult Error(int status, string code, string message) =>
        Results.Json(ErrorBody.Of(code, message), ContractJson.Options, statusCode: status);
}
