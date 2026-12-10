// The pages (3.15b): each renders its view in Views/<Controller>/Index.cshtml inside the
// shared layout. Signed-out visitors are sent to the sign-in page first and come back.
// The pages' data comes from the JSON API (/api/v1) and the live hub, as before.

using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers;

/// <summary>/ — the live dashboard.</summary>
[Authorize(Policy = Auth.SignedIn)]
public sealed class HomeController : Controller
{
    [HttpGet("/")]
    public IActionResult Index() => View();
}

/// <summary>/analytics — figures for a period, the heatmap, the alerts of the period.</summary>
[Authorize(Policy = Auth.SignedIn)]
public sealed class AnalyticsController : Controller
{
    [HttpGet("/analytics")]
    public IActionResult Index() => View();
}

/// <summary>/layout — the layout editor (read-only without the right role).</summary>
[Authorize(Policy = Auth.SignedIn)]
public sealed class LayoutController : Controller
{
    [HttpGet("/layout")]
    public IActionResult Index() => View();
}

/// <summary>/settings — alert settings and users.</summary>
[Authorize(Policy = Auth.SignedIn)]
public sealed class SettingsController : Controller
{
    [HttpGet("/settings")]
    public IActionResult Index() => View();
}

/// <summary>The addresses of the pages before 3.15b: moved for good (bookmarks keep working).</summary>
public sealed class LegacyController : Controller
{
    [HttpGet("/index.html")]
    public IActionResult Dashboard() => RedirectPermanent("/");

    [HttpGet("/analytics.html")]
    public IActionResult Analytics() => RedirectPermanent("/analytics");

    [HttpGet("/editor.html")]
    public IActionResult Editor() => RedirectPermanent("/layout" + Request.QueryString);

    [HttpGet("/settings.html")]
    public IActionResult Settings() => RedirectPermanent("/settings");

    [HttpGet("/login.html")]
    public IActionResult Login([FromQuery] string? next) => RedirectPermanent(
        next is { Length: > 0 } ? $"/account/login?returnUrl={Uri.EscapeDataString(next)}" : "/account/login");
}
