using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.Logging.Abstractions;
using RestaurantServer.Services;

namespace RestaurantServer.Tests;

public class PipelineKeysTests
{
    private static PipelineKeys Keys() => new(
        new ConfigurationBuilder().AddInMemoryCollection(new Dictionary<string, string?>
        {
            ["Pipelines:restaurant-01:Key"] = "k1",
            ["Pipelines:branch-02:Key"] = "k2",
            ["Pipelines:no-key:Key"] = "",
        }).Build(),
        NullLogger<PipelineKeys>.Instance);

    [Theory]
    [InlineData("Bearer k1", "restaurant-01")]
    [InlineData("Bearer k2", "branch-02")]
    [InlineData("Bearer  k1 ", "restaurant-01")]
    [InlineData("Bearer wrong", null)]
    [InlineData("k1", null)]
    [InlineData("Bearer ", null)] // the unconfigured pipeline cannot be used with an empty key
    [InlineData(null, null)]
    public void Key_to_pipeline(string? header, string? expected) =>
        Assert.Equal(expected, Keys().PipelineFor(header));

    [Fact]
    public void Pipelines_without_a_key_are_not_listed() =>
        Assert.Equal(["branch-02", "restaurant-01"], Keys().PipelineIds.Order());
}
