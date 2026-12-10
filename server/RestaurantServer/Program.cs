// Restaurant server (Module 3.11): receives and stores what the Python pipeline sends
// (docs/pipeline_contract.md). Modules 3.12–3.15 add the public API, login, live
// updates to browsers, the dashboard, analytics and the editor.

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
builder.Services.AddDbContext<ServerDbContext>(options =>
    Database.Configure(options, builder.Configuration, builder.Environment.ContentRootPath));

var app = builder.Build();

using (var scope = app.Services.CreateScope())
{
    // Starter: the schema is created on first start. Switch to EF Core migrations
    // (dotnet ef migrations add ...) before the schema changes in production.
    scope.ServiceProvider.GetRequiredService<ServerDbContext>().Database.EnsureCreated();
}

app.UseWebSockets(new WebSocketOptions { KeepAliveInterval = TimeSpan.FromSeconds(15) });
app.MapEvents();
app.MapLink();
if (app.Configuration.GetValue("Server:EnableDevApi", false))
{
    app.MapDevApi();
}
app.MapGet("/", () => Results.Text(
    "Restaurant server: pipeline contract v1 at /pipeline/v1/events and /pipeline/v1/link"));

app.Run();

/// <summary>Visible to the integration tests (WebApplicationFactory).</summary>
public partial class Program;
