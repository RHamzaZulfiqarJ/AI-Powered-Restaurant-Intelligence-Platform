// Restaurant server: receives and stores what the Python pipeline sends (Module 3.11,
// docs/pipeline_contract.md) and serves the restaurant's pages and API (3.12–3.15).
//
// MVC structure (3.15b):
//   Controllers/            pages (Home, Analytics, Layout, Settings, Account) and video
//   Controllers/Api/        the JSON API, /api/v1 (signed-in users, filtered to their branches)
//   Controllers/Pipeline/   the contract: /pipeline/v1/events and the /pipeline/v1/link WebSocket
//   Views/                  Razor pages in one shared layout; wwwroot holds css, js and lib only
//   Models/                 request bodies and view models
//   Services/               the logic: ingest, links, alerts, analytics, settings, access
//   Hubs/                   SignalR /hubs/live
//   Data/                   SQL Server (EF Core migrations), the one-time SQLite import

using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Hubs;
using RestaurantServer.Services;

var builder = WebApplication.CreateBuilder(args);

if (!builder.Environment.IsEnvironment("Testing"))
{
    // an installed server's secrets (keys, connection string), written by
    // scripts/service/install_autostart.ps1 next to the program; git-ignored. Placed after
    // appsettings.json, before environment variables and the command line (which still win).
    var sources = builder.Configuration.Sources;
    var after = sources.ToList().FindLastIndex(s => s is Microsoft.Extensions.Configuration.Json.JsonConfigurationSource);
    sources.Insert(after + 1, new Microsoft.Extensions.Configuration.Json.JsonConfigurationSource
    {
        FileProvider = builder.Environment.ContentRootFileProvider,
        Path = "appsettings.Local.json",
        Optional = true,
        ReloadOnChange = false,
    });
}

builder.Services.AddControllersWithViews()
    .AddJsonOptions(o =>
    {
        // the same snake_case JSON as the contract for request bodies (responses are written
        // with ContractJson.Options by every API action)
        o.JsonSerializerOptions.PropertyNamingPolicy = ContractJson.Options.PropertyNamingPolicy;
        o.JsonSerializerOptions.UnmappedMemberHandling = ContractJson.Options.UnmappedMemberHandling;
    });
builder.Services.AddSingleton(TimeProvider.System);
builder.Services.AddSingleton<PipelineKeys>();
builder.Services.AddSingleton<LinkRegistry>();
builder.Services.AddScoped<EventIngestor>();
builder.Services.AddSingleton<CameraDirectory>();
builder.Services.AddSingleton<LiveBroadcaster>();
builder.Services.AddServerAuth();
builder.Services.AddSignalR().AddJsonProtocol(o =>
    o.PayloadSerializerOptions.PropertyNamingPolicy = ContractJson.Options.PropertyNamingPolicy);
builder.Services.AddHttpForwarder();
builder.Services.AddOpenApi();
builder.Services.Configure<AlertOptions>(builder.Configuration.GetSection("Alerts"));
builder.Services.AddSingleton<AlertSettings>(); // Module 3.15: changed on the Settings page
builder.Services.AddSingleton<AlertMonitor>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<AlertMonitor>());
builder.Services.AddDbContext<ServerDbContext>(options =>
    Database.Configure(options, builder.Configuration));

var app = builder.Build();

if (args is ["import-sqlite", var sqliteFile, ..])
{
    // one-time copy of an older SQLite database (3.15b); the server does not start
    Environment.ExitCode = await SqliteImport.MainAsync(app.Services, sqliteFile);
    return;
}

using (var scope = app.Services.CreateScope())
{
    // SQL Server: created or upgraded by the EF Core migrations (Data/Migrations)
    var database = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
    foreach (var migration in Database.Migrate(database))
    {
        app.Logger.LogInformation("Database migration applied: {Migration}", migration);
    }
    app.Services.GetRequiredService<AlertSettings>().Load(database);
    await Auth.BootstrapAsync(scope.ServiceProvider, app.Configuration, app.Logger);
}

app.Use(async (context, next) =>
{
    // the pages load nothing from elsewhere: scripts, styles, pictures and connections
    // from this server only; never shown inside another site's frame
    var headers = context.Response.Headers;
    headers.ContentSecurityPolicy = "default-src 'self'; img-src 'self' data:; connect-src 'self'; "
        + "style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'";
    headers.XContentTypeOptions = "nosniff";
    headers["Referrer-Policy"] = "no-referrer";
    await next();
});
app.UseStaticFiles(new StaticFileOptions
{
    OnPrepareResponse = c => c.Context.Response.Headers.CacheControl = "no-cache",
});
app.UseWebSockets(new WebSocketOptions { KeepAliveInterval = TimeSpan.FromSeconds(15) });
app.UseRouting();
app.UseAuthentication();
app.UseAuthorization();
app.MapControllers();
app.MapHub<LiveHub>(LiveHub.Path);
if (app.Configuration.GetValue("Server:EnableDevApi", false))
{
    app.MapOpenApi(); // /openapi/v1.json
}
await app.RunAsync();

/// <summary>Visible to the integration tests (WebApplicationFactory).</summary>
public partial class Program;
