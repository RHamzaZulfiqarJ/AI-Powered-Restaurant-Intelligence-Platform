# REST API

The API serves live table occupancy from the running camera pipeline and history from the database. It is read-only in this version: the table editor (Module 3.8) will add writing.

- **Interactive documentation:** `http://<host>:<port>/docs` (Swagger UI), generated from the code.
- **Machine-readable description:** [`openapi.json`](openapi.json).
- **Postman collection:** [`postman/restaurant_ai.postman_collection.json`](postman/restaurant_ai.postman_collection.json). Set its `baseUrl` variable.
- Re-generate both after changing a route: `python scripts/export_api_docs.py`.

## Starting it

```powershell
python main.py                     # the cameras enabled in config/cameras.json + the API
python main.py --camera webcam     # choose cameras by id (repeatable: --camera a --camera b)
python main.py --list-cameras      # the configured cameras, their sources and layouts
python main.py --find-webcams      # which webcam device numbers deliver frames
python main.py --no-pipeline       # history only, no cameras or GPU
python main.py --host 0.0.0.0      # serve the local network
```

Every video source is an entry in `config/cameras.json`. The shipped entries are:

| Id | Source | Runs by default |
|---|---|---|
| `cam01` | Stock clip, replayed in a loop | Yes |
| `webcam` | Local webcam, device `index` 0; `--find-webcams` lists the numbers that work | No |
| `ipcam` | Network camera, or a phone camera app on the same Wi-Fi, streaming RTSP or HTTP (MJPEG), e.g. `http://192.168.1.23:8080/video`. The URL, with any password, goes in `.env` as `RAI_CAMERA_IPCAM_URL`. The camera reconnects by itself after a drop-out | No |

- Add more by copying an entry and giving it a new `camera_id`.
- `"enabled": true` makes a camera run when no `--camera` is given.
- A camera without a table layout (`config/layouts/<id>.json`) reports people counts only: no tables and no history.

Settings are in `config/api.json`: `host`, `port`, `start_pipeline`, `cameras`, `default_limit` and `max_limit`.

- **Binding:** by default the API listens on `127.0.0.1`, so only this machine can reach it.
- **No authentication in the MVP:** serve it on this machine or a trusted local network only, never the internet.
- **Shutdown:** Ctrl+C stops the API, then each camera service. Each service writes its final history before releasing its models.

## Conventions

| Topic | Rule |
|---|---|
| Times | ISO 8601 with a timezone, e.g. `2026-12-08T18:00:00Z` or `+05:00`. Times without a timezone are rejected. Responses are in UTC |
| Ranges | `from` is inclusive and `to` is exclusive: `[from, to)` |
| Paging | History results are oldest first, with at most `limit` rows (default 500, maximum 5000). If `truncated` is `true`, request again with `from` set to the last row's time |
| Camera filter | `camera_id` is optional; without it, every configured camera is included |
| Table ids | Unique per camera. If two cameras have a table with the same id, add `camera_id` |
| Errors | Always `{"error": {"code": "...", "message": "...", "details": ...}}`; `details` is optional |
| Credentials | Camera URLs and passwords never appear in any response; only the source type does |

### Error codes

| HTTP | `code` | When |
|---|---|---|
| 400 | `ambiguous_table` | The table id exists on several cameras; `details.cameras` lists them |
| 404 | `camera_not_found`, `table_not_found`, `layout_not_found`, `not_found` | Unknown camera, table, layout or route |
| 405 | `method_not_allowed` | Wrong HTTP method |
| 409 | `camera_not_live` | The table's camera is not running or has not processed a frame yet |
| 422 | `invalid_request` | Bad parameter: invalid time, no timezone, `from` ≥ `to`, unknown status, `limit` out of range. `details` names the parameter |
| 500 | `internal_error` | Unexpected failure. The cause is written to the service log, never to the response |
| 503 | `database_unavailable` | No history database yet (the pipeline has not run) |

## Endpoints

### System

| Method | Path | Returns |
|---|---|---|
| GET | `/api/health` | `ok` / `degraded` / `down`, plus each camera's status, processing FPS and checks. Returns **HTTP 503** when `down` (no camera running, or one stopped or failed), so a monitoring tool can poll it |
| GET | `/api/metrics/performance` | Each running camera's full health report: FPS against the target, stage latencies, live-frame rendering, memory (private, RSS, GPU) with the memory-growth trend, database queue and failures |
| GET | `/api/checks?verify=` | The automatic checks: each camera's live checks (camera, processing rate, failed frames, database, memory growth) and its latest periodic history check. `verify=true` also checks the whole history database now. `ok` is false if any check is raised |

### Configuration

| Method | Path | Returns |
|---|---|---|
| GET | `/api/cameras` | Configured cameras: name, branch, source type, processing FPS, whether a layout exists and how many tables it has, whether the camera is running, its connection status and measured FPS |
| GET | `/api/cameras/{camera_id}` | One camera |
| GET | `/api/tables?camera_id=` | Tables with capacity (the layout's value, or the number of seats if none is set) and seats |
| GET | `/api/config/tables?camera_id=` | The full layout (tables, seats, tabletops, zones as normalised polygons) and its hash. `camera_id` is required |

### Live occupancy

| Method | Path | Returns |
|---|---|---|
| GET | `/api/occupancy/current?camera_id=` | For each camera: `live` / `starting` / `not_running`, people count, capacity readout, totals (tables, in use, guests, unknown), and per table: state, how long it has lasted, party size, people seated now, capacity, items, session. The overall totals add up the live cameras |
| GET | `/api/occupancy/tables/{table_id}?camera_id=` | One table (as above) |

Live values are snapshots of the pipeline, refreshed after every processed frame (about 3 per second). Module 3.5 will push them to the browser instead of polling.

### Live video (Module 3.4)

| Method | Path | Returns |
|---|---|---|
| GET | `/live` | Viewer page: every camera's live video with its table states. No external resources, so it works offline on the restaurant network |
| GET | `/stream/{camera_id}?max_frames=` | MJPEG stream (`multipart/x-mixed-replace`), usable directly as `<img src="/stream/cam01">`. Each part has the headers `X-Frame-Sequence`, `X-Frame-Timestamp` (capture time) and `X-Frame-Age-Ms` (capture to send). `max_frames` ends the stream after that many frames |
| GET | `/stream/{camera_id}/snapshot.jpg` | The newest frame as one JPEG. It is returned if under 2 s old; otherwise rendering is requested and the next frame is returned, waiting up to 5 s |

- **Faces are always blurred.** Frames come only from the service's render path, which anonymises faces before drawing anything. If anonymisation fails, no frame is published: the stream pauses, it never shows an unblurred frame.
- **Frames are rendered only on demand.** Rendering (face blurring costs 140–240 ms per frame on the CPU) runs only while someone watches, and for 10 s after a snapshot request. `render_without_viewers` in `config/service.json` forces it on.
- **Viewer leases.** Each stream holds a lease, renewed at least every second. If a connection drops without clean-up, the lease expires after 10 s, so a lost viewer cannot keep rendering on.
- **Fresh first frame.** A new viewer never gets a leftover frame older than 2 s; it waits for a fresh one instead.
- **Slow clients skip frames** rather than falling behind, and never slow down the pipeline or other viewers.
- **Viewer limit:** at most `max_viewers` (default 8) per camera. Beyond that the server returns 503 `too_many_viewers`.
- **Ctrl+C** ends open streams first, so the server stops within about a second even with viewers connected.
- **Errors:** 404 `camera_not_found`; 409 `camera_not_live` or `live_frames_disabled`; 503 `too_many_viewers` or `no_frame` (from the snapshot).

### History

| Method | Path | Filters | Rows |
|---|---|---|---|
| GET | `/api/history/sessions` | `camera_id`, `table_id`, `from`, `to`, `status` (`open` / `completed` / `abandoned`), `limit` | Sessions that **started** in the range: start, end, duration, away and unobserved seconds, peak and average party size, cleaning |
| GET | `/api/history/events` | as above, plus `shown_only` (default `true`) | State changes. `since` is when the condition behind the change began; `base=false` marks the Unknown overlay used during camera outages |
| GET | `/api/history/counts` | `camera_id`, `table_id`, `from`, `to`, `limit` | Changes of the locked party size |
| GET | `/api/history/metrics` | `camera_id`, `table_id`, `from`, `to`, `limit` | Per table and UTC hour: in-use and unobserved seconds, sessions started, guest-seconds, seat utilisation. The service refreshes them every 5 minutes |

An `abandoned` session was still open when an earlier run of the pipeline ended. It is closed at the restart, not counted as a completed meal.

### Coming in later modules

| Module | Adds |
|---|---|
| 3.5 | Push of the live state (WebSocket or SSE) |
| 3.7 | `GET /api/analytics/summary`, `GET /api/alerts` |
| 3.8 | `PUT /api/config/tables`: the layout editor (validated, versioned) |

## Examples (illustrative values)

```text
GET /api/occupancy/tables/T1
{"camera_id": "cam01", "table": "T1", "state": "occupied", "state_seconds": 754.2,
 "party": 2, "seated_now": 2, "capacity": 2, "items": true, "session": 4,
 "session_start": "2026-12-08T12:31:09.095795Z"}

GET /api/history/sessions?table_id=T1&from=2026-12-08T00:00:00Z&status=completed&limit=2
{"count": 2, "limit": 2, "truncated": true, "items": [ {...}, {...} ]}

GET /api/history/sessions?from=2026-12-08T00:00:00
{"error": {"code": "invalid_request",
           "message": "'from' needs a timezone, e.g. 2026-12-08T18:00:00Z or +05:00",
           "details": [{"location": "query.from", "message": "timezone missing"}]}}
```

## Design notes

- **The API never slows the pipeline.**
  - Live routes read the immutable snapshots the camera service publishes after each frame.
  - History routes open a read-only SQLite connection per request. In WAL mode, readers never block the pipeline's database writer.
- **The API cannot damage the history.** Its connections are opened read-only (`mode=ro`, `query_only`), and it never creates or migrates the database.
- **The API and the pipeline share one process.** `main.py` starts the camera services in the application lifespan and stops them on shutdown, as plan §4.2 specifies. The API code only depends on a small read interface (`ServiceLike`), so the pipeline could later move to its own process.
