using System.Net;
using System.Net.Http.Json;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.AspNetCore.Mvc.Testing;

namespace RestaurantServer.Tests;

/// <summary>3.15b: the MVC pages — sign-in first, the shared layout, form sign-in with an
/// anti-forgery token, the old addresses, and an API that still answers in JSON.</summary>
public partial class PagesTests : IClassFixture<ServerFactory>
{
    private readonly ServerFactory _server;

    public PagesTests(ServerFactory server) => _server = server;

    private HttpClient Browser() =>
        _server.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false, HandleCookies = true });

    [GeneratedRegex("name=\"__RequestVerificationToken\" type=\"hidden\" value=\"([^\"]+)\"")]
    private static partial Regex TokenField();

    /// <summary>The sign-in form's anti-forgery token (the page also sets its cookie).</summary>
    private static async Task<string> TokenAsync(HttpClient client, string page = "/account/login")
    {
        var html = await client.GetStringAsync(page);
        return TokenField().Match(html).Groups[1].Value;
    }

    private static FormUrlEncodedContent Form(params (string Key, string Value)[] fields) =>
        new(fields.Select(f => new KeyValuePair<string, string>(f.Key, f.Value)));

    private async Task<HttpClient> SignedInAsync()
    {
        var client = Browser();
        var token = await TokenAsync(client);
        var r = await client.PostAsync("/account/login", Form(("__RequestVerificationToken", token),
            ("UserName", ServerFactory.AdminUser), ("Password", ServerFactory.AdminPassword)));
        Assert.Equal(HttpStatusCode.Redirect, r.StatusCode);
        return client;
    }

    [Theory]
    [InlineData("/", "live")]
    [InlineData("/analytics", "analytics")]
    [InlineData("/layout", "layout")]
    [InlineData("/settings", "settings")]
    public async Task Each_page_needs_a_sign_in_and_marks_itself_in_the_page_links(string path, string _)
    {
        var anonymous = Browser();
        var signedOut = await anonymous.GetAsync(path);
        Assert.Equal(HttpStatusCode.Redirect, signedOut.StatusCode);
        Assert.Equal($"/account/login?returnUrl={Uri.EscapeDataString(path)}", signedOut.Headers.Location!.PathAndQuery);

        var client = await SignedInAsync();
        var html = await client.GetStringAsync(path);
        Assert.Contains($"<a href=\"{path}\" aria-current=\"page\">", html);
        Assert.Equal(1, Regex.Count(html, "aria-current=\"page\""));
        Assert.Contains($"<strong>{ServerFactory.AdminUser}</strong>admin", html); // the account menu shows who is signed in
        Assert.DoesNotMatch("<script>(?!</script>)", html); // no inline script (the security policy)
        Assert.Contains("name=\"__RequestVerificationToken\"", html); // the sign-out form
    }

    [Theory]
    [InlineData("/index.html", "/")]
    [InlineData("/analytics.html", "/analytics")]
    [InlineData("/editor.html", "/layout")]
    [InlineData("/settings.html", "/settings")]
    [InlineData("/login.html", "/account/login")]
    [InlineData("/login.html?next=%2Fanalytics", "/account/login?returnUrl=%2Fanalytics")]
    public async Task The_old_addresses_moved_for_good(string old, string now)
    {
        var r = await Browser().GetAsync(old);
        Assert.Equal(HttpStatusCode.MovedPermanently, r.StatusCode);
        Assert.Equal(now, r.Headers.Location!.OriginalString);
    }

    [Fact]
    public async Task Form_sign_in_explains_mistakes_and_returns_to_the_page()
    {
        var client = Browser();
        var token = await TokenAsync(client, "/account/login?returnUrl=%2Fanalytics");
        var wrong = await client.PostAsync("/account/login", Form(("__RequestVerificationToken", token),
            ("UserName", ServerFactory.AdminUser), ("Password", "nope"), ("ReturnUrl", "/analytics")));
        Assert.Equal(HttpStatusCode.Unauthorized, wrong.StatusCode);
        var page = await wrong.Content.ReadAsStringAsync();
        Assert.Contains("Wrong user name or password.", page);
        Assert.Contains("value=\"/analytics\"", page); // still going there afterwards
        Assert.DoesNotContain("value=\"nope\"", page); // the password is never sent back

        token = TokenField().Match(page).Groups[1].Value;
        var right = await client.PostAsync("/account/login", Form(("__RequestVerificationToken", token),
            ("UserName", ServerFactory.AdminUser), ("Password", ServerFactory.AdminPassword), ("ReturnUrl", "/analytics")));
        Assert.Equal(HttpStatusCode.Redirect, right.StatusCode);
        Assert.Equal("/analytics", right.Headers.Location!.OriginalString);
        Assert.Equal(HttpStatusCode.OK, (await client.GetAsync("/analytics")).StatusCode);
    }

    [Fact]
    public async Task Sign_in_never_sends_you_to_another_site()
    {
        var client = Browser();
        var token = await TokenAsync(client);
        var r = await client.PostAsync("/account/login", Form(("__RequestVerificationToken", token),
            ("UserName", ServerFactory.AdminUser), ("Password", ServerFactory.AdminPassword),
            ("ReturnUrl", "https://example.com/phish")));
        Assert.Equal("/", r.Headers.Location!.OriginalString);
    }

    [Fact]
    public async Task Forms_without_the_anti_forgery_token_are_refused()
    {
        var r = await Browser().PostAsync("/account/login",
            Form(("UserName", ServerFactory.AdminUser), ("Password", ServerFactory.AdminPassword)));
        Assert.Equal(HttpStatusCode.BadRequest, r.StatusCode);
        var signedIn = await SignedInAsync();
        var logout = await signedIn.PostAsync("/account/logout", Form());
        Assert.Equal(HttpStatusCode.BadRequest, logout.StatusCode);
        Assert.Equal(HttpStatusCode.OK, (await signedIn.GetAsync("/")).StatusCode); // still signed in
    }

    [Fact]
    public async Task Sign_out_ends_the_session()
    {
        var client = await SignedInAsync();
        var token = await TokenAsync(client, "/");
        var r = await client.PostAsync("/account/logout", Form(("__RequestVerificationToken", token)));
        Assert.Equal(HttpStatusCode.Redirect, r.StatusCode);
        Assert.Equal("/account/login", r.Headers.Location!.OriginalString);
        Assert.Equal(HttpStatusCode.Redirect, (await client.GetAsync("/")).StatusCode);
    }

    [Fact]
    public async Task The_API_still_answers_in_JSON_not_with_a_page()
    {
        var r = await Browser().GetAsync("/api/v1/cameras");
        Assert.Equal(HttpStatusCode.Unauthorized, r.StatusCode); // not a redirect to the sign-in page
        Assert.Equal("unauthorized", (string)(await Contracts.ReadObject(r))["error"]!["code"]!);

        var client = await SignedInAsync();
        var broken = await client.PostAsync("/api/v1/users", new StringContent("{not json", Encoding.UTF8, "application/json"));
        Assert.Equal(HttpStatusCode.BadRequest, broken.StatusCode);
        Assert.Equal("invalid_request", (string)(await Contracts.ReadObject(broken))["error"]!["code"]!);
        var cameras = await client.GetFromJsonAsync<System.Text.Json.Nodes.JsonArray>("/api/v1/cameras");
        Assert.NotNull(cameras);
    }
}
