// Pipeline keys (contract §2). Configured as Pipelines:<pipeline id>:Key — in development
// with `dotnet user-secrets`, in production as environment variables
// (Pipelines__restaurant-01__Key). Never in appsettings.json.

using System.Security.Cryptography;
using System.Text;

namespace RestaurantServer.Services;

public sealed class PipelineKeys
{
    private readonly List<(string Id, byte[] KeyHash)> _keys = [];

    public PipelineKeys(IConfiguration config, ILogger<PipelineKeys> log)
    {
        foreach (var pipeline in config.GetSection("Pipelines").GetChildren())
        {
            var key = pipeline["Key"];
            if (string.IsNullOrWhiteSpace(key))
            {
                log.LogWarning("Pipeline {Pipeline} has no key configured: it cannot connect", pipeline.Key);
                continue;
            }
            _keys.Add((pipeline.Key, Hash(key)));
        }
        if (_keys.Count == 0)
        {
            log.LogWarning("No pipeline keys configured (Pipelines:<id>:Key): no pipeline can connect");
        }
    }

    public IReadOnlyList<string> PipelineIds => _keys.Select(k => k.Id).ToList();

    /// <summary>The pipeline a "Bearer key" header belongs to, or null.</summary>
    public string? PipelineFor(string? authorization)
    {
        const string prefix = "Bearer ";
        if (authorization is null || !authorization.StartsWith(prefix, StringComparison.Ordinal))
        {
            return null;
        }
        var given = Hash(authorization[prefix.Length..].Trim());
        string? match = null;
        foreach (var (id, hash) in _keys) // compare every key in constant time
        {
            if (CryptographicOperations.FixedTimeEquals(given, hash))
            {
                match = id;
            }
        }
        return match;
    }

    private static byte[] Hash(string key) => SHA256.HashData(Encoding.UTF8.GetBytes(key));
}
