# Processing-rate profile: plates

- Camera `cam01`; 60 s measured per rate after 15 s warm-up; 2026-12-17T17:37:10+00:00
- Machine: 24 logical CPUs; GPU: NVIDIA RTX A2000 8GB Laptop GPU
- Settings changed for this run: none

## Rate, cycle and video

| Target | Reached | Cycle p95 ms | Frame age p95 ms | Video pictures/s | Video age p50 / p95 ms | CPU % (cores) | GPU busy mean / max % | Errors |
|---|---|---|---|---|---|---|---|---|
| 10 | 10.0 | 108.2 | 109.1 | 9.97 | 101.4 / 190.7 | 6.4 (1.53) | 24.9 / 88.0 | 0 |
| 15 | 15.0 | 43.8 | 60.3 | 13.28 | 129.6 / 184.1 | 7.7 (1.85) | 23.4 / 63.0 | 0 |

## Frame stages (ms, p50 / p95; n = frames that ran it)

| Target | detect | dedup | track | view | objects | table_model | discovery | tables | tabletop | plates | record | count |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 26.4 / 33.1 (n 600) | 0 / 0.1 (n 600) | 2.4 / 5 (n 600) | 14.3 / 17.3 (n 60) | 28.6 / 32.3 (n 12) | - | 0 / 0 (n 600) | 0.1 / 0.2 (n 600) | 1.8 / 10 (n 12) | 78.9 / 86.4 (n 30) | 0 / 0 (n 600) | 0.1 / 0.2 (n 600) |
| 15 | 23.4 / 27.6 (n 600) | 0 / 0.2 (n 600) | 3 / 7.3 (n 600) | 14.7 / 17.2 (n 60) | 20.5 / 27 (n 12) | - | 0 / 0 (n 600) | 0.2 / 0.5 (n 600) | 1.9 / 3.7 (n 12) | 63.1 / 69.7 (n 30) | 0 / 0 (n 600) | 0.1 / 0.3 (n 600) |

## Live picture stages (ms, p50 / p95; n = frames that ran it)

| Target | render.privacy | render.draw | render.resize | render.encode |
|---|---|---|---|---|
| 10 | 43 / 60.1 (n 596) | 23 / 28.6 (n 596) | 0 / 0 (n 596) | 1.8 / 2.3 (n 596) |
| 15 | 47.2 / 59.7 (n 600) | 23.5 / 31.3 (n 600) | 0 / 0 (n 600) | 1.9 / 2.4 (n 600) |

## Camera reading

| Target | Camera frames/s | Read (decode) ms p50 / p95 |
|---|---|---|
| 10 | 23.98 | 4.3 / 7.0 |
| 15 | 23.92 | 4.7 / 6.7 |
