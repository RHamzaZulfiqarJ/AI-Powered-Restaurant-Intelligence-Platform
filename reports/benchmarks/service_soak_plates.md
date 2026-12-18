# Service soak test (cam01, 30 min, normal)

**PASSED** — 2026-12-18T15:21:05+00:00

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
| Frames processed / expected | 18009 / 18000 |
| Live pictures to the viewer per s / age p95 ms | 9.96 / 181.2 |
| Production hours of frames after warm-up | 0.42 (at 10 FPS) |
| FPS after warm-up (mean / min) | {'mean': 10.0, 'min': 9.98} |
| Live frames | {'rendered': 17944, 'rendered_clean': 0, 'skipped': 65, 'errors': 0, 'last_error': None, 'enabled': True, 'viewers': 0, 'sent': 0, 'age_p50_ms': None, 'age_p95_ms': None} |
| Private memory after warm-up (leak criterion) | {'slope_mb_per_h': 3.62, 'wall_slope_mb_per_h': 3.62, 'growth_mb': 6.5, 'first_mb': 4671.5, 'last_mb': 4678.0, 'min_mb': 4663.7, 'max_mb': 4699.5} |
| RSS / working set after warm-up (information only) | {'slope_mb_per_h': -259.64, 'wall_slope_mb_per_h': -259.66, 'growth_mb': -436.7, 'first_mb': 2066.4, 'last_mb': 1629.7, 'min_mb': 1629.7, 'max_mb': 2093.1} |
| GPU reserved after warm-up | {'slope_mb_per_h': 0.0, 'wall_slope_mb_per_h': 0.0, 'growth_mb': 0.0, 'first_mb': 510.0, 'last_mb': 510.0, 'min_mb': 510.0, 'max_mb': 510.0} |
| Python allocations (tracemalloc) | - |
| Final latencies (ms) | {'detect_p50': 28.3, 'detect_p95': 33.8, 'logic_p50': 3.0, 'render_p50': 71.5, 'cycle_p95': 82.0, 'frame_age_p95': 82.6} |
| Max database backlog | 0 |
| Checks raised during the run | none |
| Graceful stop | 0.49 s |
| Database rows / size | {'occupancy_events': 1, 'count_events': 1, 'occupancy_sessions': 1, 'camera_health': 181, 'hourly_metrics': 15, 'state_snapshots': 20} / 0.27 MB |
| History consistency | ok=True, errors 0, warnings 0 |
