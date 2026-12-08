# Service soak test (cam01, 25 min, fast)

**FAILED** — 2026-12-08T14:01:31+00:00

| Criterion | Result |
|---|---|
| throughput | None |
| no_memory_trend | False |
| no_gpu_trend | True |
| no_frame_errors | True |
| no_live_frame_errors | True |
| no_db_failures | True |
| backlog_bounded | True |
| graceful_stop | True |
| history_consistent | True |

| Measure | Value |
|---|---|
| Frames processed / expected | 29640 / - |
| Production hours of frames after warm-up | 2.45 (at 3 FPS) |
| FPS after warm-up (mean / min) | {'mean': 21.72, 'min': 11.4} |
| Live frames | {'rendered': 6372, 'skipped': 23266, 'errors': 0, 'last_error': None} |
| Private memory after warm-up (leak criterion) | {'slope_mb_per_h': 20.25, 'wall_slope_mb_per_h': 152.64, 'growth_mb': 118.5, 'first_mb': 4164.6, 'last_mb': 4283.1, 'min_mb': 4164.6, 'max_mb': 4317.7} |
| RSS / working set after warm-up (information only) | {'slope_mb_per_h': -1.46, 'wall_slope_mb_per_h': -12.04, 'growth_mb': -465.2, 'first_mb': 1915.8, 'last_mb': 1450.6, 'min_mb': 1450.6, 'max_mb': 2031.1} |
| GPU reserved after warm-up | {'slope_mb_per_h': 0.0, 'wall_slope_mb_per_h': 0.0, 'growth_mb': 0.0, 'first_mb': 228.0, 'last_mb': 228.0, 'min_mb': 228.0, 'max_mb': 228.0} |
| Python allocations (tracemalloc) | {'slope_mb_per_h': 2.19, 'wall_slope_mb_per_h': 16.45, 'growth_mb': 4.8, 'first_mb': 118.3, 'last_mb': 123.1, 'min_mb': 115.1, 'max_mb': 131.9} |
| Final latencies (ms) | {'detect_p50': 24.3, 'detect_p95': 30.8, 'logic_p50': 10.6, 'render_p50': 211.8, 'cycle_p95': 42.6, 'frame_age_p95': 51.4} |
| Max database backlog | 0 |
| Checks raised during the run | none |
| Graceful stop | 0.48 s |
| Database rows / size | {'occupancy_events': 1, 'count_events': 1, 'occupancy_sessions': 1, 'camera_health': 1473, 'hourly_metrics': 15, 'state_snapshots': 20} / 0.38 MB |
| History consistency | ok=True, errors 0, warnings 0 |

| Python allocation growth (top) | KB | Count |
|---|---|---|
| src\restaurant_ai\annotation\layout_overlay.py:42 | 4179.5 | 7 |
| site-packages\ultralytics\trackers\utils\kalman_filter.py:197 | 2031.5 | 821 |
| src\restaurant_ai\state\locked_count.py:104 | 1092.0 | 17271 |
| site-packages\ultralytics\trackers\utils\kalman_filter.py:195 | 273.7 | 523 |
| src\restaurant_ai\camera\reader.py:281 | 159.2 | 3396 |
| site-packages\ultralytics\trackers\byte_tracker.py:525 | 92.2 | 1532 |
| src\restaurant_ai\annotation\layout_overlay.py:40 | 85.9 | 3 |
| site-packages\torch\cuda\memory.py:239 | 73.9 | 1351 |
| src\restaurant_ai\camera\reader.py:160 | 60.2 | 550 |
| src\restaurant_ai\occupancy\tabletop.py:162 | 57.7 | 738 |
| site-packages\ultralytics\trackers\byte_tracker.py:99 | 55.5 | 592 |
| scripts\soak_service.py:122 | 55.5 | 240 |
| site-packages\numpy\lib\_twodim_base_impl.py:320 | 52.8 | 178 |
| src\restaurant_ai\database\writer.py:133 | 48.9 | 1549 |
| src\restaurant_ai\tracking\motion.py:164 | 44.5 | 446 |
