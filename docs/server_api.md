# Server API (ASP.NET Core)

The server's routes, for browsers, scripts and the pipeline. All JSON is snake_case; every error is `{"error": {"code", "message"}}`. Times are ISO 8601 with a time zone. More detail in [server/README.md](../server/README.md); the pipeline side in [pipeline_contract.md](pipeline_contract.md).

## Pages (MVC, signed in)

| Address | Page |
|---|---|
| `/` | Live (3.17: only what a restaurant needs at a glance): alerts, four figures, camera tabs, video, table map, tables with their state and time; **Camera address** for admins and managers |
| `/analytics` | Figures for a period, heatmap, stay by party size, party fit, alerts of the period |
| `/layout` | Layout editor (admin, or manager of the branch; others read only) |
| `/settings` | Cameras and their health (details folded away), alert settings, users (admin) |
| `/account/login`, `/account/logout` | Sign-in and sign-out forms (anti-forgery token) |

Signed out, a page sends you to `/account/login?returnUrl=…`. The old addresses `/index.html`, `/analytics.html`, `/editor.html`, `/settings.html`, `/login.html` move permanently to these.

## JSON API (`/api/v1`, signed in, filtered to your branches)

| Method and route | Who | What |
|---|---|---|
| `POST /api/v1/auth/login` | anyone | `{user_name, password}` → the user (sets the cookie) |
| `POST /api/v1/auth/logout` | anyone | Ends the session |
| `GET /api/v1/auth/me` | signed in | Name, roles, branches |
| `GET/POST /api/v1/users`, `DELETE /api/v1/users/{name}` | admin | List, create (`user_name, password, role, branches`), delete |
| `GET /api/v1/cameras`, `GET /api/v1/cameras/{id}` | signed in | Cameras with link and live status |
| `GET /api/v1/cameras/{id}/health?limit=` | signed in | Camera health reports, newest first |
| `GET /api/v1/cameras/{id}/layout` | signed in | The layout in use (seats, zones), the newest automatic one, may-edit, recent layout changes |
| `POST /api/v1/cameras/{id}/commands` | admin or manager of the branch | `{name, args}`: `set_layout_override`, `clear_layout_override`, `reset_auto_layout`, `reference_picture`, `stop_camera`, `start_camera`; recorded |
| `GET /api/v1/network-cameras` | admin or manager of the branch | The connected pipelines' network cameras, running or not: `pipeline_id, camera_id, name, running, camera_status, address` (`host:port` only), `scheme` (3.17) |
| `PUT /api/v1/network-cameras/{pipeline}/{camera}` | admin or manager of the branch | `{address, test?, start?}`: an IP (`192.168.1.40`, `:port` optional; the rest of the address is kept) or a full `rtsp://` / `http://` address. The pipeline tries it (one frame, 10 s), keeps it in its `.env` and restarts the camera; answer `{address, restarted, started, camera_status}`, or 422 with a plain reason (`no_picture`, `invalid_address`). The address is passed on only: never stored, logged or sent back; the command log records who and the result (3.17) |
| `GET /api/v1/live?camera_id=` | signed in | Live state of the cameras now, with totals |
| `GET /api/v1/tables?camera_id=` | signed in | Tables of the layout in use (polygon, capacity) |
| `GET /api/v1/pipelines` | admin or manager | Each pipeline's link and live age |
| `GET /api/v1/history/sessions`, `/state-changes`, `/party-sizes`, `/hourly` | signed in | History, oldest first; `camera_id, table_id, pipeline_id, from, to, limit` |
| `GET /api/v1/analytics/summary?from=&to=&camera_id=` | signed in | Meals, stays, turnover, table and seat use, cleaning wait, heatmap, party fit |
| `GET /api/v1/alerts?active=&limit=`, `POST /api/v1/alerts/{id}/acknowledge` | signed in; acknowledge: admin or manager | Alerts and their history |
| `GET/PUT/DELETE /api/v1/settings/alerts` | read: signed in; change: admin | Alert settings, checked per field |
| `GET /api/v1/pipelines/{id}/stored/{type}?after_id=&limit=` | admin | Everything stored for a pipeline, in pages (3.16: comparing with the pipeline's history) |

## Live updates

SignalR hub `/hubs/live` (signed in): `live` (a camera's live state), `pipeline` (a link up or down), `alert` (raised, cleared, acknowledged). Each user receives only the cameras of their branches.

## Video

`GET /video/{camera_id}` (MJPEG) and `/video/{camera_id}/snapshot.jpg`, forwarded to the pipeline's local API (`Pipelines:<id>:VideoUrl`), faces blurred by the pipeline.

## The pipeline's routes (key, not sign-in)

| Route | What |
|---|---|
| `POST /pipeline/v1/events` | A batch of at most 500 event messages; answer: stored, duplicates, rejected (with reasons) |
| `WebSocket /pipeline/v1/link` | Hello and welcome; live states in; commands out, results back |

## Development only (`Server:EnableDevApi`)

`/api/dev/...` (see what arrived, stored rows, send commands without a sign-in) and `/openapi/v1.json`. Off in production (404).
