// Video behind the sign-in (Module 3.12): /video/{camera_id} and /video/{camera_id}/snapshot.jpg
// are forwarded (YARP) to the pipeline's local API, which serves the MJPEG with faces
// blurred. The pipeline's address is Pipelines:<id>:VideoUrl, e.g. http://camera-pc:8000.
// The user's cookie and any credentials are never passed on to the pipeline.

using System.Net;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using RestaurantServer.Services;
using Yarp.ReverseProxy.Forwarder;

namespace RestaurantServer.Controllers;

[Route("video/{cameraId}")]
[Authorize(Policy = Auth.SignedIn)]
public sealed class VideoController(CameraDirectory cameras, IConfiguration config, IHttpForwarder forwarder) : ControllerBase
{
    private static readonly HttpMessageInvoker Client = new(new SocketsHttpHandler
    {
        UseProxy = false,
        AllowAutoRedirect = false,
        AutomaticDecompression = DecompressionMethods.None,
        UseCookies = false,
        ConnectTimeout = TimeSpan.FromSeconds(10),
    });

    [HttpGet]
    public Task<IResult> Stream(string cameraId, [FromQuery(Name = "pipeline_id")] string? pipelineId) =>
        ForwardAsync(cameraId, pipelineId, $"/stream/{Uri.EscapeDataString(cameraId)}");

    [HttpGet("snapshot.jpg")]
    public Task<IResult> Snapshot(string cameraId, [FromQuery(Name = "pipeline_id")] string? pipelineId) =>
        ForwardAsync(cameraId, pipelineId, $"/stream/{Uri.EscapeDataString(cameraId)}/snapshot.jpg");

    private async Task<IResult> ForwardAsync(string cameraId, string? pipelineId, string path)
    {
        var (camera, problem) = await ApiResults.ResolveCameraAsync(cameras, User, cameraId, pipelineId);
        if (camera is null)
        {
            return problem!;
        }
        var baseUrl = config[$"Pipelines:{camera.PipelineId}:VideoUrl"];
        if (string.IsNullOrWhiteSpace(baseUrl))
        {
            return ApiResults.Error(503, "video_not_configured",
                $"Set Pipelines:{camera.PipelineId}:VideoUrl to the pipeline's address");
        }
        var query = Request.Query.TryGetValue("max_frames", out var max) ? $"?max_frames={Uri.EscapeDataString(max!)}" : "";
        var error = await forwarder.SendAsync(HttpContext, baseUrl.TrimEnd('/'), Client,
            new ForwarderRequestConfig { ActivityTimeout = TimeSpan.FromSeconds(30) },
            new PathTransformer(path + query));
        if (error != ForwarderError.None && !Response.HasStarted)
        {
            return ApiResults.Error(502, "video_unavailable", $"The pipeline's video is not reachable ({error})");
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
