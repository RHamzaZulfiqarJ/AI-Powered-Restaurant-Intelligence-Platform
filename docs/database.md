# History Database (Module 3.1)

> This is the **pipeline's** own history (SQLite). The **server's** database (SQL Server) is described [below](#the-servers-database-sql-server).

SQLite file, one per site (`--db`, default `<out-dir>/history.sqlite` for CLI runs). Code: `src/restaurant_ai/database/`. Only `Repository` contains SQL, so the store can later move to PostgreSQL / SQL Server without changes to the CV pipeline.

## Conventions

| Topic | Rule |
|---|---|
| Journal | WAL: the API can read while the pipeline writes; a crash loses at most the transaction in progress |
| Time | Fixed-width UTC ISO text (`2026-12-07T18:00:00.000000+00:00`): text order is time order. Naive datetimes are refused. Display converts to the venue time zone (`config/settings.json`) |
| Schema version | `PRAGMA user_version`; numbered migrations applied on open; a database newer than the code is refused |
| Idempotency | Every event has a natural unique key; inserts ignore existing rows. Replaying events never duplicates them |
| Writes | One background thread (`DatabaseWriter`) owns the connection; the pipeline hands events over in about 2 µs and never waits for the disk |

## Tables

| Table | Key | Content |
|---|---|---|
| `branches` | `id` | Name and time zone (multi-branch ready) |
| `cameras` | `id` | Branch, name, last health status. **No stream URLs or credentials** (those stay in `.env`) |
| `config_versions` | `id`; unique (`camera_id`, `hash`) | Every layout ever used, by content hash, with its JSON |
| `restaurant_tables`, `seats` | (`camera_id`, `id`) | Current tables (`active`), capacity, group; seat polygons |
| `runs` | `id` | Each pipeline process: start, end, heartbeat (`last_seen_at`), `resumed_from` |
| `occupancy_events` | unique (`camera_id`, `table_id`, `ts`, `to_state`, `base`) | State transitions (2.7) with `since`, `base`/`shown` layers, session number, run and layout version |
| `count_events` | unique (`camera_id`, `table_id`, `ts`) | Locked-count changes (2.8) |
| `occupancy_sessions` | unique (`camera_id`, `table_id`, `started_at`) | Dining sessions (2.10): `open` (updated every snapshot), `completed` (final, never reopened), `abandoned` (left open by a run that did not resume) |
| `state_snapshots` | `id` | Restart snapshots (2.10 format); newest 20 per camera kept |
| `camera_health` | (`camera_id`, `ts`) | Status, FPS, latency (written by the runtime service, 3.2) |
| `hourly_metrics` | (`camera_id`, `table_id`, `hour`) | Aggregates per UTC hour (below) |

Alerts (`alerts`) arrive with Module 3.7 as migration 2.

## History across runs

The stored transitions rebuild any table's timeline for any period (`table_timeline`), with these run boundaries:

| Situation | Timeline |
|---|---|
| Before the first run, between runs | **Unobserved** (Unknown), never Empty |
| Fresh run start | Every table Empty (the state machine's initial state) |
| Resumed run | Continues; the outage appears as Unknown from the last observation (2.10) |
| Run that crashed | Ends at its last heartbeat (written with every snapshot, 30 s) |

## Hourly metrics

| Column | Meaning |
|---|---|
| `in_use_seconds` | Occupied or Away (the table is taken) |
| `unobserved_seconds` | Not seen; excluded from utilisation |
| `sessions_started` | Sessions starting in the hour |
| `guest_seconds` | Party size (locked count) × time in use, retrospective: until the guests left, not until the Away grace expired |
| `seat_utilisation` | `guest_seconds / (capacity × observed seconds)` |

`refresh_hourly_metrics` recomputes a period (idempotent). The CLI refreshes the run's hours at the end; the runtime service (3.2) will refresh them hourly.

## Consistency checks (production acceptance, decision 2026-12-07)

`check_consistency(repo, now=…)` needs no ground truth:

| Check | Severity |
|---|---|
| SQLite integrity and foreign keys | error |
| Per run and table: displayed changes and dining-cycle changes form unbroken chains in time order | error |
| Sessions: end after start; away and unobserved within the duration; average ≤ peak; cleared after left; at most one open per table; no overlaps | error |
| Counts never negative | error |
| A run stopped without ending (crash) | warning |
| The running camera has had no heartbeat for 2 minutes | warning |

## Operations

- **Backup:** copy the file while nothing writes, or use `sqlite3 history.sqlite ".backup backup.sqlite"` while running (WAL-safe).
- **Inspect:** any SQLite browser; all times are UTC.
- **Reset a camera's history:** delete the file (CLI runs) — there is no partial reset by design.

## The server's database (SQL Server)

The ASP.NET Core server keeps everything the pipelines send, plus its own data, in SQL Server (LocalDB `RestaurantMonitor` on `(localdb)\MSSQLLocalDB` in development; open it in SSMS). The schema comes from EF Core migrations (`server/RestaurantServer/Data/Migrations`), applied when the server starts. Code: `server/RestaurantServer/Data/ServerDb.cs`.

| Table | Kind | What | Unique key |
|---|---|---|---|
| `Cameras` | Upsert | Camera details (branch, name, time zone, source type) | pipeline + camera |
| `Runs` | Upsert | Periods of processing | pipeline + run |
| `Sessions` | Upsert | Dining sessions (newest revision kept) | pipeline + camera/table/start |
| `HourlyMetrics` | Upsert | Per table and hour: in use, unobserved, guest-seconds | pipeline + camera/table/hour |
| `LayoutVersions` | Append-only | Table layouts as they came into use | pipeline + message id |
| `StateChanges` | Append-only | Table state changes | pipeline + message id |
| `PartySizeChanges` | Append-only | Locked party-size changes | pipeline + message id |
| `CameraHealth` | Append-only | Camera status every few seconds | pipeline + message id |
| `Alerts` | Server's own | Alerts raised, cleared, acknowledged | — |
| `CommandLog` | Server's own | Commands sent to pipelines: who, when, result | — |
| `Settings` | Server's own | Settings changed in the browser (only the differences from appsettings.json) | key |
| `AspNet*` | Identity | Users (password hashes), roles, claims | — |

- **Times** are `datetimeoffset` (UTC). **Ids** (pipeline, camera, table, message, run, layout hash, branch) are 128-character columns; the server refuses a message with a longer id (that message alone, with a reason).
- **Nothing lost or doubled:** unique indexes make a resent message a duplicate; upserts keep the newest revision.
- **Compare with the pipeline:** `python scripts/integration/compare_history.py` (exact match expected; changes not yet confirmed are left out).
- **From the older SQLite server database (3.11–3.15):** `dotnet run --project RestaurantServer -- import-sqlite <file>` copies it once (ids kept, counts compared).
- **Backup:** SSMS → the database → Tasks → Back Up…, or `sqlcmd -S "(localdb)\MSSQLLocalDB" -Q "BACKUP DATABASE RestaurantMonitor TO DISK='C:\backup\RestaurantMonitor.bak'"`.
