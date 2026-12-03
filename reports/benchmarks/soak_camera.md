# Camera soak test

- Duration: 10.0 min, processing 5.0 FPS with `yolo26s-pose@960`
- Frames processed: 3000 (5.0 FPS effective)
- Lag (capture → inference done) overall: {'frames': 3000, 'lag_mean_ms': 55.0, 'lag_p95_ms': 112.4, 'lag_max_ms': 127.8, 'pickup_p95_ms': 1.1}
- First 5 min: {'frames': 1499, 'lag_mean_ms': 54.6, 'lag_p95_ms': 112.5, 'lag_max_ms': 127.8, 'pickup_p95_ms': 1.2}
- Last 5 min: {'frames': 1500, 'lag_mean_ms': 55.4, 'lag_p95_ms': 112.1, 'lag_max_ms': 125.2, 'pickup_p95_ms': 0.9}
- RSS: start 1412.7 → minute 1 1612.6 → end 1414.1 MB
- Verdict: {'lag_p95_growth_ms': -0.4, 'rss_growth_since_minute1_mb': -198.5, 'no_lag_growth': True, 'no_memory_growth': True}

| Minute | Frames | Lag mean ms | Lag p95 ms | Lag max ms | RSS MB | GPU MB | Camera FPS | Dropped (cum.) |
|---|---|---|---|---|---|---|---|---|
| 1 | 300 | 50.8 | 110.2 | 127.1 | 1612.6 | 72.4 | 23.96 | 66 |
| 2 | 300 | 51.6 | 108.7 | 122.9 | 1607.3 | 72.4 | 24.07 | 129 |
| 3 | 300 | 55.0 | 111.3 | 127.8 | 1609.9 | 72.4 | 24.06 | 206 |
| 4 | 299 | 57.3 | 113.5 | 124.0 | 1616.3 | 72.4 | 23.9 | 291 |
| 5 | 300 | 58.4 | 115.3 | 123.9 | 1588.1 | 72.4 | 23.98 | 379 |
| 6 | 301 | 56.5 | 112.9 | 125.2 | 1531.0 | 72.4 | 24.03 | 472 |
| 7 | 300 | 56.1 | 112.6 | 124.5 | 1538.2 | 72.4 | 23.92 | 555 |
| 8 | 300 | 55.5 | 111.4 | 121.3 | 1533.2 | 72.4 | 24.05 | 645 |
| 9 | 299 | 53.2 | 113.4 | 124.2 | 1540.3 | 72.4 | 24.07 | 720 |
| 10 | 300 | 55.5 | 108.0 | 120.4 | 1544.5 | 72.4 | 24.07 | 826 |
