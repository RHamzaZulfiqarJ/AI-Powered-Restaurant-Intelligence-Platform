using System.Net;
using System.Net.Http.Json;
using System.Runtime.CompilerServices;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.Data.Sqlite;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Logging.Abstractions;
using RestaurantServer.Data;

namespace RestaurantServer.Tests;

/// <summary>3.15b: the one-time copy of an older SQLite server database into SQL Server.</summary>
public class ImportTests
{
    private const string OldUser = "olduser";
    private const string OldPassword = "Old-user-pass-1!";
    private static readonly DateTimeOffset Started = new(2026, 12, 8, 17, 24, 46, 382, TimeSpan.Zero);

    private static string SchemaFile([CallerFilePath] string here = "") =>
        Path.Combine(Path.GetDirectoryName(here)!, "Fixtures", "sqlite-schema-3.15.sql");

    /// <summary>A SQLite file with the schema of 3.11–3.15 and a little of everything (ids chosen, not 1).</summary>
    private static string OldDatabase()
    {
        var path = Path.Combine(Path.GetTempPath(), $"restaurant-old-{Guid.NewGuid():N}.db");
        using var connection = new SqliteConnection($"Data Source={path};Pooling=False");
        connection.Open();
        Execute(connection, File.ReadAllText(SchemaFile()));
        var user = new AppUser { Id = "user-1", UserName = OldUser };
        var hash = new PasswordHasher<AppUser>().HashPassword(user, OldPassword);
        Execute(connection, $"""
            INSERT INTO AspNetRoles (Id, Name, NormalizedName, ConcurrencyStamp) VALUES ('role-admin', 'admin', 'ADMIN', 'x');
            INSERT INTO AspNetUsers (Id, Branches, UserName, NormalizedUserName, EmailConfirmed, PasswordHash, SecurityStamp,
                ConcurrencyStamp, PhoneNumberConfirmed, TwoFactorEnabled, LockoutEnd, LockoutEnabled, AccessFailedCount)
                VALUES ('user-1', '*', '{OldUser}', 'OLDUSER', 0, '{hash}', 'STAMP', 'c', 0, 0, NULL, 1, 0);
            INSERT INTO AspNetUserRoles (UserId, RoleId) VALUES ('user-1', 'role-admin');
            INSERT INTO Cameras (Id, BranchId, Name, Timezone, SourceType, ProcessingFps, PipelineId, MessageId, CameraId,
                ReceivedAt, UpsertKey, Revision)
                VALUES (7, 'b1', 'Old room', 'Asia/Karachi', 'rtsp', 3.0, 'restaurant-01', 'm-cam', 'cam-old',
                {Started.UtcTicks}, 'cam-old', {Started.UtcTicks});
            INSERT INTO Sessions (Id, TableId, SessionNo, StartedAt, EndedAt, ClearedAt, Status, DurationSeconds, AwaySeconds,
                UnobservedSeconds, PeakCount, AvgCount, NeededCleaning, CleaningDelaySeconds, Short, PipelineId, MessageId,
                CameraId, ReceivedAt, UpsertKey, Revision)
                VALUES (12, 'A35', 1, {Started.UtcTicks}, {Started.AddSeconds(255.660564).UtcTicks}, NULL, 'completed',
                255.660564, 0, 0, 1, 1.0, 1, 30.5, 0, 'restaurant-01', 'm-session', 'cam-old', {Started.UtcTicks},
                'cam-old|A35|{Started.UtcTicks}', {Started.UtcTicks});
            INSERT INTO Alerts (Id, ConditionKey, Type, Severity, PipelineId, CameraId, TableId, Message, RaisedAt, ClearedAt,
                AcknowledgedAt, AcknowledgedBy)
                VALUES (42, 'link_lost|restaurant-01', 'link_lost', 'critical', 'restaurant-01', NULL, NULL,
                'Pipeline restaurant-01: no connection for 20 s', {Started.UtcTicks}, {Started.AddSeconds(20).UtcTicks},
                NULL, NULL);
            """);
        return path;
    }

    private static void Execute(SqliteConnection connection, string sql)
    {
        using var command = connection.CreateCommand();
        command.CommandText = sql;
        command.ExecuteNonQuery();
    }

    private static ServerDbContext Context(string database) =>
        new(new DbContextOptionsBuilder<ServerDbContext>().UseSqlServer(TestDatabases.ConnectionString(database)).Options);

    [Fact]
    public async Task Every_row_is_copied_and_the_server_works_with_it()
    {
        var file = OldDatabase();
        var name = TestDatabases.NewName();
        try
        {
            await using (var db = Context(name))
            {
                Database.Migrate(db);
                var results = await SqliteImport.RunAsync(db, file, NullLogger.Instance);
                Assert.All(results, r => Assert.Equal(r.Source, r.Target));
                Assert.Equal(1, results.Single(r => r.Table == "Sessions").Target);
                Assert.Equal(1, results.Single(r => r.Table == "AspNetUsers").Target);
                Assert.Contains(results, r => r.Table == "CommandLog"); // in the file too (3.15)
                var session = await db.Sessions.SingleAsync();
                Assert.Equal((12L, Started, 255.660564), (session.Id, session.StartedAt, session.DurationSeconds!.Value)); // ids kept, exact
                Assert.True(session.NeededCleaning);
            }

            using var server = new ServerFactory { DatabaseName = name, KeepDatabase = true };
            var client = server.CreateClient(new WebApplicationFactoryClientOptions { HandleCookies = true });
            var login = await client.PostAsJsonAsync("/api/v1/auth/login", new { user_name = OldUser, password = OldPassword });
            Assert.Equal(HttpStatusCode.OK, login.StatusCode); // the password hash came along
            var sessions = (await client.GetFromJsonAsync<JsonObject>("/api/v1/history/sessions?camera_id=cam-old"))!;
            Assert.Equal(1, (int)sessions["count"]!);
            Assert.Equal(Started, (DateTimeOffset)sessions["items"]![0]!["started_at"]!);
            var alerts = (await client.GetFromJsonAsync<JsonArray>("/api/v1/alerts?active=false"))!;
            Assert.Equal(42, (int)Assert.Single(alerts)!["id"]!);
        }
        finally
        {
            TestDatabases.Drop(name);
            SqliteConnection.ClearAllPools();
            File.Delete(file);
        }
    }

    [Fact]
    public async Task Only_an_empty_database_is_filled()
    {
        var file = OldDatabase();
        using var server = new ServerFactory(); // started: the first admin exists
        server.CreateClient();
        try
        {
            await using var db = Context(server.DatabaseName);
            var error = await Assert.ThrowsAsync<InvalidOperationException>(() => SqliteImport.RunAsync(db, file, NullLogger.Instance));
            Assert.Contains("already has data", error.Message);
        }
        finally
        {
            SqliteConnection.ClearAllPools();
            File.Delete(file);
        }
    }

    [Theory]
    [InlineData(638_999_999_999_999_999L, typeof(DateTimeOffset))]
    [InlineData(1L, typeof(bool))]
    [InlineData(3L, typeof(int?))]
    [InlineData(2.5, typeof(double))]
    public void Values_are_converted_to_the_property_type(object value, Type type)
    {
        var converted = SqliteImport.Convert(value, type);
        Assert.IsType(Nullable.GetUnderlyingType(type) ?? type, converted);
    }
}
