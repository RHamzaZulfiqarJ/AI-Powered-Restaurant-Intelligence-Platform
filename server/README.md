# Restaurant Server (ASP.NET Core)

The server side of the restaurant system. It receives and stores everything the Python camera pipeline sends, following the [pipeline contract](../docs/pipeline_contract.md), and is where the public API, logins, dashboard, analytics and editor are built (plan §4.3, modules 3.12–3.15).

**Status:** Module 3.11 (receiving and storing). It passes all 14 contract checks and every simulator scenario. What is still to build is listed under [Extending it](#extending-it).

## Running it

Requirements: the .NET 10 SDK (`dotnet --list-sdks`).

```powershell
cd server
# 1. Give the pipeline a key (once; stored in your user profile, never in the repo)
dotnet user-secrets --project RestaurantServer set "Pipelines:restaurant-01:Key" "<a long random string>"
# 2. Run
dotnet run --project RestaurantServer          # http://localhost:5100
```

- **Pipeline side:** put the same key in the pipeline's `.env` as `RAI_SERVER_KEY`. In `config/bridge.json`, set `"enabled": true` and `"server_url": "http://<this machine>:5100"`. Then run `python main.py` as usual.
- **Production:** set the key as an environment variable (`Pipelines__restaurant-01__Key`) and `ASPNETCORE_ENVIRONMENT=Production`. Serve over HTTPS whenever the pipeline runs on another machine.
- **More pipelines:** add one key per pipeline id (`Pipelines:<id>:Key`).

## What it does now (Module 3.11)

| Route | What |
|---|---|
| `POST /pipeline/v1/events` | Stores the pipeline's events (contract §4–§6): key and `pipeline_id` checked; 400 / 401 / 409 / 413; a bad message is rejected alone; append-only messages stored once per id; upserts keep the newest revision; safe against resends and concurrent requests |
| `WebSocket /pipeline/v1/link` | `hello` → `welcome`; close codes 4401 / 4409 / 4410; keeps the latest live state per pipeline; sends commands and returns their results |
| `GET /api/dev/pipelines` | **Development only** (`Server:EnableDevApi`, on in Development): each pipeline, whether it is linked, its live state's age, stored counts |
| `GET /api/dev/pipelines/{id}/live` | The latest live state (the `/ws/live` message of the pipeline) |
| `GET /api/dev/pipelines/{id}/state-changes?limit=` | The latest state changes |
| `POST /api/dev/pipelines/{id}/commands` | Send a command, e.g. `{"name": "reference_picture", "camera_id": "ipcam"}` (contract §8) |

The development routes have no login; module 3.12 replaces them.

**Database:** SQLite at `RestaurantServer/data/restaurant.db` (git-ignored), created on the first start. The tables are:

| Table | Kind | What it holds |
|---|---|---|
| `Cameras` | Upsert | Camera details |
| `Runs` | Upsert | Periods of processing |
| `Sessions` | Upsert | Dining sessions |
| `HourlyMetrics` | Upsert | Per-table hourly figures |
| `LayoutVersions` | Append-only | Table layouts as they came into use |
| `StateChanges` | Append-only | Table state changes |
| `PartySizeChanges` | Append-only | Locked party-size changes |
| `CameraHealth` | Append-only | Camera status every ~10 s |

- **Every row** carries `PipelineId`, `MessageId`, `CameraId` and `ReceivedAt`.
- **Upsert rows** also carry `UpsertKey` and `Revision`.
- **Another database:** set `Database:Provider` and `ConnectionStrings:Restaurant`, and add the EF Core provider package and a case in `Data/ServerDb.cs` (`Database.Configure`). Choosing between SQL Server and PostgreSQL is plan decision D-12.

## Code

| Folder | What |
|---|---|
| `Contract/Messages.cs` | The contract as C# records: event messages (polymorphic on `type`), batches, link messages; JSON settings (snake_case, unknown fields ignored) |
| `Ingest/` | Key check (`PipelineKeys`), the events route, storage rules (`EventIngestor`) |
| `Link/` | The WebSocket route; `LinkRegistry` (links, live state, commands) |
| `Data/ServerDb.cs` | EF Core entities, unique indexes, provider choice |
| `Dev/DevApi.cs` | Development routes |

## Testing

```powershell
cd server
dotnet test                                   # 26 tests: contract examples, storage rules, link
cd ..
# against the running server, with the Python tools (contract §13):
$env:RAI_SERVER_KEY = "<the key>"
& $py scripts/contract/check_contract.py --server http://localhost:5100 --pipeline-id restaurant-01
& $py scripts/contract/simulate_pipeline.py --server http://localhost:5100 --pipeline-id restaurant-01 --speed 10
# everything above, automatically (starts the server per test; needs the .NET SDK):
& $py -m pytest -m integration tests/integration/test_aspnet_server.py
```

## Extending it

What modules 3.12–3.15 add:

| Module | What to build |
|---|---|
| **3.12** | Login and roles (ASP.NET Core Identity or JWT); the public REST API (the pipeline's local API, `docs/openapi.json`, is the reference); SignalR to push the live state to browsers (`LinkRegistry.SetLive` is the place to publish from); the MJPEG video passed on behind the login (e.g. YARP) |
| **3.13** | The dashboard |
| **3.14** | Analytics and alerts from the stored tables (alert when a pipeline's link is lost: no live message for 15 s) |
| **3.15** | The layout editor: it sends `set_layout_override` (see the dev route) |

**Before production:**
- **Schema changes:** switch from `EnsureCreated` to EF Core migrations (`dotnet ef migrations add Initial`) before the schema changes.
- **HTTPS:** serve over HTTPS.
- **Development routes:** keep them off (`Server:EnableDevApi` false).
