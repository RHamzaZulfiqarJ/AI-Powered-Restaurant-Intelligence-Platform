// Who may see what (Module 3.12): cameras belong to branches (from the pipeline's camera
// messages); users see the branches they are assigned ("*": all); admins see everything.

using System.Collections.Concurrent;
using System.Security.Claims;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Data;

namespace RestaurantServer.Services;

public sealed record CameraEntry(string PipelineId, string CameraId, string BranchId, string Name);

/// <summary>Every known camera and its branch, kept in memory (read on first use, then
/// updated as camera messages are stored).</summary>
public sealed class CameraDirectory(IServiceScopeFactory scopes)
{
    private readonly ConcurrentDictionary<(string Pipeline, string Camera), CameraEntry> _cameras = new();
    private readonly SemaphoreSlim _loading = new(1, 1);
    private volatile bool _loaded;

    public void Set(CameraEntry entry) => _cameras[(entry.PipelineId, entry.CameraId)] = entry;

    public async Task<IReadOnlyList<CameraEntry>> AllAsync(CancellationToken ct = default)
    {
        await EnsureLoadedAsync(ct);
        return _cameras.Values.OrderBy(c => c.PipelineId).ThenBy(c => c.CameraId).ToList();
    }

    public async Task<CameraEntry?> GetAsync(string pipeline, string camera, CancellationToken ct = default)
    {
        await EnsureLoadedAsync(ct);
        return _cameras.GetValueOrDefault((pipeline, camera));
    }

    private async Task EnsureLoadedAsync(CancellationToken ct)
    {
        if (_loaded)
        {
            return;
        }
        await _loading.WaitAsync(ct);
        try
        {
            if (_loaded)
            {
                return;
            }
            using var scope = scopes.CreateScope();
            var db = scope.ServiceProvider.GetRequiredService<ServerDbContext>();
            foreach (var c in await db.Cameras.AsNoTracking().ToListAsync(ct))
            {
                _cameras.TryAdd((c.PipelineId, c.CameraId), new CameraEntry(c.PipelineId, c.CameraId, c.BranchId, c.Name));
            }
            _loaded = true;
        }
        finally
        {
            _loading.Release();
        }
    }
}

public static class Access
{
    public const string BranchClaim = "branch";
    public const string AllBranches = "*";

    public static bool IsAdmin(ClaimsPrincipal user) => user.IsInRole(Roles.Admin);

    public static bool SeesAll(ClaimsPrincipal user) => IsAdmin(user) || user.HasClaim(BranchClaim, AllBranches);

    public static bool CanSee(ClaimsPrincipal user, string branch) =>
        SeesAll(user) || user.HasClaim(BranchClaim, branch);

    /// <summary>Commands change what a camera does: admins and managers of its branch.</summary>
    public static bool CanCommand(ClaimsPrincipal user, string branch) =>
        (IsAdmin(user) || user.IsInRole(Roles.Manager)) && CanSee(user, branch);

    /// <summary>A camera's live state may arrive before its camera message: then only
    /// those who see every branch see it.</summary>
    public static bool CanSee(ClaimsPrincipal user, CameraEntry? camera) =>
        camera is null ? SeesAll(user) : CanSee(user, camera.BranchId);
}
