# Restaurant Server (ASP.NET Core)

The server side of the restaurant system. It receives and stores everything the Python camera pipeline sends, following the [pipeline contract](../docs/pipeline_contract.md), and is where the public API, logins, dashboard, analytics and editor are built (plan §4.3, modules 3.12–3.15).

**Status:**

- **Module 3.11:** receiving and storing.
- **Module 3.12:** logins, the public API, live updates to browsers, video behind the login.
- **Module 3.13:** the dashboard at `http://localhost:5100/`.
- **Module 3.14:** analytics and alerts.
- **Module 3.15:** the layout editor and the Settings page.
- **3.15b:** MVC structure (controllers, Razor views, clean addresses), SQL Server through EF Core migrations, and a Tailwind CSS theme in light and dark.
- **3.17:** a minimal Live page in plain words, a network camera's address changed from the browser, and a neutral look in the manner of shadcn/ui (Geist typeface; Light / Dark / System).

It passes all 14 contract checks and every simulator scenario. What is still to build is listed under [Extending it](#extending-it).

## Running it

Requirements:
- the .NET 10 SDK (`dotnet --list-sdks`);
- SQL Server. **LocalDB** comes with Visual Studio and SQL Server Express. Check it with `sqllocaldb info MSSQLLocalDB`.

```powershell
cd server
# 1. Secrets (once; stored in your user profile, never in the repo)
dotnet user-secrets --project RestaurantServer set "Pipelines:restaurant-01:Key" "<a long random string>"
dotnet user-secrets --project RestaurantServer set "Bootstrap:AdminUser" "admin"
dotnet user-secrets --project RestaurantServer set "Bootstrap:AdminPassword" "<10+ characters: upper, lower, digit, symbol>"
# 2. Where the pipeline's video is (its local API, main.py)
dotnet user-secrets --project RestaurantServer set "Pipelines:restaurant-01:VideoUrl" "http://localhost:8000"
# 3. Run
dotnet run --project RestaurantServer          # http://localhost:5100
```

- **Pipeline side:** put the same key in the pipeline's `.env` as `RAI_SERVER_KEY`. In `config/bridge.json`, set `"enabled": true` and `"server_url": "http://<this machine>:5100"`. Then run `python main.py` as usual.
- **Production:** set the key as an environment variable (`Pipelines__restaurant-01__Key`) and `ASPNETCORE_ENVIRONMENT=Production`. Serve over HTTPS whenever the pipeline runs on another machine.
- **More pipelines:** add one key per pipeline id (`Pipelines:<id>:Key`).
- **The first admin:** created on the first start from `Bootstrap:AdminUser` / `Bootstrap:AdminPassword`, while there is no user yet. Other users are created by an admin (`POST /api/v1/users`).
- **The database** is `RestaurantMonitor` on `(localdb)\MSSQLLocalDB`. It is created on the first start, and later versions upgrade it with EF Core migrations (`RestaurantServer/Data/Migrations`).
  - **In SSMS:** connect to the server name `(localdb)\MSSQLLocalDB` with Windows authentication, then open *Databases → RestaurantMonitor*.
  - **Another SQL Server:** set `ConnectionStrings:Restaurant`, for example as a user secret or the environment variable `ConnectionStrings__Restaurant`.
- **Moving from the SQLite database of 3.11–3.15:** stop the old server, then copy its data once, before the first start:
  ```powershell
  dotnet run --project RestaurantServer -- import-sqlite RestaurantServer/App_Data/restaurant.db
  ```
  - It copies every table (users and their passwords included), keeps the row ids, and compares the row counts.
  - It only fills an empty database and never changes the SQLite file.
- **Styles:** `wwwroot/css/app.css` is built with Tailwind CSS from `server/tailwind/app.css`. After changing a view, a page script or the styles, run `npm install` once in `server/tailwind`, then `npm run build` (or `npm run watch` while working). The built file is committed: the server needs no Node.js and loads nothing from the internet.

## The dashboard (Module 3.13)

Open `http://localhost:5100/` and sign in. The page shows:

| Part | What |
|---|---|
| Alerts | In plain words, with "Got it" for admins and managers |
| Four figures | People now, free tables, tables in use (of all), how full (people per seat) |
| Camera view | Camera tabs (with more than one camera), the live video (faces blurred) and a **table map** drawn over the camera picture, coloured by state |
| Tables | Each table's state with colour, icon and word, the number of guests, and for how long (since they sat down while in use); the times tick every second |
| Camera address | Admins and managers: change a network camera's IP or full address. The pipeline tries it first (one frame within 10 s); nothing changes if there is no picture ("Save without testing" is offered). The full address, which may hold a password, stays in the pipeline's `.env` |

Camera health (processing rate, delay, last update) is on **Settings → Cameras**, folded under Details; figures over time are on **Analytics** (Period: Today). The header has a theme menu (Light, Dark, System: the computer's setting; remembered per browser, applied before the page is drawn) and an account menu (who is signed in, Sign out).

How it gets its data:
- **Live updates:** the page receives them through SignalR as they happen. While that connection is down it asks every 5 s, and it reconnects by itself.
- **Self-contained:** the page loads nothing from the internet. The SignalR client (`wwwroot/lib/signalr/`) and the Geist fonts (`wwwroot/lib/geist/`, SIL Open Font License) are local files, with their versions and checksums.
- **Strict policy:** only this server's scripts, styles and connections are allowed.

The pages are Razor views (`RestaurantServer/Views`) in one shared layout, with plain JavaScript in `wwwroot/js` and the Tailwind-built stylesheet `wwwroot/css/app.css`.
- **Theme:** light or dark follows the system. The ◐ button in the header switches between system, light and dark, and the browser remembers the choice.

## Analytics and alerts (Module 3.14)

**Analytics** at `http://localhost:5100/analytics` ("Analytics" in every page's header), from `GET /api/v1/analytics/summary?from=&to=&camera_id=&pipeline_id=` (signed in; your branches' cameras; the last 7 days by default, at most a year):

| Figure | How it is worked out |
|---|---|
| Meals, average and median stay | Completed sessions that started in the period; short stops and abandoned sessions are counted but left out |
| Stay by party size | The same, grouped by the largest party seen (1, 2, 3, 4, 5+) |
| Table turnover | Meals per table-hour the camera saw (3600 s minus unobserved seconds, summed over tables and hours) |
| Table use | In-use seconds ÷ seen seconds |
| Seat use | Guest-seconds ÷ (seats × seen seconds); seats from the newest layout that has the table |
| Cleaning wait | Delay of sessions that needed cleaning: average and 90th percentile |
| Heatmap | Table use per weekday × hour in the camera's time zone |
| Party size and table size | How often half the seats or more stayed empty; empty seats per meal; party/table pairs |

**Alerts**, checked every 10 s from the live states and links, shown at the top of the dashboard as they happen (SignalR `alert`) and listed on the analytics page:

| Alert | Raised when (section `Alerts` in appsettings.json) | Level |
|---|---|---|
| `link_lost` | Nothing from a pipeline for `LinkLostSeconds` (15) | critical |
| `camera_offline` | A camera not connected for `CameraOfflineSeconds` (60) | critical |
| `needs_cleaning` | A table waits for cleaning longer than `NeedsCleaningMinutes` (10) | warning |
| `long_occupancy` | A session lasts longer than `LongOccupancyMinutes` (120) | warning |
| `over_capacity` | More people than seats for `OverCapacityMinutes` (2) | warning |

- An alert **clears itself** when its condition ends. While a pipeline's link is lost, its camera and table alerts stay as they were, because its last state is out of date, not resolved.
- `GET /api/v1/alerts?active=true|false&limit=`: active alerts, or the history (newest first).
- `POST /api/v1/alerts/{id}/acknowledge`: admins, and managers of the camera's branch. Acknowledging records who has seen the alert; the alert stays until its condition ends.

## Layout editor and Settings (Module 3.15)

Every page has the same links at the top: **Live** (`/`), **Analytics** (`/analytics`), **Layout** (`/layout`) and **Settings** (`/settings`). The addresses of 3.13–3.15 (`/analytics.html`, `/editor.html`, `/settings.html`, `/login.html`) redirect to these.

**Layout editor** (`/layout`): correct or replace the tables found automatically. You see the camera picture (faces blurred) with the tables, seats and zones over it.

| Action | How |
|---|---|
| Select | Click a table; click again for one of its seats; or choose it in the list on the right |
| Move, reshape | Drag the shape; drag a corner; drag a ＋ to add a corner; Delete removes a corner or the selection; arrow keys nudge (Shift: 10×) |
| Add | **+ Table** or **+ Zone**, then drag on the picture. A new table gets 4 seats; change the number in the panel |
| Settings of the selection | Right panel: ID, name, group, capacity, number of seats, seat type, zone kind |
| Undo / redo | ↶ ↷ (Ctrl+Z, Ctrl+Y) |
| Compare | "Show automatic layout" outlines the tables found automatically |
| Save | Ctrl+S or **Save**: the pipeline checks the layout and uses it at once. The page waits until the live state reports it ("in use ✓") |
| More | New camera picture · Back to the automatic layout · Re-detect tables (each asks once more, in place) |

- **Checked before sending:** the page uses the same rules as the pipeline (IDs, at least 3 corners, inside the picture, no crossing edges, at least 1 seat, seats not overlapping, no repeated IDs). Save stays off while there is a problem, and each problem is listed next to its item. The pipeline checks again; a refusal shows its reason.
- **Who may change it:** admins, and managers of the camera's branch. Others see the layout read-only.
- **Change history:** every command sent to a pipeline is recorded (table `CommandLog`: who, when, result). The editor lists the layout changes.
- `GET /api/v1/cameras/{id}/layout`: the full layout in use (seats and zones included), the newest automatic layout, whether you may edit, and the recent changes. "In use" follows the live state: a layout used again (for example back to automatic) is not sent again by the pipeline, so the newest stored version is not always the one in use.

**Settings** (`/settings`):
- **Alerts:** every alert can be switched on or off, and each threshold changed. A changed value shows its default (click to return to it).
- **Saving:** edits collect in a bar at the bottom ("3 unsaved changes · Discard · Save"). They apply at once, without a restart.
- **Defaults:** only values that differ from `appsettings.json` are stored (table `Settings`), so a changed default there still applies. "Reset all to defaults" removes them.
- **Users (admins):** list, add, remove. This was a panel on the dashboard before.
- **API:**
  - `GET /api/v1/settings/alerts`: values, defaults, and how to show each setting (signed in);
  - `PUT` a few values (admin): checked per field, 422 with the reason for each;
  - `DELETE` for the defaults.
  The page draws itself from that list, so a setting added on the server appears without page changes.

**Database changes:** new versions bring EF Core migrations, which the server applies on start. The data is kept.

## What it does now (Module 3.11)

| Route | What |
|---|---|
| `POST /pipeline/v1/events` | Stores the pipeline's events (contract §4–§6): key and `pipeline_id` checked; 400 / 401 / 409 / 413; a bad message is rejected alone; append-only messages stored once per id; upserts keep the newest revision; safe against resends and concurrent requests |
| `WebSocket /pipeline/v1/link` | `hello` → `welcome`; close codes 4401 / 4409 / 4410; keeps the latest live state per pipeline; sends commands and returns their results |
| `GET /api/dev/pipelines` | **Development only** (`Server:EnableDevApi`, on in Development): each pipeline, whether it is linked, its live state's age, stored counts |
| `GET /api/dev/pipelines/{id}/live` | The latest live state (the `/ws/live` message of the pipeline) |
| `GET /api/dev/pipelines/{id}/state-changes?limit=` | The latest state changes |
| `POST /api/dev/pipelines/{id}/commands` | Send a command, e.g. `{"name": "reference_picture", "camera_id": "ipcam"}` (contract §8) |

The development routes have no login, and are on only in Development.

## The public API (Module 3.12)

**Signing in.** `POST /api/v1/auth/login` with `{"user_name", "password"}` sets a secure cookie (HttpOnly, SameSite=Strict, 12 h, sliding). The dashboard served by this server then simply calls the routes below.

- `POST /api/v1/auth/logout` ends the session; `GET /api/v1/auth/me` shows the user, roles and branches.
- After 5 wrong passwords the account is locked for 5 minutes.

**Roles and branches:**

| Role | May |
|---|---|
| `admin` | Everything, for every branch; manage users |
| `manager` | Read its branches; send commands to their cameras; see pipeline status |
| `viewer` | Read its branches |

- A user is given branch ids (`"*"` = all). Cameras belong to the branch their pipeline reports (`branch_id` in `config/cameras.json`).
- A camera of another branch answers 404, as if it did not exist.

**Routes** (all need a signed-in user; JSON in snake_case; errors as `{"error": {"code", "message"}}`):

| Method | Path | Returns |
|---|---|---|
| GET | `/api/v1/cameras`, `/api/v1/cameras/{camera_id}` | Cameras of your branches: name, branch, pipeline connected, camera status, time of the last live state |
| GET | `/api/v1/live?camera_id=` | The live state of your cameras (the pipeline's `/ws/live` content per camera: people, capacity %, tables with state, timers, party) and totals |
| GET | `/api/v1/tables?camera_id=` | Each camera's current table layout: tables with capacity, seats and polygon |
| GET | `/api/v1/history/sessions?status=` | Sessions that started in the range |
| GET | `/api/v1/history/state-changes?shown_only=` | State changes (default: shown changes only) |
| GET | `/api/v1/history/party-sizes` | Locked party-size changes |
| GET | `/api/v1/history/hourly` | Per table and UTC hour: in-use time, sessions, guest time, seat use |
| GET | `/api/v1/pipelines` | (admin, manager) Pipelines: connected, software version, age of the last live state |
| POST | `/api/v1/cameras/{camera_id}/commands` | (admin, manager of the branch) `{"name": "reset_auto_layout" \| "set_layout_override" \| ..., "args": {...}}` → the pipeline's result (contract §8) |
| GET/POST/DELETE | `/api/v1/users`, `/api/v1/users/{user_name}` | (admin) List, create (`user_name`, `password` ≥ 10 characters, `role`, `branches`), delete |
| GET | `/video/{camera_id}`, `/video/{camera_id}/snapshot.jpg` | The pipeline's MJPEG (faces blurred) and a snapshot, passed on behind the login; your cookie is not passed on |

- **History filters:** `camera_id`, `table_id`, `pipeline_id`, `from` (inclusive), `to` (exclusive, ISO 8601 with a time zone) and `limit` (default 500, at most 5000). Results come oldest first, as `{count, limit, truncated, items}`.
- **Same camera id in several pipelines:** add `?pipeline_id=`.

**Live updates in the browser:** SignalR hub `/hubs/live` (signed in), with two messages:

| Message | Content |
|---|---|
| `live` | `{pipeline_id, received_at, camera}`: a camera's new live state, the moment it arrives, only for your branches |
| `pipeline` | `{pipeline_id, linked, at}`: a pipeline connected, or its link ended (the basis of the 3.14 "link lost" alert) |

In JavaScript, with the `@microsoft/signalr` client:

```js
const hub = new signalR.HubConnectionBuilder().withUrl("/hubs/live").withAutomaticReconnect().build();
hub.on("live", m => render(m.camera));     // the session cookie is sent automatically
await hub.start();
```

**OpenAPI** (Development): `/openapi/v1.json`.

**Database:** SQL Server (`RestaurantMonitor` on LocalDB by default). It is created and upgraded by the migrations in `Data/Migrations`. The tables are:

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
| `Alerts` | Server's own | Alerts raised, cleared and acknowledged (3.14) |
| `CommandLog` | Server's own | Commands sent to pipelines: who, when, result (3.15) |
| `Settings` | Server's own | Settings changed in the browser, only the values that differ from appsettings.json (3.15) |

- **Every row** carries `PipelineId`, `MessageId`, `CameraId` and `ReceivedAt`.
- **Upsert rows** also carry `UpsertKey` and `Revision`.
- **Ids** (pipeline, camera, table, message, run, layout hash, branch) are stored in 128-character columns. A message with a longer id is refused with a reason; the rest of its batch is stored.
- **Schema change:** after changing `Data/ServerDb.cs`, run `dotnet dotnet-ef migrations add <Name> --project RestaurantServer --output-dir Data/Migrations` in `server/`. The tool is listed in `dotnet-tools.json`; run `dotnet tool restore` once.

## Code (MVC)

| Folder | What |
|---|---|
| `Controllers/` | Pages: `HomeController` (`/`), `AnalyticsController` (`/analytics`), `LayoutController` (`/layout`), `SettingsController` (`/settings`); `AccountController` (sign-in and sign-out forms); `VideoController` (video proxy, YARP); old addresses (`LegacyController`); `DevController` (development routes, off unless `Server:EnableDevApi`) |
| `Controllers/Api/` | The JSON API `/api/v1`: `AuthController` and `UsersController`, `CamerasController` (cameras, health, layout, commands), `LiveController` (live, tables, pipelines), `HistoryController`, `AlertsController`, `AnalyticsApiController`, `SettingsApiController` |
| `Controllers/Pipeline/` | The contract: `EventsController` (`POST /pipeline/v1/events`) and `LinkController` (the `/pipeline/v1/link` WebSocket) |
| `Views/` | Razor views: `Shared/_Layout.cshtml` (header, page links, theme, sign-out) and one view per page; `Account/Login.cshtml` |
| `Models/` | Request bodies of the API, the sign-in view model |
| `Services/` | The logic: `EventIngestor`, `PipelineKeys`, `LinkRegistry`, `LiveBroadcaster`, `AlertMonitor`, `AlertSettings`, `AnalyticsCalculator` (pure, for tests), `LayoutQueries`, `Access` (camera → branch, the access rules), `Auth` (Identity, the cookie, roles, the first admin), `ApiResults` (error format, history filters) |
| `Hubs/` | `LiveHub` (SignalR `/hubs/live`) |
| `Contract/Messages.cs` | The contract as C# records (polymorphic on `type`), JSON settings (snake_case, unknown fields ignored) |
| `Data/` | `ServerDb.cs` (EF Core entities and indexes, SQL Server), `Migrations/`, `SqliteImport.cs` (the one-time copy) |
| `wwwroot/` | `css/app.css` (built), `js/` (one script per page; `common.js` shared, `theme.js` light/dark, `layout-model.js` the editor's rules), `lib/signalr` |
| `../tailwind/` | The Tailwind source `app.css` and its build tools (`npm run build`) |

## Testing

```powershell
cd server
dotnet test                                   # 92 tests: contract, storage, link, login, API, hub, video, pages, alerts, analytics, editor, settings, import
# the tests use throwaway databases on LocalDB (RAI_TEST_SQLSERVER names another server)
cd ..
# against the running server, with the Python tools (contract §13):
$env:RAI_SERVER_KEY = "<the key>"
& $py scripts/contract/check_contract.py --server http://localhost:5100 --pipeline-id restaurant-01
& $py scripts/contract/simulate_pipeline.py --server http://localhost:5100 --pipeline-id restaurant-01 --speed 10
# everything above, automatically (starts the server per test; needs the .NET SDK):
& $py -m pytest -m integration tests/integration/test_aspnet_server.py tests/integration/test_dashboard.py tests/integration/test_alerts_analytics.py tests/integration/test_editor_settings.py
```

## Extending it

What modules 3.12–3.15 add:

| Module | What to build |
|---|---|
| **3.12** | Done: login, roles, branches, public API, SignalR, video |
| **3.13** | Done: the dashboard |
| **3.14** | Analytics and alerts from the stored tables (alert when a pipeline's link is lost: no live message for 15 s) |
| **3.15** | The layout editor: it sends `set_layout_override` (see the dev route) |

**Before production:**
- **Schema changes:** switch from `EnsureCreated` to EF Core migrations (`dotnet ef migrations add Initial`) before the schema changes.
- **HTTPS:** serve over HTTPS. The login cookie is then marked Secure automatically.
- **Video address:** the pipeline's local API (port 8000) has no login, so let only this server reach it (firewall).
- **Development routes:** keep them off (`Server:EnableDevApi` false).
