# Architecture

The system turns a restaurant's CCTV into live table occupancy and business figures. It has two parts that run as two services on the restaurant's computer: the **Python pipeline**, which watches the cameras with AI models and keeps its own history, and the **ASP.NET Core server**, which stores everything in SQL Server and serves the pages and API to staff (decision "Option B", 2026-12-09). They talk through a versioned contract ([pipeline_contract.md](pipeline_contract.md)), so either side can change without the other.

```
 cameras (RTSP / webcam / file)
        │ frames
        ▼
┌───────────────────────────── Python pipeline (main.py, GPU) ─────────────────────────────┐
│ camera reader → detection (YOLO26 pose) → privacy (faces blurred) → tracking → posture  │
│ → staff filter → seat association → table state machine → locked count → tabletop      │
│ → timers and sessions → history database (SQLite) ──triggers──► outbox                  │
│ automatic table layout (YOLOE-26 open vocabulary)       local API :8000 (FastAPI):       │
│                                                         live state, history, MJPEG video │
│ bridge: outbox → POST /pipeline/v1/events (batches)   live link ⇄ WebSocket /pipeline/v1/link
└──────────────────────────────────────────┬───────────────────────────────────────────────┘
                 events (HTTP), live state and commands (WebSocket), video (proxied)
┌──────────────────────────────────────────▼───────── ASP.NET Core server :5100 ───────────┐
│ Controllers/Pipeline: events (ingest, deduplicate) · link (live state in, commands out)  │
│ Services: ingest, alerts (background), analytics, settings, access by branch            │
│ SQL Server (EF Core migrations): history, alerts, command log, settings, users (Identity)│
│ Controllers/Api: /api/v1 (signed in, by branch) · Hubs: SignalR /hubs/live              │
│ Views (MVC, Razor, Tailwind): Live · Analytics · Layout editor · Settings · Sign-in      │
│ Video: /video/{camera} forwarded to the pipeline (YARP), behind the sign-in              │
└───────────────────────────────────────────────────────────────────────────────────────────┘
                 browsers on the restaurant network (dashboard, phone, tablet)
```

## The two services

| | Python pipeline | ASP.NET Core server |
|---|---|---|
| Job | See: cameras → table states, counts, sessions | Keep and show: storage, sign-in, pages, API, alerts, analytics, layout editor |
| Code | `src/restaurant_ai/`, `main.py` | `server/RestaurantServer/` (MVC) |
| Storage | SQLite `data/db/history.sqlite` (its own history, 365 days) | SQL Server: LocalDB `RestaurantMonitor` (development), any SQL Server in production |
| Runs on | The camera computer, with the GPU | The same computer (or another one on the network) |
| Started by | `main.py`, or the auto-start task (scripts/service) | `dotnet run`, or the auto-start task |
| Works alone? | Yes: it keeps working and storing when the server is down | Yes: shows what it has; pipelines appear when they connect |

## How data moves

| Flow | Path | Guarantee |
|---|---|---|
| **History events** (state changes, party sizes, sessions, hourly figures, layouts, runs, camera health) | Database triggers write every change to the pipeline's **outbox**; the bridge sends batches to `POST /pipeline/v1/events`; the position moves on only after the server's answer | **At least once, never lost**: a crash or outage leaves the position where it was. **Never twice**: every message has a fixed id; the server's unique indexes turn resends into duplicates. Upserts keep the newest revision |
| **Live state** (every camera, about every 0.5 s while it changes) | WebSocket `/pipeline/v1/link` → server → SignalR `/hubs/live` → browsers of the branch | Latest value only; the dashboard polls while the hub is down |
| **Commands** (layout override, re-detect, picture, stop/start camera) | Server → link → pipeline → result back on the link | Checked by the pipeline; recorded on the server (`CommandLog`) |
| **Video** (MJPEG, faces blurred) | Browser → server `/video/{camera}` → pipeline's local API | Behind the sign-in; the user's cookie never reaches the pipeline |

Outages are drilled automatically (`tests/integration/test_system_drills.py`): server down, server killed while receiving, network cut, pipeline down, camera stopped. Each ends with the server's data compared with the pipeline's history (`scripts/integration/compare_history.py`), which must match exactly.

## Security and privacy

- **Faces are blurred** in every picture and video the pipeline produces; footage is never stored by the server.
- **Users** sign in (ASP.NET Core Identity, cookie); roles admin, manager and viewer; every user sees only the cameras of their branches.
- **Pipelines** authenticate with a key per pipeline (`Authorization: Bearer`), kept in user secrets or `.env`, never in the repository.
- **Pages** load nothing from the internet and allow only the server's own scripts and styles (Content-Security-Policy); forms carry anti-forgery tokens.
- **Secrets** (camera URLs, keys, passwords) live in `.env` and the server's user secrets (or `appsettings.Local.json` for an installed server); none are committed.

## Main decisions

| Decision | Choice | Why |
|---|---|---|
| Split of work (Option B, 2026-12-09) | Python only sees; the server owns everything public | Each part in the language and tools it suits; the public side can grow without touching the AI |
| Interface | A versioned contract with JSON schemas generated from the Python models, a simulator and a checker | Both sides tested separately; changes caught by tests |
| Delivery | Outbox with database triggers, ids per message, revisions per record | Nothing lost or doubled across outages |
| Server structure (3.15b) | ASP.NET Core MVC: controllers, Razor views, services | Conventional, easy to extend |
| Server database (3.15b) | SQL Server through EF Core migrations; LocalDB in development | Inspectable in SSMS; upgrades without data loss |
| Pages | Razor views, plain JavaScript, Tailwind CSS built to one file, SVG charts | No runtime dependencies, works offline, fast |
| Tables | Found automatically; the layout editor corrects them | Works in any restaurant without drawing |

More: [ai_pipeline.md](ai_pipeline.md) (each AI stage), [dataset.md](dataset.md), [pipeline_contract.md](pipeline_contract.md), [api.md](api.md) (the pipeline's local API), [server_api.md](server_api.md), [database.md](database.md), [installation.md](installation.md), [scenario_matrix.md](scenario_matrix.md), [PROJECT_PLAN.md](PROJECT_PLAN.md).
