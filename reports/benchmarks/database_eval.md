# History database on the stock clips (Module 3.1)

Timers x 0.1; restart after an outage of 60 s.

| Clip | Events | Timelines = live | Replay adds | Consistency | Resume: unobserved (s) | Crash: abandoned / consistency | Handover p50 (us) | Write p50 / max (ms) |
|---|---|---|---|---|---|---|---|---|
| mixkit_4385-1080 | 9 | True | 0 | ok, 0 warnings | {'BAR': 60.3, 'T1': 60.3, 'T2': 60.3, 'T3': 60.3, 'T4': 60.3} (ok, 0 warnings) | 2 / ok, 1 warnings | 1.9 | 0.06 / 1.029 |
| mixkit_12933-720 | 2 | True | 0 | ok, 0 warnings | {'T1': 60.3} (ok, 0 warnings) | 1 / ok, 1 warnings | 2.05 | 0.062 / 0.468 |

## Load: 20 tables, 2 h, 1 observation/s (synthetic)

- 144000 observations, 202 events, rows {'occupancy_events': 108, 'count_events': 68, 'occupancy_sessions': 42}, 26 completed sessions, database 168.0 kB
- handover p50 2.8 us (max 226.0 us); writer {'writes': 447, 'failures': 0, 'job_ms_p50': 0.301, 'job_ms_p99': 76.44, 'job_ms_max': 155.09}
- hourly metrics 0.004 s; consistency checks 0.002 s: ok, 0 warnings

## mixkit_4385-1080: sessions

- resume: [{'table': 'T2', 'start_s': 3.0, 'status': 'open', 'unobserved_s': 60.3}, {'table': 'T3', 'start_s': 3.33, 'status': 'open', 'unobserved_s': 60.3}, {'table': 'BAR', 'start_s': 71.67, 'status': 'open', 'unobserved_s': 0.0}, {'table': 'T4', 'start_s': 72.33, 'status': 'open', 'unobserved_s': 0.0}]
- crash: [{'table': 'T2', 'start_s': 3.0, 'status': 'abandoned', 'unobserved_s': 0.0}, {'table': 'T3', 'start_s': 3.33, 'status': 'abandoned', 'unobserved_s': 0.0}, {'table': 'T3', 'start_s': 67.33, 'status': 'open', 'unobserved_s': 0.0}, {'table': 'BAR', 'start_s': 71.67, 'status': 'open', 'unobserved_s': 0.0}, {'table': 'T4', 'start_s': 72.33, 'status': 'open', 'unobserved_s': 0.0}]
  - warning: cam01: run run1 stopped without ending (last seen 2026-12-07T12:00:07.000000+00:00); its open time after that counts as unobserved

## mixkit_12933-720: sessions

- resume: [{'table': 'T1', 'start_s': 3.0, 'status': 'open', 'unobserved_s': 60.3}]
- crash: [{'table': 'T1', 'start_s': 3.0, 'status': 'abandoned', 'unobserved_s': 0.0}, {'table': 'T1', 'start_s': 65.34, 'status': 'open', 'unobserved_s': 0.0}]
  - warning: stock_12933: run run1 stopped without ending (last seen 2026-12-07T12:00:05.005000+00:00); its open time after that counts as unobserved
