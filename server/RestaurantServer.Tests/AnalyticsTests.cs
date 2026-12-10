using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Nodes;
using RestaurantServer.Services;
using RestaurantServer.Contract;
using RestaurantServer.Data;

namespace RestaurantServer.Tests;

/// <summary>Module 3.14: every figure against an answer worked out by hand.</summary>
public class AnalyticsTests : IClassFixture<ServerFactory>
{
    private readonly ServerFactory _server;

    public AnalyticsTests(ServerFactory server) => _server = server;

    private static readonly DateTimeOffset Monday9 = new(2026, 12, 7, 9, 0, 0, TimeSpan.Zero);

    private static SessionRecord Session(string table, string status, double? seconds, int peak,
        bool isShort = false, double? cleaning = null) => new()
    {
        PipelineId = "p", CameraId = "c", TableId = table, Status = status, DurationSeconds = seconds,
        PeakCount = peak, Short = isShort, NeededCleaning = cleaning is not null, CleaningDelaySeconds = cleaning,
        StartedAt = Monday9,
    };

    private static HourlyMetricRecord Hour(string table, DateTimeOffset hour, double inUse, double unobserved, double guests) => new()
    {
        PipelineId = "p", CameraId = "c", TableId = table, Hour = hour,
        InUseSeconds = inUse, UnobservedSeconds = unobserved, GuestSeconds = guests,
    };

    private static readonly SessionRecord[] Sessions =
    [
        Session("T1", "completed", 1800, 1, cleaning: 60),
        Session("T2", "completed", 3600, 4, cleaning: 120),
        Session("T2", "completed", 5400, 6, cleaning: 180),
        Session("T1", "completed", 120, 2, isShort: true, cleaning: 240),
        Session("T1", "abandoned", null, 1, cleaning: 600),
        Session("T2", "open", null, 3),
    ];

    private static readonly HourlyMetricRecord[] Hours =
    [
        Hour("T1", Monday9, 1800, 0, 1800),
        Hour("T2", Monday9, 2400, 600, 9600),
        Hour("T3", Monday9.AddHours(1), 900, 0, 900), // no capacity known: left out of seat use only
    ];

    private static readonly Dictionary<(string, string, string), int> Capacities = new()
    {
        [("p", "c", "T1")] = 4,
        [("p", "c", "T2")] = 4,
    };

    private static JsonObject Run(TimeZoneInfo zone) =>
        JsonNode.Parse(JsonSerializer.Serialize(AnalyticsCalculator.Compute(Sessions, Hours, Capacities, zone), ContractJson.Options))!.AsObject();

    [Fact]
    public void Sessions_and_dining_times()
    {
        var s = Run(TimeZoneInfo.Utc)["sessions"]!;
        Assert.Equal(3, (int)s["completed"]!);
        Assert.Equal(1, (int)s["short_excluded"]!);
        Assert.Equal(1, (int)s["abandoned"]!);
        Assert.Equal(1, (int)s["open"]!);
        Assert.Equal(3600, (double)s["average_seconds"]!); // (1800 + 3600 + 5400) / 3
        Assert.Equal(3600, (double)s["median_seconds"]!);
        var parties = s["by_party"]!.AsArray().Select(p => ((string)p!["party"]!, (int)p["sessions"]!, (double)p["average_seconds"]!));
        Assert.Equal(new[] { ("1", 1, 1800.0), ("4", 1, 3600.0), ("5+", 1, 5400.0) }, parties);
    }

    [Fact]
    public void Turnover_and_utilisation()
    {
        var r = Run(TimeZoneInfo.Utc);
        // observed: 3600 + (3600 − 600) + 3600 = 10200 s = 2.833 table-hours
        Assert.Equal(2.83, (double)r["turnover"]!["table_hours_observed"]!);
        Assert.Equal(1.059, (double)r["turnover"]!["sessions_per_table_hour"]!); // 3 / 2.8333
        Assert.Equal(0.5, (double)r["utilisation"]!["time"]!); // (1800 + 2400 + 900) / 10200
        // seats: (1800 + 9600) / (4 × 3600 + 4 × 3000) = 11400 / 26400
        Assert.Equal(0.4318, (double)r["utilisation"]!["seats"]!);
    }

    [Fact]
    public void Cleaning_delay()
    {
        var c = Run(TimeZoneInfo.Utc)["cleaning"]!;
        Assert.Equal(5, (int)c["sessions_needing"]!);
        Assert.Equal(240, (double)c["average_delay_seconds"]!); // (60 + 120 + 180 + 240 + 600) / 5
        Assert.Equal(456, (double)c["p90_delay_seconds"]!);     // 240 + 0.6 × (600 − 240)
    }

    [Fact]
    public void Heatmap_in_the_restaurants_time_zone()
    {
        var utc = Run(TimeZoneInfo.Utc)["heatmap"]!.AsArray()
            .Select(c => ((int)c!["weekday"]!, (int)c["hour"]!, (double)c["use"]!, (double)c["observed_hours"]!));
        Assert.Equal(new[] { (0, 9, 0.6364, 1.83), (0, 10, 0.25, 1.0) }, utc); // 4200 / 6600; 900 / 3600

        var karachi = Run(TimeZoneInfo.FindSystemTimeZoneById("Asia/Karachi"))["heatmap"]!.AsArray()
            .Select(c => ((int)c!["weekday"]!, (int)c["hour"]!));
        Assert.Equal(new[] { (0, 14), (0, 15) }, karachi); // UTC+5
    }

    [Fact]
    public void Party_size_against_table_size()
    {
        var f = Run(TimeZoneInfo.Utc)["party_fit"]!;
        Assert.Equal(3, (int)f["sessions_with_capacity"]!);
        Assert.Equal(0.3333, (double)f["half_empty_share"]!); // 1 of 4 seats used; 4 of 4; 6 at 4
        Assert.Equal(1.0, (double)f["average_empty_seats"]!);  // (3 + 0 + 0) / 3
        var pairs = f["pairs"]!.AsArray().Select(p => ((int)p!["party"]!, (int)p["capacity"]!, (int)p["sessions"]!));
        Assert.Equal(new[] { (1, 4, 1), (4, 4, 1), (6, 4, 1) }, pairs);
    }

    [Fact]
    public void Nothing_recorded_gives_empty_figures_not_errors()
    {
        var r = JsonNode.Parse(JsonSerializer.Serialize(
            AnalyticsCalculator.Compute([], [], new Dictionary<(string, string, string), int>(), TimeZoneInfo.Utc), ContractJson.Options))!;
        Assert.Equal(0, (int)r["sessions"]!["completed"]!);
        Assert.Null(r["sessions"]!["average_seconds"]);
        Assert.Null(r["turnover"]!["sessions_per_table_hour"]);
        Assert.Null(r["utilisation"]!["time"]);
        Assert.Empty(r["heatmap"]!.AsArray());
    }

    [Fact]
    public async Task The_endpoint_on_the_example_recording()
    {
        // contracts/v1 example: one 48-minute meal for 2 at a 2-seat table, 13:02–13:50 UTC on Wed 9 Dec
        var batch = Contracts.FreshBatch();
        var camera = (string)batch["messages"]![0]!["camera_id"]!;
        Assert.Equal(HttpStatusCode.OK, (await _server.Pipeline_().PostAsync("/pipeline/v1/events", Contracts.Json(batch))).StatusCode);
        var admin = await SignIn();

        var r = (await admin.GetFromJsonAsync<JsonObject>(
            $"/api/v1/analytics/summary?camera_id={camera}&from=2026-12-09T00:00:00Z&to=2026-12-10T00:00:00Z"))!;
        Assert.Equal(1, (int)r["sessions"]!["completed"]!);
        Assert.Equal(2880, (double)r["sessions"]!["average_seconds"]!);
        Assert.Equal(1.0, (double)r["turnover"]!["sessions_per_table_hour"]!);
        Assert.Equal(0.8, (double)r["utilisation"]!["time"]!);   // 2880 / 3600
        Assert.Equal(0.76, (double)r["utilisation"]!["seats"]!); // 5472 / (2 × 3600), as the pipeline said
        Assert.Equal(300, (double)r["cleaning"]!["average_delay_seconds"]!);
        Assert.Equal(0.0, (double)r["party_fit"]!["half_empty_share"]!);
        Assert.Equal("Asia/Karachi", (string)r["timezone"]!);
        var cell = Assert.Single(r["heatmap"]!.AsArray())!;
        Assert.Equal((2, 18), ((int)cell["weekday"]!, (int)cell["hour"]!)); // Wednesday, 13:00 UTC = 18:00 PKT

        var before = (await admin.GetFromJsonAsync<JsonObject>(
            $"/api/v1/analytics/summary?camera_id={camera}&from=2026-12-08T00:00:00Z&to=2026-12-09T00:00:00Z"))!;
        Assert.Equal(0, (int)before["sessions"]!["completed"]!); // outside the period
    }

    [Theory]
    [InlineData("from=2026-12-09T00:00:00", 422)]                                  // no time zone
    [InlineData("from=2026-12-10T00:00:00Z&to=2026-12-09T00:00:00Z", 422)]         // backwards
    [InlineData("from=2024-01-01T00:00:00Z&to=2026-12-09T00:00:00Z", 422)]         // over a year
    [InlineData("camera_id=no-such-camera", 404)]
    [InlineData("", 200)]                                                           // the last 7 days
    public async Task Bad_requests_are_explained(string query, int status)
    {
        var admin = await SignIn();
        var response = await admin.GetAsync($"/api/v1/analytics/summary?{query}");
        Assert.Equal(status, (int)response.StatusCode);
    }

    [Fact]
    public async Task Signed_out_is_refused()
    {
        var response = await _server.CreateClient().GetAsync("/api/v1/analytics/summary");
        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
    }

    private async Task<HttpClient> SignIn()
    {
        var client = _server.CreateClient(new Microsoft.AspNetCore.Mvc.Testing.WebApplicationFactoryClientOptions { HandleCookies = true });
        var response = await client.PostAsJsonAsync("/api/v1/auth/login",
            new { user_name = ServerFactory.AdminUser, password = ServerFactory.AdminPassword });
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        return client;
    }
}
