# Service soak test (cam01, 30 min, normal)

**PASSED** — 2026-12-11T20:26:37+00:00

| Criterion | Result |
|---|---|
| throughput | True |
| no_memory_trend | True |
| no_gpu_trend | True |
| no_frame_errors | True |
| no_live_frame_errors | True |
| live_picture_kept_up | True |
| no_db_failures | True |
| backlog_bounded | True |
| graceful_stop | True |
| history_consistent | True |

| Measure | Value |
|---|---|
| Frames processed / expected | 18008 / 18000 |
| Live pictures to the viewer per s / age p95 ms | 10.0 / 132.5 |
| Production hours of frames after warm-up | 0.42 (at 10 FPS) |
| FPS after warm-up (mean / min) | {'mean': 10.0, 'min': 9.98} |
| Live frames | {'rendered': 18008, 'rendered_clean': 0, 'skipped': 0, 'errors': 0, 'last_error': None, 'enabled': True, 'viewers': 0, 'sent': 0, 'age_p50_ms': None, 'age_p95_ms': None} |
| Private memory after warm-up (leak criterion) | {'slope_mb_per_h': -73.35, 'wall_slope_mb_per_h': -73.35, 'growth_mb': 16.9, 'first_mb': 4233.9, 'last_mb': 4250.8, 'min_mb': 4203.6, 'max_mb': 4277.0} |
| RSS / working set after warm-up (information only) | {'slope_mb_per_h': -553.3, 'wall_slope_mb_per_h': -553.32, 'growth_mb': -159.2, 'first_mb': 1927.2, 'last_mb': 1768.0, 'min_mb': 1753.5, 'max_mb': 1966.7} |
| GPU reserved after warm-up | {'slope_mb_per_h': 0.0, 'wall_slope_mb_per_h': 0.0, 'growth_mb': 0.0, 'first_mb': 228.0, 'last_mb': 228.0, 'min_mb': 228.0, 'max_mb': 228.0} |
| Python allocations (tracemalloc) | - |
| Final latencies (ms) | {'detect_p50': 33.1, 'detect_p95': 35.7, 'logic_p50': 3.0, 'render_p50': 67.3, 'cycle_p95': 50.2, 'frame_age_p95': 50.5} |
| Max database backlog | 0 |
| Checks raised during the run | none |
| Graceful stop | 0.23 s |
| Database rows / size | {'occupancy_events': 1, 'count_events': 1, 'occupancy_sessions': 1, 'camera_health': 181, 'hourly_metrics': 15, 'state_snapshots': 20} / 0.27 MB |
| History consistency | ok=True, errors 0, warnings 0 |
