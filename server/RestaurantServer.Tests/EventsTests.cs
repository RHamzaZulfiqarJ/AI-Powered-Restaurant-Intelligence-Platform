using System.Net;
using System.Text;
using System.Text.Json.Nodes;
using Microsoft.Extensions.DependencyInjection;
using RestaurantServer.Data;

namespace RestaurantServer.Tests;

/// <summary>POST /pipeline/v1/events: storage rules and answers (contract §4–§6).</summary>
public class EventsTests : IClassFixture<ServerFactory>
{
    private readonly ServerFactory _server;

    public EventsTests(ServerFactory server) => _server = server;

    [Fact]
    public async Task Stored_once_then_all_duplicates()
    {
        var client = _server.Pipeline_();
        var batch = Contracts.FreshBatch();
        var first = await Contracts.ReadObject(await client.PostAsync("/pipeline/v1/events", Contracts.Json(batch)));
        Assert.Equal(8, (int)first["stored"]!);
        Assert.Equal(0, (int)first["duplicates"]!);
        Assert.Empty(first["rejected"]!.AsArray());
        var again = await Contracts.ReadObject(await client.PostAsync("/pipeline/v1/events", Contracts.Json(batch)));
        Assert.Equal(0, (int)again["stored"]!);
        Assert.Equal(8, (int)again["duplicates"]!);

        using var scope = _server.Services.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
        var camera = (string)batch["messages"]![0]!["camera_id"]!;
        Assert.Single(db.StateChanges.Where(x => x.CameraId == camera));
        Assert.Single(db.Sessions.Where(x => x.CameraId == camera));
    }

    [Fact]
    public async Task Newer_revision_replaces_older_is_ignored()
    {
        var client = _server.Pipeline_();
        var session = Contracts.FreshBatch()["messages"]!.AsArray().First(m => (string)m!["type"]! == "session")!;
        var revision = DateTimeOffset.Parse((string)session["revision"]!);

        async Task<JsonObject> Send(int minutes, int peak)
        {
            var copy = session.DeepClone();
            copy["id"] = Guid.NewGuid().ToString();
            copy["revision"] = revision.AddMinutes(minutes).ToString("O");
            copy["peak_count"] = peak;
            var batch = Contracts.FreshBatch();
            batch["messages"] = new JsonArray(copy);
            return await Contracts.ReadObject(await client.PostAsync("/pipeline/v1/events", Contracts.Json(batch)));
        }

        Assert.Equal(1, (int)(await Send(0, 2))["stored"]!);
        Assert.Equal(1, (int)(await Send(10, 3))["stored"]!);
        Assert.Equal(1, (int)(await Send(5, 9))["duplicates"]!);
        using var scope = _server.Services.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
        var stored = db.Sessions.Single(x => x.CameraId == (string)session["camera_id"]!);
        Assert.Equal(3, stored.PeakCount); // the newest, not the last received
    }

    [Fact]
    public async Task Bad_messages_are_rejected_alone()
    {
        var client = _server.Pipeline_();
        var batch = Contracts.FreshBatch();
        var messages = batch["messages"]!.AsArray();
        messages.Add(new JsonObject { ["type"] = "coffee_order", ["id"] = "x1", ["camera_id"] = "c" });
        var bad = messages.First(m => (string)m!["type"]! == "state_change")!.DeepClone();
        bad["id"] = "x2";
        bad["to_state"] = "dancing";
        messages.Add(bad);
        var result = await Contracts.ReadObject(await client.PostAsync("/pipeline/v1/events", Contracts.Json(batch)));
        Assert.Equal(8, (int)result["stored"]!);
        var rejected = result["rejected"]!.AsArray().ToDictionary(r => (string)r!["id"]!, r => (string)r!["code"]!);
        Assert.Equal(new Dictionary<string, string> { ["x1"] = "unknown_type", ["x2"] = "invalid" }, rejected);
    }

    [Fact]
    public async Task An_id_longer_than_its_column_is_refused_alone()
    {
        // 3.15b: ids are stored in 128-character columns (SQL Server); a longer one would be
        // a database error the pipeline resends forever, so that message alone is refused
        var client = _server.Pipeline_();
        var batch = Contracts.FreshBatch();
        var messages = batch["messages"]!.AsArray();
        var change = messages.First(m => (string)m!["type"]! == "state_change")!;
        var longest = change.DeepClone();
        longest["id"] = Guid.NewGuid().ToString();
        longest["table_id"] = new string('T', 128); // exactly the column: stored
        messages.Add(longest);
        var tooLong = change.DeepClone();
        tooLong["id"] = "x-long";
        tooLong["table_id"] = new string('T', 129);
        messages.Add(tooLong);
        var result = await Contracts.ReadObject(await client.PostAsync("/pipeline/v1/events", Contracts.Json(batch)));
        Assert.Equal(9, (int)result["stored"]!); // the 8 of the batch and the 128-character one
        var rejected = Assert.Single(result["rejected"]!.AsArray())!;
        Assert.Equal(("x-long", "invalid"), ((string)rejected["id"]!, (string)rejected["code"]!));
        Assert.Contains("table_id is 129 characters long; at most 128", (string)rejected["message"]!);
    }

    [Theory]
    [InlineData("wrong-key", null, HttpStatusCode.Unauthorized)]
    [InlineData(ServerFactory.Key, "other", HttpStatusCode.Unauthorized)] // pipeline_id of another key
    [InlineData(ServerFactory.Key, "2.0", HttpStatusCode.Conflict)]
    public async Task Refused_batches(string key, string? change, HttpStatusCode expected)
    {
        var batch = Contracts.FreshBatch();
        if (change == "other")
        {
            batch["pipeline_id"] = "other";
        }
        else if (change is not null)
        {
            batch["contract"] = change;
        }
        var response = await _server.Pipeline_(key).PostAsync("/pipeline/v1/events", Contracts.Json(batch));
        Assert.Equal(expected, response.StatusCode);
        var body = await Contracts.ReadObject(response);
        Assert.NotNull(body["error"]!["code"]);
    }

    [Fact]
    public async Task Not_json_and_too_large()
    {
        var client = _server.Pipeline_();
        var notJson = await client.PostAsync("/pipeline/v1/events",
            new StringContent("{not json", Encoding.UTF8, "application/json"));
        Assert.Equal(HttpStatusCode.BadRequest, notJson.StatusCode);
        var batch = Contracts.FreshBatch();
        var health = batch["messages"]!.AsArray().Last()!;
        batch["messages"] = new JsonArray(Enumerable.Range(0, 501).Select(_ =>
        {
            var m = health.DeepClone();
            m["id"] = Guid.NewGuid().ToString();
            return (JsonNode?)m;
        }).ToArray());
        var large = await client.PostAsync("/pipeline/v1/events", Contracts.Json(batch));
        Assert.Equal(HttpStatusCode.RequestEntityTooLarge, large.StatusCode);
    }

    [Fact]
    public async Task Concurrent_resends_store_once()
    {
        var batch = Contracts.FreshBatch();
        var answers = await Task.WhenAll(Enumerable.Range(0, 4).Select(async _ =>
            await Contracts.ReadObject(await _server.Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(batch)))));
        Assert.Equal(8, answers.Sum(a => (int)a["stored"]!));
        Assert.Equal(24, answers.Sum(a => (int)a["duplicates"]!));
    }
}
