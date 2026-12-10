namespace RestaurantServer.Models;

/// <summary>The sign-in form (Views/Account/Login): what was typed, where to go after, and why it failed.</summary>
public sealed class LoginViewModel
{
    public string? UserName { get; set; }
    public string? Password { get; set; }
    public string? ReturnUrl { get; set; }
    public string? Error { get; set; }
}
