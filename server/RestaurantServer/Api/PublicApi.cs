// The public REST API (Module 3.12), for signed-in users, filtered to their branches.
// The pipeline's local API (docs/api.md, docs/openapi.json) is the model: same names,
// same error format, history oldest first with from/to/limit.

using System.Globalization;
using System.Security.Claims;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Contract;
using RestaurantServer.Data;
using RestaurantServer.Ingest;
using RestaurantServer.Link;

namespace RestaurantServer.Api;

public sealed record CameraCommandRequest(string Name, Dictionary<string, JsonElement>? Args);

public static partial class PublicApi
{
    public const int DefaultLimit = 500;
    public const int MaxLimit = 5000;

    public static void MapPublicApi(this IEndpointRouteBuilder app)
    {
        var api = app.MapGroup("/api/v1").RequireAuthorization(Auth.SignedIn);

        api.MapGet("/cameras", async (ClaimsPrincipal user, CameraDirectory cameras, LinkRegistry links, CancellationToken ct) =>
        {
            var list = (await cameras.AllAsync(ct)).Where(c => Access.CanSee(user, c)).Select(c => Describe(c, links));
            return Json(list);
        });

        api.MapGet("/cameras/{cameraId}", async (string cameraId, string? pipeline_id, ClaimsPrincipal user,
            CameraDirectory cameras, LinkRegistry links) =>
        {
            var (camera, problem) = await ResolveCameraAsync(cameras, user, cameraId, pipeline_id);
            return camera is null ? problem! : Json(Describe(camera, links));
        });

        api.MapGet("/cameras/{cameraId}/health", async (string cameraId, string? pipeline_id, int? limit,
            ClaimsPrincipal user, CameraDirectory cameras, ServerDbContext db, CancellationToken ct) =>
        {
            var (camera, problem) = await ResolveCameraAsync(cameras, user, cameraId, pipeline_id);
            if (camera is null)
            {
                return problem!;
            }
            var rows = await db.CameraHealth.AsNoTracking()
                .Where(x => x.PipelineId == camera.PipelineId && x.CameraId == camera.CameraId)
                .OrderByDescending(x => x.At).ThenByDescending(x => x.Id)
                .Take(Math.Clamp(limit ?? 30, 1, 500))
                .Select(x => new { x.At, x.Status, x.Fps, x.LatencyMs })
                .ToListAsync(ct);
            return Json(rows); // newest first: the camera's status, processing rate and delay
        });

        api.MapGet("/live", async (string? camera_id, ClaimsPrincipal user, CameraDirectory cameras, LinkRegistry links) =>
        {
            var result = new JsonArray();
            int tables = 0, inUse = 0, guests = 0, unknown = 0;
            foreach (var (pipeline, snapshot) in links.AllLive())
            {
                if (!snapshot.State.TryGetProperty("cameras", out var list) || list.ValueKind != JsonValueKind.Array)
                {
                    continue;
                }
                foreach (var cam in list.EnumerateArray())
                {
                    var id = cam.TryGetProperty("camera_id", out var v) ? v.GetString() : null;
                    if (id is null || (camera_id is not null && id != camera_id)
                        || !Access.CanSee(user, await cameras.GetAsync(pipeline, id)))
                    {
                        continue;
                    }
                    var node = JsonNode.Parse(cam.GetRawText())!.AsObject();
                    node["pipeline_id"] = pipeline;
                    node["received_at"] = snapshot.ReceivedAt;
                    if (cam.TryGetProperty("totals", out var t) && t.ValueKind == JsonValueKind.Object)
                    {
                        tables += t.GetProperty("tables").GetInt32();
                        inUse += t.GetProperty("in_use").GetInt32();
                        guests += t.GetProperty("guests").GetInt32();
                        unknown += t.GetProperty("unknown").GetInt32();
                    }
                    result.Add(node);
                }
            }
            return Json(new JsonObject
            {
                ["time"] = DateTimeOffset.UtcNow,
                ["totals"] = new JsonObject { ["tables"] = tables, ["in_use"] = inUse, ["guests"] = guests, ["unknown"] = unknown },
                ["cameras"] = result,
            });
        });

        api.MapGet("/tables", async (string? camera_id, ClaimsPrincipal user, CameraDirectory cameras, ServerDbContext db,
            LinkRegistry links, CancellationToken ct) =>
        {
            var output = new JsonArray();
            foreach (var cam in (await cameras.AllAsync(ct)).Where(c => Access.CanSee(user, c)
                         && (camera_id is null || c.CameraId == camera_id)))
            {
                var layout = await Layouts.CurrentAsync(db, links, cam, ct); // the one in use (3.15)
                if (layout is not null)
                {
                    output.Add(DescribeLayout(cam, layout));
                }
            }
            return Json(output);
        });

        var history = api.MapGroup("/history");
        history.MapGet("/sessions", async (HttpRequest request, ClaimsPrincipal user, CameraDirectory cameras,
            ServerDbContext db, string? status, CancellationToken ct) =>
        {
            var (filter, problem) = await HistoryFilter.ParseAsync(request, user, cameras, ct);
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
            return await PageAsync(query.OrderBy(x => x.StartedAt).ThenBy(x => x.Id), filter.Limit, ct);
        });
        history.MapGet("/state-changes", async (HttpRequest request, ClaimsPrincipal user, CameraDirectory cameras,
            ServerDbContext db, bool? shown_only, CancellationToken ct) =>
        {
            var (filter, problem) = await HistoryFilter.ParseAsync(request, user, cameras, ct);
            if (filter is null)
            {
                return problem!;
            }
            var query = filter.Apply(db.StateChanges.AsNoTracking());
            if (shown_only ?? true)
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
            return await PageAsync(query.OrderBy(x => x.At).ThenBy(x => x.Id), filter.Limit, ct);
        });
        history.MapGet("/party-sizes", async (HttpRequest request, ClaimsPrincipal user, CameraDirectory cameras,
            ServerDbContext db, CancellationToken ct) =>
        {
            var (filter, problem) = await HistoryFilter.ParseAsync(request, user, cameras, ct);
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
            return await PageAsync(query.OrderBy(x => x.At).ThenBy(x => x.Id), filter.Limit, ct);
        });
        history.MapGet("/hourly", async (HttpRequest request, ClaimsPrincipal user, CameraDirectory cameras,
            ServerDbContext db, CancellationToken ct) =>
        {
            var (filter, problem) = await HistoryFilter.ParseAsync(request, user, cameras, ct);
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
            return await PageAsync(query.OrderBy(x => x.Hour).ThenBy(x => x.TableId), filter.Limit, ct);
        });

        api.MapGet("/pipelines", (PipelineKeys keys, LinkRegistry links) =>
        {
            var now = DateTimeOffset.UtcNow;
            return Json(keys.PipelineIds.Select(id =>
            {
                var link = links.Get(id);
                var live = links.GetLive(id);
                return new
                {
                    pipeline_id = id,
                    linked = link is not null,
                    connected_at = link?.ConnectedAt,
                    software_version = link?.Hello?.SoftwareVersion,
                    live_received_at = live?.ReceivedAt,
                    live_age_seconds = live is null ? (double?)null : Math.Round((now - live.ReceivedAt).TotalSeconds, 1),
                };
            }));
        }).RequireAuthorization(Auth.Operators);

        api.MapPost("/cameras/{cameraId}/commands", async (string cameraId, string? pipeline_id, CameraCommandRequest request,
            ClaimsPrincipal user, CameraDirectory cameras, LinkRegistry links, ILoggerFactory logs, ServerDbContext db,
            TimeProvider clock, CancellationToken ct) =>
        {
            var (camera, problem) = await ResolveCameraAsync(cameras, user, cameraId, pipeline_id);
            if (camera is null)
            {
                return problem!;
            }
            if (!Access.CanCommand(user, camera.BranchId))
            {
                return EventsEndpoint.Error(403, "forbidden", "Commands need the admin or manager role for this branch");
            }
            if (!CommandMessage.Names.Contains(request.Name) || request.Name == "status")
            {
                return EventsEndpoint.Error(422, "invalid_request", $"Unknown camera command '{request.Name}'");
            }
            var now = DateTimeOffset.UtcNow;
            var command = new CommandMessage
            {
                CommandId = Guid.NewGuid().ToString(), Name = request.Name, CameraId = camera.CameraId,
                Args = request.Args ?? [], IssuedAt = now, ExpiresAt = now.AddMinutes(1),
            };
            logs.CreateLogger("RestaurantServer.Commands").LogInformation(
                "{User} sends {Command} to {Pipeline}/{Camera}", user.Identity?.Name, request.Name, camera.PipelineId, camera.CameraId);
            // every command is recorded: who changed a layout, and with what result (Module 3.15)
            var entry = new CommandLogRecord
            {
                PipelineId = camera.PipelineId, CameraId = camera.CameraId, Name = request.Name,
                UserName = user.Identity?.Name, At = clock.GetUtcNow(),
            };
            IResult answer;
            try
            {
                var result = await links.SendCommandAsync(camera.PipelineId, command, TimeSpan.FromSeconds(60), ct);
                (entry.Status, entry.Code, entry.Message) = (result.Status, result.Code, result.Message);
                if (result.Result is { ValueKind: JsonValueKind.Object } r && r.TryGetProperty("layout_hash", out var h)
                    && h.ValueKind == JsonValueKind.String)
                {
                    entry.LayoutHash = h.GetString();
                }
                answer = Json(result);
            }
            catch (TimeoutException)
            {
                (entry.Status, entry.Message) = ("timeout", "The pipeline did not answer within 60 s");
                answer = EventsEndpoint.Error(504, "timeout", entry.Message);
            }
            catch (LinkClosedException ex)
            {
                (entry.Status, entry.Message) = ("link_closed", ex.Message);
                answer = EventsEndpoint.Error(409, "link_closed", ex.Message);
            }
            catch (InvalidOperationException ex)
            {
                (entry.Status, entry.Message) = ("not_connected", ex.Message);
                answer = EventsEndpoint.Error(409, "pipeline_not_connected", ex.Message);
            }
            if (request.Name != "reference_picture") // pictures are not changes
            {
                db.CommandLog.Add(entry);
                await db.SaveChangesAsync(CancellationToken.None);
            }
            return answer;
        });
    }

    /// <summary>The camera the user asks for: 404 if unknown or not visible (no hint that
    /// another branch's camera exists), 400 if several pipelines have that id.</summary>
    public static async Task<(CameraEntry? Camera, IResult? Problem)> ResolveCameraAsync(
        CameraDirectory cameras, ClaimsPrincipal user, string cameraId, string? pipelineId)
    {
        var matches = (await cameras.AllAsync())
            .Where(c => c.CameraId == cameraId && (pipelineId is null || c.PipelineId == pipelineId)
                        && Access.CanSee(user, c))
            .ToList();
        return matches.Count switch
        {
            0 => (null, EventsEndpoint.Error(404, "camera_not_found", $"No camera '{cameraId}'")),
            1 => (matches[0], null),
            _ => (null, EventsEndpoint.Error(400, "ambiguous_camera",
                $"Camera '{cameraId}' exists in several pipelines; add ?pipeline_id=")),
        };
    }

    private static object Describe(CameraEntry c, LinkRegistry links)
    {
        var live = links.GetLive(c.PipelineId);
        string? cameraStatus = null, status = null;
        if (live is not null && live.State.TryGetProperty("cameras", out var list) && list.ValueKind == JsonValueKind.Array)
        {
            foreach (var cam in list.EnumerateArray())
            {
                if (cam.TryGetProperty("camera_id", out var id) && id.GetString() == c.CameraId)
                {
                    status = cam.TryGetProperty("status", out var s) ? s.GetString() : null;
                    cameraStatus = cam.TryGetProperty("camera_status", out var cs) && cs.ValueKind == JsonValueKind.String
                        ? cs.GetString() : null;
                }
            }
        }
        return new
        {
            pipeline_id = c.PipelineId, camera_id = c.CameraId, name = c.Name, branch_id = c.BranchId,
            pipeline_linked = links.IsLinked(c.PipelineId), status, camera_status = cameraStatus,
            live_received_at = live?.ReceivedAt,
        };
    }

    private static JsonObject DescribeLayout(CameraEntry cam, LayoutVersionRecord layout)
    {
        var tables = new JsonArray();
        using var doc = JsonDocument.Parse(layout.LayoutJson);
        if (doc.RootElement.TryGetProperty("tables", out var list))
        {
            foreach (var t in list.EnumerateArray())
            {
                var seats = t.TryGetProperty("seats", out var s) ? s.GetArrayLength() : 0;
                var capacity = t.TryGetProperty("capacity", out var c) && c.ValueKind == JsonValueKind.Number ? c.GetInt32() : seats;
                tables.Add(new JsonObject
                {
                    ["table_id"] = t.GetProperty("id").GetString(),
                    ["label"] = t.TryGetProperty("label", out var l) ? l.GetString() : "",
                    ["capacity"] = capacity,
                    ["seats"] = seats,
                    ["group"] = t.TryGetProperty("group", out var g) && g.ValueKind == JsonValueKind.String ? g.GetString() : null,
                    ["polygon"] = t.TryGetProperty("polygon", out var p) ? JsonNode.Parse(p.GetRawText()) : null,
                });
            }
        }
        var reference = doc.RootElement.TryGetProperty("reference", out var r) ? JsonNode.Parse(r.GetRawText()) : null;
        return new JsonObject
        {
            ["pipeline_id"] = cam.PipelineId, ["camera_id"] = cam.CameraId, ["layout_hash"] = layout.LayoutHash,
            ["source"] = layout.Source, ["created_at"] = layout.CreatedAt, ["reference"] = reference,
            ["tables"] = tables,
        };
    }

    private static async Task<IResult> PageAsync<T>(IQueryable<T> query, int limit, CancellationToken ct)
    {
        var rows = await query.Take(limit + 1).ToListAsync(ct);
        var truncated = rows.Count > limit;
        if (truncated)
        {
            rows.RemoveAt(rows.Count - 1);
        }
        return Json(new { count = rows.Count, limit, truncated, items = rows });
    }

    private static IResult Json(object value) => Results.Json(value, ContractJson.Options);

    [GeneratedRegex(@"(Z|[+-]\d{2}:\d{2})$", RegexOptions.IgnoreCase)]
    internal static partial Regex HasOffset();
}

/// <summary>camera_id, table_id, pipeline_id, from, to, limit — and the cameras the user may see.</summary>
public sealed class HistoryFilter
{
    public string? CameraId { get; private init; }
    public string? TableId { get; private init; }
    public DateTimeOffset? From { get; private init; }
    public DateTimeOffset? To { get; private init; }
    public int Limit { get; private init; }
    private IReadOnlyList<string>? AllowedKeys { get; init; } // "pipeline|camera"; null: all

    public static async Task<(HistoryFilter? Filter, IResult? Problem)> ParseAsync(
        HttpRequest request, ClaimsPrincipal user, CameraDirectory cameras, CancellationToken ct)
    {
        var q = request.Query;
        DateTimeOffset? from = null, to = null;
        foreach (var name in new[] { "from", "to" })
        {
            var text = q[name].ToString();
            if (text.Length == 0)
            {
                continue;
            }
            if (!PublicApi.HasOffset().IsMatch(text)
                || !DateTimeOffset.TryParse(text, CultureInfo.InvariantCulture, DateTimeStyles.None, out var value))
            {
                return (null, EventsEndpoint.Error(422, "invalid_request",
                    $"'{name}' must be ISO 8601 with a time zone, e.g. 2026-12-08T18:00:00Z or +05:00"));
            }
            if (name == "from") from = value; else to = value;
        }
        if (from is not null && to is not null && from >= to)
        {
            return (null, EventsEndpoint.Error(422, "invalid_request", "'from' must be before 'to'"));
        }
        var limit = PublicApi.DefaultLimit;
        if (q["limit"].ToString() is { Length: > 0 } limitText
            && (!int.TryParse(limitText, out limit) || limit < 1 || limit > PublicApi.MaxLimit))
        {
            return (null, EventsEndpoint.Error(422, "invalid_request", $"'limit' must be 1 to {PublicApi.MaxLimit}"));
        }
        var pipeline = q["pipeline_id"].ToString() is { Length: > 0 } p ? p : null;
        var camera = q["camera_id"].ToString() is { Length: > 0 } c ? c : null;
        IReadOnlyList<string>? allowed = null;
        if (!Access.SeesAll(user) || pipeline is not null)
        {
            allowed = (await cameras.AllAsync(ct))
                .Where(x => Access.CanSee(user, x) && (pipeline is null || x.PipelineId == pipeline))
                .Select(x => $"{x.PipelineId}|{x.CameraId}").ToList();
        }
        return (new HistoryFilter
        {
            CameraId = camera, TableId = q["table_id"].ToString() is { Length: > 0 } t ? t : null,
            From = from, To = to, Limit = limit, AllowedKeys = allowed,
        }, null);
    }

    public IQueryable<T> Apply<T>(IQueryable<T> query) where T : StoredMessage
    {
        if (AllowedKeys is not null)
        {
            var keys = AllowedKeys;
            query = query.Where(x => keys.Contains(x.PipelineId + "|" + x.CameraId));
        }
        if (CameraId is not null)
        {
            query = query.Where(x => x.CameraId == CameraId);
        }
        if (TableId is not null)
        {
            query = query.Where(x => EF.Property<string>(x, "TableId") == TableId);
        }
        return query;
    }
}
