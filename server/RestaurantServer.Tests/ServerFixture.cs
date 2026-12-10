using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;

namespace RestaurantServer.Tests;

/// <summary>Throwaway SQL Server databases for tests (LocalDB unless RAI_TEST_SQLSERVER names another server).</summary>
public static class TestDatabases
{
    public static string Server =>
        Environment.GetEnvironmentVariable("RAI_TEST_SQLSERVER") is { Length: > 0 } s ? s : @"(localdb)\MSSQLLocalDB";

    public static string NewName() => $"RestaurantTest_{Guid.NewGuid():N}";

    public static string ConnectionString(string database) =>
        $"Server={Server};Database={database};Trusted_Connection=True;TrustServerCertificate=True";

    /// <summary>Drop the database (closing any connection still open to it).</summary>
    public static void Drop(string database)
    {
        Microsoft.Data.SqlClient.SqlConnection.ClearAllPools();
        using var connection = new Microsoft.Data.SqlClient.SqlConnection(ConnectionString("master"));
        connection.Open();
        using var command = connection.CreateCommand();
        command.CommandText =
            $"IF DB_ID(N'{database}') IS NOT NULL BEGIN ALTER DATABASE [{database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [{database}]; END";
        command.ExecuteNonQuery();
    }
}

/// <summary>The server in process, with a fresh SQL Server database and a test key.</summary>
public class ServerFactory : WebApplicationFactory<Program>
{
    public const string Key = "test-key";
    public const string Pipeline = "restaurant-01";
    public const string AdminUser = "admin";
    public const string AdminPassword = "Admin-pass-123!";

    public string DatabaseName { get; init; } = TestDatabases.NewName();

    public string ConnectionString => TestDatabases.ConnectionString(DatabaseName);

    /// <summary>Leave the database when disposed (a test opens it again).</summary>
    public bool KeepDatabase { get; init; }

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        // not Development: that would load the developer's user secrets (keys, video address)
        builder.UseEnvironment("Testing");
        builder.UseSetting("Server:EnableDevApi", "true");
        builder.UseSetting($"Pipelines:{Pipeline}:Key", Key);
        builder.UseSetting("Pipelines:other:Key", "other-key");
        builder.UseSetting("ConnectionStrings:Restaurant", ConnectionString);
        builder.UseSetting("Bootstrap:AdminUser", AdminUser);
        builder.UseSetting("Bootstrap:AdminPassword", AdminPassword);
    }

    public HttpClient Pipeline_(string key = Key)
    {
        var client = CreateClient();
        client.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", key);
        return client;
    }

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (!KeepDatabase)
        {
            TestDatabases.Drop(DatabaseName);
        }
    }
}

public static class Contracts
{
    /// <summary>contracts/v1 of the repository (found from the test's folder upwards).</summary>
    public static string Folder
    {
        get
        {
            var dir = new DirectoryInfo(Path.GetDirectoryName(SourceFile())!); // works from any build folder
            while (dir is not null && !Directory.Exists(Path.Combine(dir.FullName, "contracts", "v1")))
            {
                dir = dir.Parent;
            }
            return Path.Combine(dir?.FullName ?? throw new DirectoryNotFoundException("contracts/v1"), "contracts", "v1");
        }
    }

    private static string SourceFile([System.Runtime.CompilerServices.CallerFilePath] string path = "") => path;

    public static string Example(string name) => File.ReadAllText(Path.Combine(Folder, "examples", name));

    /// <summary>The example batch with fresh ids (and run id), so tests never collide.</summary>
    public static JsonObject FreshBatch(string pipeline = ServerFactory.Pipeline)
    {
        var batch = JsonNode.Parse(Example("event-batch.json"))!.AsObject();
        batch["pipeline_id"] = pipeline;
        var camera = $"cam-{Guid.NewGuid():N}"[..12];
        foreach (var message in batch["messages"]!.AsArray())
        {
            message!["id"] = Guid.NewGuid().ToString();
            message["camera_id"] = camera;
            if (message["run_id"] is not null)
            {
                message["run_id"] = camera + "-run";
            }
        }
        return batch;
    }

    public static StringContent Json(JsonNode node) =>
        new(node.ToJsonString(), Encoding.UTF8, "application/json");

    public static async Task<JsonObject> ReadObject(HttpResponseMessage response) =>
        JsonNode.Parse(await response.Content.ReadAsStringAsync())!.AsObject();

    public static JsonElement Element(string json) => JsonDocument.Parse(json).RootElement.Clone();
}
