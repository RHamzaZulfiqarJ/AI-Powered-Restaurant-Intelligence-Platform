// The layout editor's data (Module 3.15):
//
//   GET /api/v1/cameras/{cameraId}/layout?pipeline_id=
//
// The full layout in use (tables, seats, zones), the newest automatic layout (to compare
// with), whether this user may change it, and the latest layout changes made from the
// server (who, when, result). Changes themselves are pipeline commands
// (POST /api/v1/cameras/{id}/commands): set_layout_override, clear_layout_override,
// reset_auto_layout; the pipeline checks a layout before it uses it.

using System.Security.Claims;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Link;

namespace RestaurantServer.Api;

public static class Layouts
{
    // an array: EF Core turns Contains on it into SQL IN (not on a set)
    public static readonly string[] LayoutCommands = ["set_layout_override", "clear_layout_override", "reset_auto_layout"];

    public static void MapLayouts(this IEndpointRouteBuilder app) =>
        app.MapGet("/api/v1/cameras/{cameraId}/layout", async (string cameraId, string? pipeline_id, ClaimsPrincipal user,
            CameraDirectory cameras, LinkRegistry links, ServerDbContext db, CancellationToken ct) =>
        {
            var (camera, problem) = await PublicApi.ResolveCameraAsync(cameras, user, cameraId, pipeline_id);
            if (camera is null)
            {
                return problem!;
            }
            var current = await CurrentAsync(db, links, camera, ct);
            var automatic = await Versions(db, camera).Where(x => x.Source == "automatic").FirstOrDefaultAsync(ct);
            var changes = await db.CommandLog.AsNoTracking()
                .Where(x => x.PipelineId == camera.PipelineId && x.CameraId == camera.CameraId
                            && LayoutCommands.Contains(x.Name))
                .OrderByDescending(x => x.At).ThenByDescending(x => x.Id).Take(20)
                .ToListAsync(ct);
            return Results.Json(new
            {
                pipeline_id = camera.PipelineId,
                camera_id = camera.CameraId,
                name = camera.Name,
                can_edit = Access.CanCommand(user, camera.BranchId),
                current = Describe(current),
                automatic = Describe(automatic),
                changes = changes.Select(c => new
                {
                    at = c.At, user = c.UserName, command = c.Name, status = c.Status, code = c.Code,
                    message = c.Message, layout_hash = c.LayoutHash,
                }),
            }, ContractJson.Options);
        }).RequireAuthorization(Auth.SignedIn);

    private static IQueryable<LayoutVersionRecord> Versions(ServerDbContext db, CameraEntry camera) =>
        db.LayoutVersions.AsNoTracking()
            .Where(x => x.PipelineId == camera.PipelineId && x.CameraId == camera.CameraId)
            .OrderByDescending(x => x.CreatedAt).ThenByDescending(x => x.Id);

    /// <summary>The layout the camera uses now: the version named by its live state, else the
    /// newest. (A layout used again, e.g. back to automatic after an edit, is not sent again:
    /// its message id comes from its hash, so the newest stored version is not always in use.)</summary>
    public static async Task<LayoutVersionRecord?> CurrentAsync(
        ServerDbContext db, LinkRegistry links, CameraEntry camera, CancellationToken ct)
    {
        var versions = Versions(db, camera);
        if (LiveLayoutHash(links, camera) is { } hash
            && await versions.FirstOrDefaultAsync(x => x.LayoutHash == hash, ct) is { } inUse)
        {
            return inUse;
        }
        return await versions.FirstOrDefaultAsync(ct);
    }

    public static string? LiveLayoutHash(LinkRegistry links, CameraEntry camera)
    {
        var live = links.GetLive(camera.PipelineId);
        if (live is null || !live.State.TryGetProperty("cameras", out var list) || list.ValueKind != JsonValueKind.Array)
        {
            return null;
        }
        foreach (var cam in list.EnumerateArray())
        {
            if (cam.TryGetProperty("camera_id", out var id) && id.GetString() == camera.CameraId
                && cam.TryGetProperty("layout_hash", out var h) && h.ValueKind == JsonValueKind.String)
            {
                return h.GetString();
            }
        }
        return null;
    }

    private static JsonObject? Describe(LayoutVersionRecord? v) => v is null ? null : new JsonObject
    {
        ["layout_hash"] = v.LayoutHash,
        ["source"] = v.Source,
        ["created_at"] = v.CreatedAt,
        ["layout"] = JsonNode.Parse(v.LayoutJson),
    };
}
