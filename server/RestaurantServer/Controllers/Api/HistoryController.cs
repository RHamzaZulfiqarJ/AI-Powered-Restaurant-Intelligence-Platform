// History (Module 3.12): oldest first, with camera_id, table_id, pipeline_id, from, to, limit
// (ISO 8601 times with a time zone), filtered to the user's branches.
//
//   GET /api/v1/history/sessions?status=
//   GET /api/v1/history/state-changes?shown_only=
//   GET /api/v1/history/party-sizes
//   GET /api/v1/history/hourly

using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Data;
using RestaurantServer.Services;

namespace RestaurantServer.Controllers.Api;

[Route("api/v1/history")]
[Authorize(Policy = Auth.SignedIn)]
public sealed class HistoryController(CameraDirectory cameras, ServerDbContext db) : ControllerBase
{
    [HttpGet("sessions")]
    public async Task<IResult> Sessions([FromQuery] string? status, CancellationToken ct)
    {
        var (filter, problem) = await HistoryFilter.ParseAsync(Request, User, cameras, ct);
        if (filter is null)
        {
            return problem!;
        }
        var query = filter.Apply(db.Sessions.AsNoTracking());
        if (status is not null)
        {
            query = query.Where(x => x.Status == status);
        }
        if (filter.From is { } from)
        {
            query = query.Where(x => x.StartedAt >= from);
        }
        if (filter.To is { } to)
        {
            query = query.Where(x => x.StartedAt < to);
        }
        return await ApiResults.PageAsync(query.OrderBy(x => x.StartedAt).ThenBy(x => x.Id), filter.Limit, ct);
    }

    [HttpGet("state-changes")]
    public async Task<IResult> StateChanges([FromQuery(Name = "shown_only")] bool? shownOnly, CancellationToken ct)
    {
        var (filter, problem) = await HistoryFilter.ParseAsync(Request, User, cameras, ct);
        if (filter is null)
        {
            return problem!;
        }
        var query = filter.Apply(db.StateChanges.AsNoTracking());
        if (shownOnly ?? true)
        {
            query = query.Where(x => x.Shown);
        }
        if (filter.From is { } from)
        {
            query = query.Where(x => x.At >= from);
        }
        if (filter.To is { } to)
        {
            query = query.Where(x => x.At < to);
        }
        return await ApiResults.PageAsync(query.OrderBy(x => x.At).ThenBy(x => x.Id), filter.Limit, ct);
    }

    [HttpGet("party-sizes")]
    public async Task<IResult> PartySizes(CancellationToken ct)
    {
        var (filter, problem) = await HistoryFilter.ParseAsync(Request, User, cameras, ct);
        if (filter is null)
        {
            return problem!;
        }
        var query = filter.Apply(db.PartySizeChanges.AsNoTracking());
        if (filter.From is { } from)
        {
            query = query.Where(x => x.At >= from);
        }
        if (filter.To is { } to)
        {
            query = query.Where(x => x.At < to);
        }
        return await ApiResults.PageAsync(query.OrderBy(x => x.At).ThenBy(x => x.Id), filter.Limit, ct);
    }

    [HttpGet("hourly")]
    public async Task<IResult> Hourly(CancellationToken ct)
    {
        var (filter, problem) = await HistoryFilter.ParseAsync(Request, User, cameras, ct);
        if (filter is null)
        {
            return problem!;
        }
        var query = filter.Apply(db.HourlyMetrics.AsNoTracking());
        if (filter.From is { } from)
        {
            query = query.Where(x => x.Hour >= from);
        }
        if (filter.To is { } to)
        {
            query = query.Where(x => x.Hour < to);
        }
        return await ApiResults.PageAsync(query.OrderBy(x => x.Hour).ThenBy(x => x.TableId), filter.Limit, ct);
    }
}
