// Request bodies of the JSON API (snake_case on the wire: user_name, …).

using System.Text.Json;

namespace RestaurantServer.Models;

/// <summary>POST /api/v1/auth/login</summary>
public sealed record LoginRequest(string UserName, string Password);

/// <summary>POST /api/v1/users (admin)</summary>
public sealed record CreateUserRequest(string UserName, string Password, string Role, List<string>? Branches);

/// <summary>POST /api/v1/cameras/{id}/commands (admin or manager of the branch)</summary>
public sealed record CameraCommandRequest(string Name, Dictionary<string, JsonElement>? Args);

/// <summary>POST /api/dev/pipelines/{id}/commands (development only)</summary>
public sealed record DevCommandRequest(string Name, string? CameraId, Dictionary<string, JsonElement>? Args);

/// <summary>PUT /api/v1/network-cameras/{pipeline}/{camera} (admin or manager of the branch). The address
/// is passed to the pipeline only: never stored, logged or sent back (Module 3.17).</summary>
public sealed record CameraAddressRequest(string? Address, bool? Test, bool? Start);
