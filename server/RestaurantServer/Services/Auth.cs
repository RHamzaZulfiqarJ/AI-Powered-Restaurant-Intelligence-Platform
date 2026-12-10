// Logins and users (Module 3.12): ASP.NET Core Identity with a secure cookie, for the
// dashboard served by this server. Three roles: admin, manager, viewer.

using System.Security.Claims;
using Microsoft.AspNetCore.Identity;
using Microsoft.Extensions.Options;
using RestaurantServer.Contract;
using RestaurantServer.Data;

namespace RestaurantServer.Services;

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
            // pages send you to the sign-in page and back; the API (and the pipeline, hub and
            // video routes) answer 401/403 in the error format instead
            o.LoginPath = "/account/login";
            o.ReturnUrlParameter = "returnUrl";
            o.Events.OnRedirectToLogin = c => IsApi(c.Request)
                ? WriteError(c.Response, 401, "unauthorized", "Sign in first")
                : Redirect(c);
            o.Events.OnRedirectToAccessDenied = c => WriteError(c.Response, 403, "forbidden", "Not allowed for your role");
        });
        services.AddAuthorizationBuilder()
            .AddPolicy(SignedIn, p => p.RequireAuthenticatedUser())
            .AddPolicy(Operators, p => p.RequireRole(Roles.Admin, Roles.Manager))
            .AddPolicy(Admins, p => p.RequireRole(Roles.Admin));
    }

    /// <summary>Requests answered with JSON (not pages).</summary>
    public static bool IsApi(HttpRequest request) =>
        request.Path.StartsWithSegments("/api") || request.Path.StartsWithSegments("/pipeline")
        || request.Path.StartsWithSegments("/hubs") || request.Path.StartsWithSegments("/video")
        || request.Path.StartsWithSegments("/openapi");

    private static Task Redirect(Microsoft.AspNetCore.Authentication.RedirectContext<Microsoft.AspNetCore.Authentication.Cookies.CookieAuthenticationOptions> context)
    {
        context.Response.Redirect(context.RedirectUri);
        return Task.CompletedTask;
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

    public static async Task<object> DescribeUserAsync(AppUser user, UserManager<AppUser> users) => new
    {
        user_name = user.UserName,
        roles = await users.GetRolesAsync(user),
        branches = user.BranchList,
    };
}
