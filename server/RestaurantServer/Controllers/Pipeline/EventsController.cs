// POST /pipeline/v1/events (contract §4): a batch of event messages from a pipeline,
// authorised by the pipeline's key (not a user sign-in).

using System.Text.Json;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Contract;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Pipeline;

[Route("pipeline/v1/events")]
public sealed class EventsController(PipelineKeys keys, EventIngestor ingestor) : ControllerBase
{
    public const int MaxMessages = 500;

    [HttpPost]
    public async Task<IResult> Post(CancellationToken ct)
    {
        var pipeline = keys.PipelineFor(Request.Headers.Authorization);
        if (pipeline is null)
        {
            return ApiResults.Error(401, "unauthorized", "Unknown or missing pipeline key");
        }
        JsonDocument document;
        try
        {
            document = await JsonDocument.ParseAsync(Request.Body, cancellationToken: ct);
        }
        catch (JsonException)
        {
            return ApiResults.Error(400, "invalid", "The body is not JSON");
        }
        using (document)
        {
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object
                || !root.TryGetProperty("messages", out var messages)
                || messages.ValueKind != JsonValueKind.Array)
            {
                return ApiResults.Error(400, "invalid", "The body is not an EventBatch (no 'messages' list)");
            }
            var contract = root.TryGetProperty("contract", out var c) && c.ValueKind == JsonValueKind.String
                ? c.GetString()
                : null;
            if (ContractVersion.MajorOf(contract) != ContractVersion.Major)
            {
                return ApiResults.Error(409, "unsupported_contract", $"Contract '{contract}' is not supported");
            }
            var claimed = root.TryGetProperty("pipeline_id", out var p) && p.ValueKind == JsonValueKind.String
                ? p.GetString()
                : null;
            if (claimed != pipeline)
            {
                return ApiResults.Error(401, "unauthorized", "pipeline_id does not belong to this key");
            }
            if (messages.GetArrayLength() > MaxMessages)
            {
                return ApiResults.Error(413, "too_large", $"At most {MaxMessages} messages per batch");
            }
            var result = await ingestor.IngestAsync(pipeline, messages, ct);
            return Results.Json(result, ContractJson.Options);
        }
    }
}
