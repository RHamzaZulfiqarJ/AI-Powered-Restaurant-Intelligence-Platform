// Logins and users (Module 3.12): ASP.NET Core Identity with a secure cookie, for the
// dashboard served by this server. Three roles: admin, manager, viewer.

using System.Security.Claims;
using Microsoft.AspNetCore.Identity;
using Microsoft.Extensions.Options;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Ingest;

namespace RestaurantServer.Api;

/// <summary>Adds the user's branches as claims at sign-in.</summary>
public sealed class AppClaimsFactory(
    UserManager<AppUser> users, RoleManager<IdentityRole> roles, IOptions<IdentityOptions> options)
    : UserClaimsPrincipalFactory<AppUser, IdentityRole>(users, roles, options)
{
    protected override async Task<ClaimsIdentity> GenerateClaimsAsync(AppUser user)
    {
        var identity = await base.GenerateClaimsAsync(user);
        foreach (var branch in user.BranchList)
        {
            identity.AddClaim(new Claim(Access.BranchClaim, branch));
        }
        return identity;
    }
}

public sealed record LoginRequest(string UserName, string Password);

public sealed record CreateUserRequest(string UserName, string Password, string Role, List<string>? Branches);

public static class Auth
{
    public const string SignedIn = "signed-in";
    public const string Operators = "operators"; // admin or manager
    public const string Admins = "admins";

    public static void AddServerAuth(this IServiceCollection services)
    {
        services.AddIdentityCore<AppUser>(o =>
            {
                o.Password.RequiredLength = 10;
                o.Lockout.MaxFailedAccessAttempts = 5;
                o.Lockout.DefaultLockoutTimeSpan = TimeSpan.FromMinutes(5);
            })
            .AddRoles<IdentityRole>()
            .AddEntityFrameworkStores<ServerDbContext>()
            .AddSignInManager()
            .AddClaimsPrincipalFactory<AppClaimsFactory>();
        services.AddAuthentication(IdentityConstants.ApplicationScheme).AddIdentityCookies();
        services.ConfigureApplicationCookie(o =>
        {
            o.Cookie.Name = "restaurant_auth";
            o.Cookie.HttpOnly = true;
            o.Cookie.SameSite = SameSiteMode.Strict; // with JSON-only bodies: no cross-site requests
            o.Cookie.SecurePolicy = CookieSecurePolicy.SameAsRequest; // HTTPS in production
            o.ExpireTimeSpan = TimeSpan.FromHours(12);
            o.SlidingExpiration = true;
            // an API answers 401/403 in the error format instead of redirecting to a page
            o.Events.OnRedirectToLogin = c => WriteError(c.Response, 401, "unauthorized", "Sign in first");
            o.Events.OnRedirectToAccessDenied = c => WriteError(c.Response, 403, "forbidden", "Not allowed for your role");
        });
        services.AddAuthorizationBuilder()
            .AddPolicy(SignedIn, p => p.RequireAuthenticatedUser())
            .AddPolicy(Operators, p => p.RequireRole(Roles.Admin, Roles.Manager))
            .AddPolicy(Admins, p => p.RequireRole(Roles.Admin));
    }

    private static Task WriteError(HttpResponse response, int status, string code, string message)
    {
        response.StatusCode = status;
        return response.WriteAsJsonAsync(ErrorBody.Of(code, message), ContractJson.Options);
    }

    /// <summary>Roles, and the first admin from Bootstrap:AdminUser / Bootstrap:AdminPassword
    /// (user secrets or environment) when there is no user yet.</summary>
    public static async Task BootstrapAsync(IServiceProvider services, IConfiguration config, ILogger log)
    {
        var roleManager = services.GetRequiredService<RoleManager<IdentityRole>>();
        foreach (var role in Roles.All)
        {
            if (!await roleManager.RoleExistsAsync(role))
            {
                await roleManager.CreateAsync(new IdentityRole(role));
            }
        }
        var users = services.GetRequiredService<UserManager<AppUser>>();
        if (users.Users.Any())
        {
            return;
        }
        var name = config["Bootstrap:AdminUser"];
        var password = config["Bootstrap:AdminPassword"];
        if (string.IsNullOrWhiteSpace(name) || string.IsNullOrWhiteSpace(password))
        {
            log.LogWarning("No users yet: set Bootstrap:AdminUser and Bootstrap:AdminPassword (user secrets) to create the first admin");
            return;
        }
        var admin = new AppUser { UserName = name, Branches = Access.AllBranches };
        var created = await users.CreateAsync(admin, password);
        if (!created.Succeeded)
        {
            throw new InvalidOperationException(
                "Cannot create the first admin from Bootstrap:AdminUser / Bootstrap:AdminPassword. "
                + "The password needs at least 10 characters with upper and lower case letters, a digit "
                + "and a symbol. Details: " + string.Join(" ", created.Errors.Select(e => e.Description)));
        }
        await users.AddToRoleAsync(admin, Roles.Admin);
        log.LogInformation("Created the first admin {User}", name);
    }

    public static void MapAuth(this IEndpointRouteBuilder app)
    {
        var auth = app.MapGroup("/api/v1/auth");
        auth.MapPost("/login", async (LoginRequest request, SignInManager<AppUser> signIn, UserManager<AppUser> users) =>
        {
            var result = await signIn.PasswordSignInAsync(request.UserName, request.Password,
                isPersistent: false, lockoutOnFailure: true);
            if (result.IsLockedOut)
            {
                return EventsEndpoint.Error(401, "locked_out", "Too many failed sign-ins: try again in 5 minutes");
            }
            if (!result.Succeeded)
            {
                return EventsEndpoint.Error(401, "invalid_login", "Wrong user name or password");
            }
            var user = await users.FindByNameAsync(request.UserName);
            return Results.Json(await DescribeAsync(user!, users), ContractJson.Options);
        });
        auth.MapPost("/logout", async (SignInManager<AppUser> signIn) =>
        {
            await signIn.SignOutAsync();
            return Results.NoContent();
        });
        auth.MapGet("/me", async (ClaimsPrincipal principal, UserManager<AppUser> users) =>
        {
            var user = await users.GetUserAsync(principal);
            return user is null
                ? EventsEndpoint.Error(401, "unauthorized", "Sign in first")
                : Results.Json(await DescribeAsync(user, users), ContractJson.Options);
        }).RequireAuthorization(SignedIn);

        var admin = app.MapGroup("/api/v1/users").RequireAuthorization(Admins);
        admin.MapGet("/", async (UserManager<AppUser> users) =>
        {
            var list = new List<object>();
            foreach (var u in users.Users.OrderBy(u => u.UserName).ToList())
            {
                list.Add(await DescribeAsync(u, users));
            }
            return Results.Json(list, ContractJson.Options);
        });
        admin.MapPost("/", async (CreateUserRequest request, UserManager<AppUser> users) =>
        {
            if (!Roles.All.Contains(request.Role))
            {
                return EventsEndpoint.Error(422, "invalid_request", $"role must be one of {string.Join(", ", Roles.All)}");
            }
            var user = new AppUser { UserName = request.UserName, Branches = string.Join(',', request.Branches ?? []) };
            var created = await users.CreateAsync(user, request.Password);
            if (!created.Succeeded)
            {
                return EventsEndpoint.Error(422, "invalid_request", string.Join("; ", created.Errors.Select(e => e.Description)));
            }
            await users.AddToRoleAsync(user, request.Role);
            return Results.Json(await DescribeAsync(user, users), ContractJson.Options, statusCode: 201);
        });
        admin.MapDelete("/{userName}", async (string userName, ClaimsPrincipal principal, UserManager<AppUser> users) =>
        {
            var user = await users.FindByNameAsync(userName);
            if (user is null)
            {
                return EventsEndpoint.Error(404, "user_not_found", $"No user '{userName}'");
            }
            if (user.Id == users.GetUserId(principal))
            {
                return EventsEndpoint.Error(409, "cannot_delete_self", "An admin cannot delete their own account");
            }
            await users.DeleteAsync(user);
            return Results.NoContent();
        });
    }

    private static async Task<object> DescribeAsync(AppUser user, UserManager<AppUser> users) => new
    {
        user_name = user.UserName,
        roles = await users.GetRolesAsync(user),
        branches = user.BranchList,
    };
}
