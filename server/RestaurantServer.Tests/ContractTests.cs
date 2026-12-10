using System.Text.Json;
using System.Text.Json.Nodes;
using RestaurantServer.Contract;

namespace RestaurantServer.Tests;

/// <summary>The C# types read every example of contracts/v1 and keep every field.</summary>
public class ContractTests
{
    [Fact]
    public void Example_batch_reads_into_the_eight_message_types()
    {
        var batch = JsonSerializer.Deserialize<EventBatch>(Contracts.Example("event-batch.json"), ContractJson.Options)!;
        Assert.Equal("1.0", batch.Contract);
        Assert.Equal(
            ["CameraMessage", "LayoutVersionMessage", "RunMessage", "StateChangeMessage",
             "PartySizeChangeMessage", "SessionMessage", "HourlyMetricsMessage", "CameraHealthMessage"],
            batch.Messages.Select(m => m.GetType().Name));
        var change = Assert.IsType<StateChangeMessage>(batch.Messages[3]);
        Assert.Equal("occupied", change.ToState);
        Assert.Equal(TimeSpan.Zero, change.At.Offset);
    }

    [Theory]
    [InlineData("event-batch.json")]
    [InlineData("batch-result.json")]
    public void Nothing_is_lost_when_written_back(string example)
    {
        var original = JsonNode.Parse(Contracts.Example(example))!;
        object value = example == "event-batch.json"
            ? JsonSerializer.Deserialize<EventBatch>(original.ToJsonString(), ContractJson.Options)!
            : JsonSerializer.Deserialize<BatchResult>(original.ToJsonString(), ContractJson.Options)!;
        var written = JsonNode.Parse(JsonSerializer.Serialize(value, value.GetType(), ContractJson.Options))!;
        AssertSameKeys(original, written, "$");
    }

    [Fact]
    public void Link_examples_read()
    {
        var hello = JsonSerializer.Deserialize<HelloMessage>(Contracts.Example("link-hello.json"), ContractJson.Options)!;
        Assert.Equal("restaurant-01", hello.PipelineId);
        var command = JsonSerializer.Deserialize<CommandMessage>(Contracts.Example("link-command.json"), ContractJson.Options)!;
        Assert.Contains(command.Name, CommandMessage.Names);
        var result = JsonSerializer.Deserialize<CommandResultMessage>(
            Contracts.Example("link-command-result-refused.json"), ContractJson.Options)!;
        Assert.Equal("invalid_layout", result.Code);
        var live = JsonSerializer.Deserialize<LiveEnvelope>(Contracts.Example("link-live.json"), ContractJson.Options)!;
        Assert.Equal("update", live.State.GetProperty("type").GetString());
    }

    [Fact]
    public void Type_is_written_first_and_names_are_snake_case()
    {
        var batch = JsonSerializer.Deserialize<EventBatch>(Contracts.Example("event-batch.json"), ContractJson.Options)!;
        var json = JsonSerializer.Serialize(batch.Messages[0], ContractJson.Options);
        Assert.StartsWith("{\"type\":\"camera\"", json);
        Assert.Contains("\"processing_fps\"", json);
    }

    private static void AssertSameKeys(JsonNode? original, JsonNode? written, string path)
    {
        if (original is JsonObject o)
        {
            var w = Assert.IsType<JsonObject>(written);
            foreach (var (key, value) in o)
            {
                Assert.True(w.ContainsKey(key), $"{path}.{key} was dropped");
                AssertSameKeys(value, w[key], $"{path}.{key}");
            }
        }
        else if (original is JsonArray a)
        {
            var w = Assert.IsType<JsonArray>(written);
            Assert.Equal(a.Count, w.Count);
            for (var i = 0; i < a.Count; i++)
            {
                AssertSameKeys(a[i], w[i], $"{path}[{i}]");
            }
        }
    }
}
