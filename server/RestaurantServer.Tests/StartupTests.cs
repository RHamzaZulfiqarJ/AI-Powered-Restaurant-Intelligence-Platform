using Microsoft.AspNetCore.Hosting;
using Microsoft.Data.Sqlite;

namespace RestaurantServer.Tests;

/// <summary>Start-up problems give a clear instruction instead of a raw database error.</summary>
public class StartupTests
{
    [Fact]
    public void An_outdated_database_file_stops_with_an_instruction()
    {
        using var factory = new ServerFactory();
        using (var old = new SqliteConnection($"Data Source={factory.DatabasePath}"))
        {
            old.Open(); // an older file whose Cameras table lacks today's columns (new tables are added, changed ones cannot be)
            using var create = old.CreateCommand();
            create.CommandText = "CREATE TABLE Cameras (Id INTEGER PRIMARY KEY)";
            create.ExecuteNonQuery();
        }
        var error = Assert.ThrowsAny<Exception>(() => factory.CreateClient());
        var message = Flatten(error);
        Assert.Contains("older version", message);
        Assert.Contains("delete the database file", message);
    }

    [Fact]
    public void A_weak_first_admin_password_is_explained()
    {
        using var factory = new ServerFactory();
        using var weak = factory.WithWebHostBuilder(b => b.UseSetting("Bootstrap:AdminPassword", "password"));
        var error = Assert.ThrowsAny<Exception>(() => weak.CreateClient());
        var message = Flatten(error);
        Assert.Contains("Bootstrap:AdminPassword", message);
        Assert.Contains("at least 10 characters", message);
    }

    private static string Flatten(Exception error)
    {
        var parts = new List<string>();
        for (var e = error; e is not null; e = e.InnerException)
        {
            parts.Add(e.Message);
        }
        return string.Join(" | ", parts);
    }
}
