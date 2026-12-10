// Video behind the login (Module 3.12): /video/{camera_id} and /video/{camera_id}/snapshot.jpg
// are forwarded (YARP) to the pipeline's local API, which serves the MJPEG with faces
// blurred. The pipeline's address is Pipelines:<id>:VideoUrl, e.g. http://camera-pc:8000.
// The user's cookie and any credentials are never passed on to the pipeline.

using System.Net;
using System.Security.Claims;
using RestaurantServer.Ingest;
using Yarp.ReverseProxy.Forwarder;

namespace RestaurantServer.Api;

public static class Video
{
    private static readonly HttpMessageInvoker Client = new(new SocketsHttpHandler
    {
        UseProxy = false,
        AllowAutoRedirect = false,
        AutomaticDecompression = DecompressionMethods.None,
        UseCookies = false,
        ConnectTimeout = TimeSpan.FromSeconds(10),
    });

    public static void MapVideo(this IEndpointRouteBuilder app)
    {
        app.MapGet("/video/{cameraId}", (string cameraId, string? pipeline_id, HttpContext context, CameraDirectory cameras,
                IConfiguration config, IHttpForwarder forwarder) =>
            ForwardAsync(context, cameras, config, forwarder, cameraId, pipeline_id, $"/stream/{Uri.EscapeDataString(cameraId)}"))
            .RequireAuthorization(Auth.SignedIn);
        app.MapGet("/video/{cameraId}/snapshot.jpg", (string cameraId, string? pipeline_id, HttpContext context,
                CameraDirectory cameras, IConfiguration config, IHttpForwarder forwarder) =>
            ForwardAsync(context, cameras, config, forwarder, cameraId, pipeline_id,
                $"/stream/{Uri.EscapeDataString(cameraId)}/snapshot.jpg"))
            .RequireAuthorization(Auth.SignedIn);
    }

    private static async Task<IResult> ForwardAsync(HttpContext context, CameraDirectory cameras, IConfiguration config,
        IHttpForwarder forwarder, string cameraId, string? pipelineId, string path)
    {
        var (camera, problem) = await PublicApi.ResolveCameraAsync(cameras, context.User, cameraId, pipelineId);
        if (camera is null)
        {
            return problem!;
        }
        var baseUrl = config[$"Pipelines:{camera.PipelineId}:VideoUrl"];
        if (string.IsNullOrWhiteSpace(baseUrl))
        {
            return EventsEndpoint.Error(503, "video_not_configured",
                $"Set Pipelines:{camera.PipelineId}:VideoUrl to the pipeline's address");
        }
        var query = context.Request.Query.TryGetValue("max_frames", out var max) ? $"?max_frames={Uri.EscapeDataString(max!)}" : "";
        var error = await forwarder.SendAsync(context, baseUrl.TrimEnd('/'), Client,
            new ForwarderRequestConfig { ActivityTimeout = TimeSpan.FromSeconds(30) },
            new PathTransformer(path + query));
        if (error != ForwarderError.None && !context.Response.HasStarted)
        {
            return EventsEndpoint.Error(502, "video_unavailable", $"The pipeline's video is not reachable ({error})");
        }
        return Results.Empty;
    }

    private sealed class PathTransformer(string pathAndQuery) : HttpTransformer
    {
        public override async ValueTask TransformRequestAsync(HttpContext httpContext, HttpRequestMessage proxyRequest,
            string destinationPrefix, CancellationToken cancellationToken)
        {
            await base.TransformRequestAsync(httpContext, proxyRequest, destinationPrefix, cancellationToken);
            proxyRequest.RequestUri = new Uri(destinationPrefix + pathAndQuery);
            proxyRequest.Headers.Remove("Cookie");          // the user's session stays here
            proxyRequest.Headers.Authorization = null;
            proxyRequest.Headers.Host = null;
        }
    }
}
