// Sign-in for scripts and clients, and user management (Module 3.12).
//
//   POST   /api/v1/auth/login     { user_name, password } → the user
//   POST   /api/v1/auth/logout
//   GET    /api/v1/auth/me
//   GET    /api/v1/users          (admin)
//   POST   /api/v1/users          (admin) { user_name, password, role, branches }
//   DELETE /api/v1/users/{name}   (admin)

using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Models;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1/auth")]
public sealed class AuthController(SignInManager<AppUser> signIn, UserManager<AppUser> users) : ControllerBase
{
    [HttpPost("login")]
    [AllowAnonymous]
    public async Task<IResult> Login([FromBody] LoginRequest? request)
    {
        if (request is null)
        {
            return ApiResults.Error(400, "invalid_request", "Send { user_name, password }");
        }
        var result = await signIn.PasswordSignInAsync(request.UserName, request.Password,
            isPersistent: false, lockoutOnFailure: true);
        if (result.IsLockedOut)
        {
            return ApiResults.Error(401, "locked_out", "Too many failed sign-ins: try again in 5 minutes");
        }
        if (!result.Succeeded)
        {
            return ApiResults.Error(401, "invalid_login", "Wrong user name or password");
        }
        var user = await users.FindByNameAsync(request.UserName);
        return ApiResults.Json(await Auth.DescribeUserAsync(user!, users));
    }

    [HttpPost("logout")]
    [AllowAnonymous]
    public async Task<IResult> Logout()
    {
        await signIn.SignOutAsync();
        return Results.NoContent();
    }

    [HttpGet("me")]
    [Authorize(Policy = Auth.SignedIn)]
    public async Task<IResult> Me()
    {
        var user = await users.GetUserAsync(User);
        return user is null
            ? ApiResults.Error(401, "unauthorized", "Sign in first")
            : ApiResults.Json(await Auth.DescribeUserAsync(user, users));
    }
}

[Route("api/v1/users")]
[Authorize(Policy = Auth.Admins)]
public sealed class UsersController(UserManager<AppUser> users) : ControllerBase
{
    [HttpGet]
    public async Task<IResult> List()
    {
        var list = new List<object>();
        foreach (var u in users.Users.OrderBy(u => u.UserName).ToList())
        {
            list.Add(await Auth.DescribeUserAsync(u, users));
        }
        return ApiResults.Json(list);
    }

    [HttpPost]
    public async Task<IResult> Create([FromBody] CreateUserRequest? request)
    {
        if (request is null)
        {
            return ApiResults.Error(400, "invalid_request", "Send { user_name, password, role, branches }");
        }
        if (!Roles.All.Contains(request.Role))
        {
            return ApiResults.Error(422, "invalid_request", $"role must be one of {string.Join(", ", Roles.All)}");
        }
        var user = new AppUser { UserName = request.UserName, Branches = string.Join(',', request.Branches ?? []) };
        var created = await users.CreateAsync(user, request.Password);
        if (!created.Succeeded)
        {
            return ApiResults.Error(422, "invalid_request", string.Join("; ", created.Errors.Select(e => e.Description)));
        }
        await users.AddToRoleAsync(user, request.Role);
        return Results.Json(await Auth.DescribeUserAsync(user, users), ContractJson.Options, statusCode: 201);
    }

    [HttpDelete("{userName}")]
    public async Task<IResult> Delete(string userName)
    {
        var user = await users.FindByNameAsync(userName);
        if (user is null)
        {
            return ApiResults.Error(404, "user_not_found", $"No user '{userName}'");
        }
        if (user.Id == users.GetUserId(User))
        {
            return ApiResults.Error(409, "cannot_delete_self", "An admin cannot delete their own account");
        }
        await users.DeleteAsync(user);
        return Results.NoContent();
    }
}
