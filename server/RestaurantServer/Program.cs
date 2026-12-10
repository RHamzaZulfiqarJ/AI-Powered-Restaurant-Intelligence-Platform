// Restaurant server (Module 3.11): receives and stores what the Python pipeline sends
// (docs/pipeline_contract.md). Modules 3.12–3.15 add the public API, login, live
// updates to browsers, the dashboard, analytics and the editor.

using RestaurantServer.Api;
using RestaurantServer.Data;
using RestaurantServer.Dev;
using RestaurantServer.Ingest;
using RestaurantServer.Link;

var builder = WebApplication.CreateBuilder(args);

builder.Services.ConfigureHttpJsonOptions(o =>
{
    // the same snake_case JSON as the contract, also for requests to the API routes
    o.SerializerOptions.PropertyNamingPolicy = RestaurantServer.Contract.ContractJson.Options.PropertyNamingPolicy;
    o.SerializerOptions.UnmappedMemberHandling = RestaurantServer.Contract.ContractJson.Options.UnmappedMemberHandling;
});
builder.Services.AddSingleton(TimeProvider.System);
builder.Services.AddSingleton<PipelineKeys>();
builder.Services.AddSingleton<LinkRegistry>();
builder.Services.AddScoped<EventIngestor>();
builder.Services.AddSingleton<CameraDirectory>();
builder.Services.AddSingleton<LiveBroadcaster>();
builder.Services.AddServerAuth();
builder.Services.AddSignalR().AddJsonProtocol(o =>
    o.PayloadSerializerOptions.PropertyNamingPolicy = RestaurantServer.Contract.ContractJson.Options.PropertyNamingPolicy);
builder.Services.AddHttpForwarder();
builder.Services.AddOpenApi();
builder.Services.Configure<AlertOptions>(builder.Configuration.GetSection("Alerts"));
builder.Services.AddSingleton<AlertSettings>(); // Module 3.15: changed on the Settings page
builder.Services.AddSingleton<AlertMonitor>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<AlertMonitor>());
builder.Services.AddDbContext<ServerDbContext>(options =>
    Database.Configure(options, builder.Configuration, builder.Environment.ContentRootPath));

var app = builder.Build();

using (var scope = app.Services.CreateScope())
{
    // Starter: the schema is created on first start. Switch to EF Core migrations
    // (dotnet ef migrations add ...) before the schema changes in production.
    var database = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
    database.Database.EnsureCreated();
    foreach (var table in Database.AddMissingTables(database))
    {
        app.Logger.LogInformation("Added table {Table} to the existing database", table);
    }
    Database.CheckSchema(database);
    app.Services.GetRequiredService<AlertSettings>().Load(database);
    await Auth.BootstrapAsync(scope.ServiceProvider, app.Configuration, app.Logger);
}

app.Use(async (context, next) =>
{
    // the dashboard loads nothing from elsewhere: scripts, styles, pictures and
    // connections from this server only; never shown inside another site's frame
    var headers = context.Response.Headers;
    headers.ContentSecurityPolicy = "default-src 'self'; img-src 'self' data:; connect-src 'self'; "
        + "style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'";
    headers.XContentTypeOptions = "nosniff";
    headers["Referrer-Policy"] = "no-referrer";
    await next();
});
app.UseDefaultFiles(); // "/" serves the dashboard (Module 3.13)
app.UseStaticFiles(new StaticFileOptions
{
    OnPrepareResponse = c => c.Context.Response.Headers.CacheControl = "no-cache",
});
app.UseWebSockets(new WebSocketOptions { KeepAliveInterval = TimeSpan.FromSeconds(15) });
app.UseAuthentication();
app.UseAuthorization();
app.MapEvents();   // pipeline routes: the pipeline key, not a user login
app.MapLink();
app.MapAuth();     // Module 3.12: users, the public API, live updates, video
app.MapPublicApi();
app.MapAlerts();      // Module 3.14
app.MapAnalytics();
app.MapLayouts();     // Module 3.15
app.MapSettings();
app.MapHub<LiveHub>(LiveHub.Path);
app.MapVideo();
if (app.Configuration.GetValue("Server:EnableDevApi", false))
{
    app.MapDevApi();
    app.MapOpenApi(); // /openapi/v1.json
}
await app.RunAsync();

/// <summary>Visible to the integration tests (WebApplicationFactory).</summary>
public partial class Program;
