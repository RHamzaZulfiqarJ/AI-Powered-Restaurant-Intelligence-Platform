# Final Report — AI-Powered Restaurant Intelligence Platform

| | |
|---|---|
| **Scope** | The MVP of the project plan: Phases 1–3, Modules 1.1–3.16 |
| **Date** | 2026-12-11 |
| **Status** | Phases 1–3 completed and approved (3.16 on 2026-12-11); the GPU benchmark and the demonstration recording are yours |
| **Footage** | Public stock clips, your webcam and phone camera. No restaurant CCTV until production (decision 2026-12-04), so every accuracy figure is provisional |

---

## 1. What the system does

From ordinary CCTV, without drawing anything, the system tells a restaurant:
- **which tables are taken**, and their state: empty, occupied, guests away, needs cleaning;
- **how many guests** sit at each table, and how long they stay;
- **what happened over a day or a week:** meals, stay by party size, turnover, table and seat use, cleaning waits, the busiest hours;
- **what needs attention now:** a camera offline, the link to a pipeline lost, a table waiting for cleaning, a very long stay, more people than seats.

Staff see it on a dashboard (computer, tablet, phone), signed in, each user only for their branches. Faces are blurred before any picture leaves the camera computer.

## 2. How it is built

Two services on the restaurant's computer ([architecture.md](../../docs/architecture.md)):

| | Python pipeline | ASP.NET Core server |
|---|---|---|
| Job | Watch the cameras with AI models; keep its own history | Store everything; sign-in; pages, API, alerts, analytics, layout editor |
| Technology | Python 3.12, PyTorch (CUDA), YOLO26 pose and detection, YOLOE-26 (tables), YuNet (faces), ByteTrack, SQLite, FastAPI | .NET 10 (MVC), EF Core, SQL Server (LocalDB in development), Identity, SignalR, YARP, Razor views with Tailwind CSS |
| Between them | A versioned contract: event batches over HTTP, a WebSocket link for live state and commands; nothing lost or doubled across outages ([pipeline_contract.md](../../docs/pipeline_contract.md)) | |

## 3. Results

Measured on public stock footage, on the RTX A2000 Laptop. Sources in the phase reports and [scenario_matrix.md](../../docs/scenario_matrix.md).

| Area | Result | Source |
|---|---|---|
| People detection | Precision 1.00 (upper bound), recall 0.87, F1 0.93 (15 labelled frames, 94 people) | Phase 1 (1.7) |
| People count | MAE 0.07 raw, 0.14 smoothed (14 labelled frames); flicker 15–17× lower | Phase 1 (1.5) |
| Faces removed | At least 98.6 % (an independent checker) | Phase 1 (1.4) |
| Seated guests per table | MAE 0.32, 84 % exact, occupied/empty agreement 90 %; real-time clip 100 % | Phase 2 (2.6) |
| False state changes | 0 per hour at light and moderate noise (synthetic dining) | Phase 2 (2.7) |
| Automatic tables | Table states 98.5 % in agreement with hand-drawn layouts (clip 4385) | 3.5 |
| Detection time | 129–194 ms of GPU per camera-second at 3 FPS | Phase 2 (2.3) |
| Live video | 3 FPS to 3 viewers, frame age 0.1–0.3 s | 3.4 |
| Live state to browsers | 0.2–0.5 s old when sent | 3.6 |
| Nothing lost across outages | Server down, killed, network cut, pipeline down, camera stopped: server and pipeline match exactly | 3.16 |
| Analytics | Every figure equal to a hand-calculated answer | 3.14 |
| Whole system on the GPU | Pending: your 15-minute run (`scripts/measure/benchmark_system.py`) | 3.16 |

Tests (2026-12-11): Python 714 unit tests; C# 94; integration: 5 outage drills × 3 runs and 19 other tests, all passed.

## 4. Plan criteria

| Phase | Criteria | Status |
|---|---|---|
| 1 Detection and counting | Pipeline, models, counting, evaluation | Met on public footage ([phase1_report.md](phase1_report.md)) |
| 2 Tables and occupancy | Tables, seats, states, timers, sessions | Met, except accuracy on real restaurant footage (none available) ([phase2_report.md](phase2_report.md)) |
| 3 Backend, server, dashboard | Service, video, live analytics, nothing lost, dashboard, outages handled | Met ([phase3_report.md](phase3_report.md)) |

## 5. Known limitations

1. **No restaurant CCTV yet.** All accuracy figures come from five public clips and live tests with your cameras. The first weeks in a restaurant should be checked against the automatic consistency checks and a few hours of manual review ([dataset.md](../../docs/dataset.md)).
2. **Scenarios not covered:** poor lighting (S-10) and tables pushed together (S-17; the layout's `group` field exists, no merged-session logic). Several metrics of the plan have no ground truth on the stock clips (identity switches, wrong-table rate) ([scenario_matrix.md](../../docs/scenario_matrix.md)).
3. **Open-vocabulary table detection** finds desks and counters but matches fewer tables than COCO alone on the raised restaurant view; decide per installation.
4. **Native memory** grew slightly more than the 30-minute soak allowed (3.2); a memory-growth check runs in the service.
5. **Production set-up:** SQL Server Express instead of LocalDB; HTTPS on networks that are not trusted.
6. **Report wording to tidy** (no effect on the system): a few older headline figures were superseded by later re-runs; the newer figures are in the benchmarks (3.5 headline vs `auto_layout_eval.md`; the 1.5 duplicate rule retired by 2.2; synthetic figures listed with footage figures in the Phase 2 table).

## 6. Future improvements (Phase 4 and recommended)

| Improvement | Why |
|---|---|
| Evaluate on the restaurant's own cameras; tune timers and thresholds there | Turns the provisional figures into real ones |
| Joined tables (S-17) | Large parties on pushed-together tables count as one session |
| Several cameras seeing the same tables (MR-13) | Fewer blind spots; one table, one state |
| Several branches on one server, video across sites (WebRTC or a relay) | Chains |
| Docker image for the pipeline; ONNX/TensorRT | Easier installation; more cameras per GPU |
| Link to reservations (MR-20) | Expected arrivals against free tables |
| Notifications outside the browser (e-mail, phone) | Alerts reach staff away from the screen |

## 7. Deliverables

| What | Where |
|---|---|
| The Python pipeline | `src/restaurant_ai/`, `main.py`, `config/` |
| The server | `server/RestaurantServer/` (MVC), tests in `server/RestaurantServer.Tests/` |
| The contract | `docs/pipeline_contract.md`, `contracts/v1/` |
| Documentation | `docs/`: architecture, installation, AI pipeline, dataset, scenario matrix, server API, local API, databases, demonstration, plan |
| Reports | `reports/module_reports/` (every module), `reports/phase_reports/` (Phases 1–3, this report), `reports/benchmarks/` |
| Operations | `scripts/service/` (auto-start, status), `scripts/integration/compare_history.py`, `scripts/measure/benchmark_system.py`, `scripts/demo/run_demo.ps1` |
| Tests | `tests/` (Python unit and integration), `server/RestaurantServer.Tests/` |
