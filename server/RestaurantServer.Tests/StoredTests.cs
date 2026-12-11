using System.Net;
using System.Net.Http.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Mvc.Testing;

namespace RestaurantServer.Tests;

/// <summary>3.16: GET /api/v1/pipelines/{id}/stored/{type} — what the server stored, for the
/// comparison with the pipeline's history.</summary>
public class StoredTests : IClassFixture<ServerFactory>
{
    private readonly ServerFactory _server;

    public StoredTests(ServerFactory server) => _server = server;

    private async Task<HttpClient> SignIn(string user = ServerFactory.AdminUser, string password = ServerFactory.AdminPassword)
    {
        var client = _server.CreateClient(new WebApplicationFactoryClientOptions { HandleCookies = true });
        var r = await client.PostAsJsonAsync("/api/v1/auth/login", new { user_name = user, password });
        Assert.Equal(HttpStatusCode.OK, r.StatusCode);
        return client;
    }

    [Fact]
    public async Task Every_stored_message_comes_back_in_pages()
    {
        var batch = Contracts.FreshBatch();
        var camera = (string)batch["messages"]![0]!["camera_id"]!;
        Assert.Equal(HttpStatusCode.OK, (await _server.Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(batch))).StatusCode);
        var admin = await SignIn();

        var changes = (await admin.GetFromJsonAsync<JsonObject>($"/api/v1/pipelines/{ServerFactory.Pipeline}/stored/state_change"))!;
        var mine = changes["items"]!.AsArray().Where(r => (string)r!["camera_id"]! == camera).ToList();
        var sent = batch["messages"]!.AsArray().Where(m => (string)m!["type"]! == "state_change").ToList();
        Assert.Equal(sent.Select(m => (string)m!["id"]!), mine.Select(r => (string)r!["message_id"]!));

        var session = (await admin.GetFromJsonAsync<JsonObject>($"/api/v1/pipelines/{ServerFactory.Pipeline}/stored/session"))!
            ["items"]!.AsArray().Single(r => (string)r!["camera_id"]! == camera)!;
        Assert.Equal(("completed", 2880.0), ((string)session["status"]!, (double)session["duration_seconds"]!)); // every column

        // pages: one row at a time until the end
        var ids = new List<long>();
        long? after = null;
        do
        {
            var page = (await admin.GetFromJsonAsync<JsonObject>(
                $"/api/v1/pipelines/{ServerFactory.Pipeline}/stored/state_change?limit=1" + (after is null ? "" : $"&after_id={after}")))!;
            ids.AddRange(page["items"]!.AsArray().Select(r => (long)r!["id"]!));
            after = (bool)page["truncated"]! ? (long)page["next_after_id"]! : null;
        }
        while (after is not null);
        Assert.Equal(changes["items"]!.AsArray().Select(r => (long)r!["id"]!), ids);

        var other = (await admin.GetFromJsonAsync<JsonObject>("/api/v1/pipelines/other/stored/state_change"))!;
        Assert.DoesNotContain(other["items"]!.AsArray(), r => (string)r!["camera_id"]! == camera); // one pipeline only
    }

    [Fact]
    public async Task Only_admins_and_only_known_types()
    {
        var admin = await SignIn();
        Assert.Equal(HttpStatusCode.NotFound, (await admin.GetAsync($"/api/v1/pipelines/{ServerFactory.Pipeline}/stored/coffee")).StatusCode);
        Assert.Equal(HttpStatusCode.Created, (await admin.PostAsJsonAsync("/api/v1/users",
            new { user_name = "stored-manager", password = "User-pass-123!", role = "manager", branches = new[] { "*" } })).StatusCode);
        var manager = await SignIn("stored-manager", "User-pass-123!");
        Assert.Equal(HttpStatusCode.Forbidden, (await manager.GetAsync($"/api/v1/pipelines/{ServerFactory.Pipeline}/stored/session")).StatusCode);
        Assert.Equal(HttpStatusCode.Unauthorized,
            (await _server.CreateClient().GetAsync($"/api/v1/pipelines/{ServerFactory.Pipeline}/stored/session")).StatusCode);
    }
}
