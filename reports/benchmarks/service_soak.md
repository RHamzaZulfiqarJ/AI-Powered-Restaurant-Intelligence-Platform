# Service soak test (cam01, 60 min)

**FAILED** — 2026-12-08T08:21:32+00:00

| Criterion | Result |
|---|---|
| throughput | True |
| no_memory_trend | False |
| no_gpu_trend | True |
| no_frame_errors | True |
| no_db_failures | True |
| backlog_bounded | True |
| graceful_stop | True |
| history_consistent | True |

| Measure | Value |
|---|---|
| Frames processed / expected | 10103 / 10800 |
| FPS after warm-up (mean / min) | {'mean': 2.8, 'min': 2.1} |
| Private memory after warm-up (leak criterion) | {'slope_mb_per_h': 45.33, 'growth_mb': 45.9, 'first_mb': 4088.8, 'last_mb': 4134.7} |
| RSS / working set after warm-up (information only) | {'slope_mb_per_h': -738.38, 'growth_mb': -568.5, 'first_mb': 970.3, 'last_mb': 401.8} |
| GPU reserved after warm-up | {'slope_mb_per_h': 0.0, 'growth_mb': 0.0, 'first_mb': 228.0, 'last_mb': 228.0} |
| Final latencies (ms) | {'detect_p50': 45.9, 'detect_p95': 67.5, 'logic_p50': 4.3, 'render_p50': 234.1, 'cycle_p95': 409.5, 'frame_age_p95': 427.2} |
| Max database backlog | 0 |
| Checks raised during the run | {'2.32 FPS over the last minute, target 3': 'warning', '2.22 FPS over the last minute, target 3': 'warning', '2.25 FPS over the last minute, target 3': 'warning', '2.28 FPS over the last minute, target 3': 'warning', '2.30 FPS over the last minute, target 3': 'warning', '2.27 FPS over the last minute, target 3': 'warning', '2.40 FPS over the last minute, target 3': 'warning', '2.35 FPS over the last minute, target 3': 'warning', '2.20 FPS over the last minute, target 3': 'warning', '2.18 FPS over the last minute, target 3': 'warning', '2.23 FPS over the last minute, target 3': 'warning', '2.37 FPS over the last minute, target 3': 'warning', '2.17 FPS over the last minute, target 3': 'warning', '2.15 FPS over the last minute, target 3': 'warning', '2.13 FPS over the last minute, target 3': 'warning', '2.38 FPS over the last minute, target 3': 'warning'} |
| Graceful stop | 1.2 s |
| Database rows / size | {'occupancy_events': 1, 'count_events': 1, 'occupancy_sessions': 1, 'camera_health': 358, 'hourly_metrics': 15, 'state_snapshots': 20} / 0.25 MB |
| History consistency | ok=True, errors 0, warnings 0 |
