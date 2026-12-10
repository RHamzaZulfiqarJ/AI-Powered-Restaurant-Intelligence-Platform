// What the API controllers share (Module 3.12, controllers since 3.15b): the error format
// {error: {code, message}}, JSON as the contract writes it (snake_case), finding a camera the
// user may see, describing cameras and layouts, history filters and pages.

using System.Globalization;
using System.Security.Claims;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using Microsoft.EntityFrameworkCore;
using RestaurantServer.Contract;
using RestaurantServer.Data;

namespace RestaurantServer.Services;

public static partial class ApiResults
{
    public const int DefaultLimit = 500;
    public const int MaxLimit = 5000;

    /// <summary>The error format of every route: {"error": {"code", "message"}}.</summary>
    public static IResult Error(int status, string code, string message) =>
        Results.Json(ErrorBody.Of(code, message), ContractJson.Options, statusCode: status);

    public static IResult Json(object value) => Results.Json(value, ContractJson.Options);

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
            0 => (null, Error(404, "camera_not_found", $"No camera '{cameraId}'")),
            1 => (matches[0], null),
            _ => (null, Error(400, "ambiguous_camera",
                $"Camera '{cameraId}' exists in several pipelines; add ?pipeline_id=")),
        };
    }

    public static object DescribeCamera(CameraEntry c, LinkRegistry links)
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

    public static JsonObject DescribeLayout(CameraEntry cam, LayoutVersionRecord layout)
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

    public static async Task<IResult> PageAsync<T>(IQueryable<T> query, int limit, CancellationToken ct)
    {
        var rows = await query.Take(limit + 1).ToListAsync(ct);
        var truncated = rows.Count > limit;
        if (truncated)
        {
            rows.RemoveAt(rows.Count - 1);
        }
        return Json(new { count = rows.Count, limit, truncated, items = rows });
    }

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
            if (!ApiResults.HasOffset().IsMatch(text)
                || !DateTimeOffset.TryParse(text, CultureInfo.InvariantCulture, DateTimeStyles.None, out var value))
            {
                return (null, ApiResults.Error(422, "invalid_request",
                    $"'{name}' must be ISO 8601 with a time zone, e.g. 2026-12-08T18:00:00Z or +05:00"));
            }
            if (name == "from") from = value; else to = value;
        }
        if (from is not null && to is not null && from >= to)
        {
            return (null, ApiResults.Error(422, "invalid_request", "'from' must be before 'to'"));
        }
        var limit = ApiResults.DefaultLimit;
        if (q["limit"].ToString() is { Length: > 0 } limitText
            && (!int.TryParse(limitText, out limit) || limit < 1 || limit > ApiResults.MaxLimit))
        {
            return (null, ApiResults.Error(422, "invalid_request", $"'limit' must be 1 to {ApiResults.MaxLimit}"));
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
