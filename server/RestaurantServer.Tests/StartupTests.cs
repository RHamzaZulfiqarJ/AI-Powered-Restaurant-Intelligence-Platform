using Microsoft.AspNetCore.Hosting;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;

namespace RestaurantServer.Tests;

/// <summary>Start-up problems give a clear instruction instead of a raw database error.</summary>
public class StartupTests
{
    [Fact]
    public void The_old_SQLite_setting_stops_with_the_import_instruction()
    {
        using var factory = new ServerFactory();
        using var old = factory.WithWebHostBuilder(b => b.UseSetting("Database:Provider", "Sqlite"));
        var error = Assert.ThrowsAny<Exception>(() => old.CreateClient());
        var message = Flatten(error);
        Assert.Contains("not supported", message);
        Assert.Contains("import-sqlite", message); // how to bring the old data over
    }

    [Fact]
    public void A_new_database_is_created_by_the_migrations()
    {
        using var factory = new ServerFactory();
        factory.CreateClient();
        using var scope = factory.Services.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<RestaurantServer.Data.ServerDbContext>();
        Assert.Empty(db.Database.GetPendingMigrations());
        Assert.Contains(db.Database.GetAppliedMigrations(), m => m.EndsWith("_InitialSqlServer", StringComparison.Ordinal));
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
