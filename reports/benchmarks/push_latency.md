# Live push measurement (Module 3.6)

3 clients on `/ws/live` for 60 s, from 2026-12-09 14:53 UTC.

| Client | Snapshot / updates / heartbeats | Gap p50 / max (ms) | Send→receive p50 / p95 (ms) | Frame→send p50 / p95 (ms) | Agrees with REST | Error |
|---|---|---|---|---|---|---|
| 1 | 1 / 13 / 5 | 3469.0 / 5156.0 | 0.0 / 200.2 | 228.1 / 458.9 | 5 of 5 heartbeats | - |
| 2 | 1 / 13 / 5 | 3469.0 / 5156.0 | 0.0 / 200.2 | 228.1 / 458.9 | 5 of 5 heartbeats | - |
| 3 | 1 / 13 / 5 | 3469.0 / 5156.0 | 2.7 / 200.2 | 228.1 / 458.9 | 5 of 5 heartbeats | - |

Server: `{"clients": 1, "max_clients": 20, "peak_clients": 4, "connections": 9, "refused": 0, "slow_dropped": 0, "messages": {"snapshot": 9, "update": 67, "heartbeat": 177}, "interval_s": 0.2, "heartbeat_s": 5.0, "closed": false}`
