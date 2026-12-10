// Sign-in and sign-out pages (3.15b): plain form posts with an anti-forgery token. The JSON
// sign-in (POST /api/v1/auth/login) stays for scripts and other clients.

using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Data;
using RestaurantServer.Models;

namespace RestaurantServer.Controllers;

[Route("account")]
public sealed class AccountController(SignInManager<AppUser> signIn) : Controller
{
    public const string WrongPassword = "Wrong user name or password.";
    public const string LockedOut = "Too many failed sign-ins: try again in 5 minutes.";

    [HttpGet("login")]
    [AllowAnonymous]
    public IActionResult Login([FromQuery] string? returnUrl) =>
        View(new LoginViewModel { ReturnUrl = Local(returnUrl) });

    [HttpPost("login")]
    [AllowAnonymous]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> Login([FromForm] LoginViewModel form)
    {
        form.ReturnUrl = Local(form.ReturnUrl);
        if (string.IsNullOrWhiteSpace(form.UserName) || string.IsNullOrEmpty(form.Password))
        {
            return Failed(form, "Enter your user name and password.");
        }
        var result = await signIn.PasswordSignInAsync(form.UserName.Trim(), form.Password, isPersistent: false, lockoutOnFailure: true);
        if (result.IsLockedOut)
        {
            return Failed(form, LockedOut);
        }
        if (!result.Succeeded)
        {
            return Failed(form, WrongPassword);
        }
        return LocalRedirect(form.ReturnUrl ?? "/");
    }

    [HttpPost("logout")]
    [ValidateAntiForgeryToken]
    public async Task<IActionResult> Logout()
    {
        await signIn.SignOutAsync();
        return LocalRedirect("/account/login");
    }

    private ViewResult Failed(LoginViewModel form, string message)
    {
        form.Password = null; // never sent back
        form.Error = message;
        Response.StatusCode = StatusCodes.Status401Unauthorized;
        return View("Login", form);
    }

    /// <summary>Only addresses on this server (no redirect to another site after sign-in).</summary>
    private string? Local(string? url) => url is { Length: > 0 } && Url.IsLocalUrl(url) ? url : null;
}
