# Phase 3 Report — Backend, Server, Dashboard and Integration

| | |
|---|---|
| **Phase** | 3 (Modules 3.1–3.16, with 3.15b) |
| **Period** | 2026-12-07 to 2026-12-11 |
| **Status** | Completed: Modules 3.1–3.16 approved (3.16 on 2026-12-11); the GPU benchmark and the demonstration recording are yours |
| **Footage** | Public stock clips and your webcam and phone camera; no restaurant CCTV (decision 2026-12-04) |

---

## A. Completed work

### What the system now does

- **A service per camera** (3.2) with a local API (3.3): live video with faces blurred (3.4), live state pushed (3.6), history in its own database (3.1).
- **Tables found automatically** (3.5), with no drawing; correctable in the layout editor (3.15).
- **A versioned contract** (3.7) between the Python pipeline and the server, with a simulator, a checker and a reference server (3.8).
- **The bridge** (3.9): every history change in an outbox, sent at least once, never lost, never doubled. Commands from the server reach the cameras (3.10).
- **The ASP.NET Core server** (3.11–3.15b), in MVC on SQL Server:
  - stores everything and manages sign-in, roles and branches (3.12);
  - serves the public API, SignalR live updates and the video behind the sign-in (3.12);
  - pages: the dashboard (3.13), analytics and alerts (3.14), the layout editor and settings (3.15), in a Tailwind theme with light and dark (3.15b).
- **Integration** (3.16):
  - outages drilled with an exact comparison of server and pipeline;
  - a permanent comparison tool;
  - auto-start of both services;
  - a whole-system benchmark, the demonstration, and the final documents.

### Modules

| Module | Result | Report |
|---|---|---|
| 3.1 Database layer | SQLite history: events, sessions, hourly figures, runs; restart verified live | [3.1](../module_reports/3.1_database.md) |
| 3.2 Runtime service | One service per camera, health, memory trend; soak failed marginally on native memory (no Python or GPU leak) | [3.2](../module_reports/3.2_runtime_service.md) |
| 3.3 Local API (FastAPI) | Live and history routes; camera sources selectable | [3.3](../module_reports/3.3_fastapi_backend.md) |
| 3.4 Live video | 3 FPS to 3 viewers, frame age 0.1–0.3 s, faces blurred | [3.4](../module_reports/3.4_live_video.md) |
| 3.5 Automatic table layout | Table states 98.5 % in agreement with hand-drawn layouts (clip 4385) | [3.5](../module_reports/3.5_auto_layout.md) |
| 3.6 Live push | WebSocket, full state on change, state 0.2–0.5 s old when sent | [3.6](../module_reports/3.6_live_push.md) |
| 3.7 Pipeline contract | Schemas generated from the code; real history converted and valid | [3.7](../module_reports/3.7_pipeline_contract.md) |
| 3.8 Simulator and contract kit | 6 scenarios, 14 checks; finds all 8 planted faults | [3.8](../module_reports/3.8_contract_kit.md) |
| 3.9 Pipeline bridge | Change log by triggers; resumes from the confirmed position; live link | [3.9](../module_reports/3.9_pipeline_bridge.md) |
| 3.10 Command channel | All contract commands on running cameras | [3.10](../module_reports/3.10_command_channel.md) |
| 3.11 Server ingest | All 14 contract checks and every simulator scenario with an exact database match | [3.11](../module_reports/3.11_server_ingest.md) |
| 3.12 Public API, sign-in, live hub, video | Roles and branches; real pipeline end to end | [3.12](../module_reports/3.12_public_api.md) |
| 3.13 Dashboard | Live with your phone camera | [3.13](../module_reports/3.13_dashboard.md) |
| 3.14 Analytics and alerts | Figures match hand-calculated values; alerts raised and cleared in a real outage | [3.14](../module_reports/3.14_analytics_alerts.md) |
| 3.15 Layout editor and settings | A table moved through the server changes the real pipeline's live output | [3.15](../module_reports/3.15_layout_editor_settings.md) |
| 3.15b MVC, SQL Server, theme | Every earlier test unchanged; your data copied exactly | [3.15b](../module_reports/3.15b_mvc_sqlserver_theme.md) |
| 3.16 Integration and demonstration | Five outage drills with exact comparison; two run-revision bugs fixed; auto-start | [3.16](../module_reports/3.16_system_integration.md) |

## B. Testing results

| Level | Result |
|---|---|
| Python unit tests | 714 passed (1 skipped without the Tailwind tools) |
| C# tests (server, on SQL Server LocalDB) | 94 of 94 |
| Integration (real server; real pipeline on CPU with fake detections; headless Edge) | 5 outage drills × 3 runs and 19 other tests, all passed (2026-12-11) |
| Live runs on the GPU (yours) | Stock clips, webcam and phone camera through 3.13; the 3.16 benchmark is pending |
| Static analysis | ruff, mypy --strict: clean; C# warnings as errors |

### Phase 3 completion criteria (plan §10)

| Criterion | Status |
|---|---|
| Pipeline runs as a service | Met (3.2; auto-start 3.16) |
| Video streams | Met (3.4, behind the server's sign-in 3.12) |
| Analytics live and correct | Met (3.6, 3.12, 3.14) |
| History stored in the ASP.NET Core database, nothing lost across outages | Met (3.16 drills: exact comparison) |
| Dashboard complete | Met (3.13–3.15b) |
| Disconnects and restarts of either side handled | Met (3.16) |

## C. Issues and improvements

### Bugs found and fixed (selection)

| Module | What |
|---|---|
| 3.9 | Circular import between the bridge and the API |
| 3.12 | User secrets leaking into tests; weak first-admin password unexplained |
| 3.14 | `link_lost` raised the moment a connection closed (now after the configured silence) |
| 3.15 | The "current layout" was the newest stored, not the one in use; the editor's canvas took 5 s per mouse move |
| 3.15b | Tables copied in the wrong order for foreign keys; a Tailwind class clash broke a form |
| 3.16 | A run's revision could go backwards, or stay equal at its end, so the server kept runs "running" |

### Known limitations

1. **Accuracy is measured on public stock footage only.** See [scenario_matrix.md](../../docs/scenario_matrix.md); the restaurant's CCTV is evaluated at deployment.
2. **Open-vocabulary table detection** (YOLOE, added in 3.5 so that office desks are found) matches fewer tables than COCO alone on the raised restaurant view: 1 of 5 against 3 of 5 (`reports/benchmarks/table_detector_compare.md`). Choose at deployment on the restaurant's own view (`config/auto_layout.json` → `table_detector.enabled`).
3. **Native memory in the 30-minute soak** (3.2) grew slightly more than the criterion; a memory-growth check runs in the service.
4. **LocalDB** is a development database; use SQL Server Express (a Windows service) in a restaurant.
5. **HTTPS** is needed on networks that are not fully trusted.

## D. Status and next steps

With 3.16 approved (2026-12-11), Phase 3 completes the MVP of the plan. Phase 4 (not in the MVP) is listed in the [final report](final.md).
