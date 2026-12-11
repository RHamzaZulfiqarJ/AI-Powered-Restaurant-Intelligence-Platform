# Pipeline Contract, version 1.0

This document describes everything the Python pipeline and the ASP.NET Core server exchange (Module 3.7, plan §4.3). It is the only thing the two sides share: no shared database, no shared code.

**What this document is built from:**

- **Models:** `src/restaurant_ai/contract/v1.py` (Python, the source of truth).
- **Schemas:** [`contracts/v1/*.schema.json`](../contracts/v1/), JSON Schema 2020-12, generated from the models by `python scripts/export/export_contract.py`. A test fails if they are out of date.
- **Examples:** [`contracts/v1/examples/`](../contracts/v1/examples/), one file per kind of message. Each one validates against its schema.

**Contents:**

1. [Overview](#1-overview)
2. [Configuration and authentication](#2-configuration-and-authentication)
3. [Rules for every message](#3-rules-for-every-message)
4. [Events: `POST /pipeline/v1/events`](#4-events-post-pipelinev1events)
5. [Event messages](#5-event-messages)
6. [Storing events on the server](#6-storing-events-on-the-server)
7. [Link: `WebSocket /pipeline/v1/link`](#7-link-websocket-pipelinev1link)
8. [Commands](#8-commands)
9. [Video](#9-video)
10. [C# types from the schemas](#10-c-types-from-the-schemas)
11. [Versions and compatibility](#11-versions-and-compatibility)
12. [Typical sequences](#12-typical-sequences)
13. [Testing your server](#13-testing-your-server)

---

## 1. Overview

```text
 Python pipeline (camera machine)                    ASP.NET Core server
 ─────────────────────────────────                   ───────────────────
 local SQLite (outbox) ── POST /pipeline/v1/events ──► store events (idempotent)
                       ◄─────────── BatchResult ─────

 live state ────────── WebSocket /pipeline/v1/link ──► SignalR to browsers
 command handler  ◄─────────── command ──────────────  editor, operations
                  ──────────── command_result ───────►

 MJPEG video (local API) ◄──────── proxy (YARP) ─────  logged-in browsers
```

- **The pipeline opens both connections** (decision D-15).
  - The server needs no access to the camera machine, apart from the video in the MVP (§9).
  - The pipeline needs one address: the server's.
- **Events** are history: state changes, sessions, party sizes, hourly figures, camera health, layouts and runs.
  - They are sent **at least once**: after a failure the same messages come again, so the server must recognise what it already has (§6).
  - They are **never lost**: the pipeline keeps them in its local database until the server has confirmed them, whether the server is down for a minute or for a day.
- **Live state** is the "now": table states, people, capacity, camera status. It is sent when something visible changes and as a heartbeat every 5 s. It is not stored by the pipeline for resending; after a break, the next live message is complete again.
- **Commands** let the server act on the pipeline: layout override, reset, reference picture, camera start and stop.

## 2. Configuration and authentication

| Setting | Where | Example |
|---|---|---|
| Server address | Pipeline: `config/bridge.json` (`server_url`, and `enabled: true`) | `https://restaurant-server:5001` |
| Pipeline id | Pipeline: `config/bridge.json` (`pipeline_id`) | `restaurant-01` |
| Pipeline key | Pipeline: `.env` as `RAI_SERVER_KEY`; server: its own secret store, one key per pipeline id | a long random string |

- Every HTTP request and the WebSocket handshake carry `Authorization: Bearer <pipeline key>`.
- The pipeline's side runs inside `main.py` (Module 3.9). Its state is in `GET /api/metrics/performance` under `bridge`: link, backlog, position, errors. A missing key is reported there and never stops the cameras.
- The server finds the pipeline from the key. It **rejects a request whose `pipeline_id` does not belong to the key**: HTTP 401, or WebSocket close code 4401.
- Use HTTPS/WSS whenever the two are on different machines.

## 3. Rules for every message

| Rule | Detail |
|---|---|
| Format | JSON, UTF-8 |
| Times | ISO 8601 with an offset, always UTC from the pipeline, e.g. `2026-12-09T13:03:00Z` or `...+00:00`. Python writes microseconds. |
| Field order | `type` is the **first** property of every message, so .NET 8's `System.Text.Json` can read polymorphic messages (§10) |
| Missing values | The pipeline **always sends every field**; empty values are `null`, never left out. In the schemas of what the pipeline sends, every field is "required". |
| Unknown fields | **Ignore them.** Minor versions add optional fields (§11). |
| Unknown message types | Within major version 1, reject them individually (`unknown_type`, §4). The pipeline sends no type newer than the version the server announced (`welcome`, §7). |
| Ids | Every event message has an `id`: a UUID derived from the record's natural key (and its revision, for upserts). The same content always has the same id, on every resend and after restarts. |
| Cameras and tables | `camera_id` is unique per pipeline. `table_id` is unique per camera only, so store tables as (`pipeline`, `camera_id`, `table_id`). Automatic layouts name tables like `A187`; a table keeps its id while it stays in the layout. |
| Layouts | Identified by `layout_hash` (SHA-256 of the content), never by a local number |
| Privacy | No camera address, password or picture is ever in an event or a live message. Pictures exist only in the video stream and the `reference_picture` command, faces always blurred. |

## 4. Events: `POST /pipeline/v1/events`

**Request:** an `EventBatch` ([schema](../contracts/v1/event-batch.schema.json), [example](../contracts/v1/examples/event-batch.json)).

| Field | Meaning |
|---|---|
| `contract` | `"1.0"` |
| `pipeline_id` | Which pipeline sends it (must match the key) |
| `batch_id` | Id of the batch. A batch that failed is sent again unchanged, with the same `batch_id`. |
| `sent_at` | When this attempt was sent |
| `messages` | 1–500 event messages (§5) |

**Order:**

- **Within each camera**, messages are in the order the pipeline recorded them.
- **A camera's `camera` message** comes before anything else about that camera.
- **A `layout_version`** comes before any message with its `layout_hash`.
- **A `run`** comes before events of that run.
- **Across cameras** there is no order.
- **Unknown references:** the server **should still accept** a message that refers to a layout or run it does not know yet, for example after its database was restored. Store the reference and resolve it later.

**Response:** HTTP 200 with a `BatchResult` ([schema](../contracts/v1/batch-result.schema.json), [example](../contracts/v1/examples/batch-result.json)).

| Field | Meaning |
|---|---|
| `stored` | New messages stored |
| `duplicates` | Messages the server already had (normal after a resend) |
| `rejected` | `[{id, code, message}]`: messages the server refuses for good. They are logged by the pipeline and **not sent again**. Use it for content problems: `invalid`, `unknown_type`, `unknown_camera`. |

Every message not in `rejected` counts as delivered. Answer only after the messages are safely stored (committed).

**Other answers and what the pipeline does:**

| Status | Meaning | Pipeline |
|---|---|---|
| 400 | The body is not JSON, or not an `EventBatch` at all (no `messages` list). A single invalid message is **not** a reason for 400: reject it in `rejected` and store the rest. | Stops sending this batch, raises a health warning (a bug on one side) |
| 401 | Wrong or unknown key | Stops, raises a health warning, tries again every 60 s |
| 409 | Unsupported `contract` major version | Stops, raises a health warning |
| 413 | Batch too large | Sends smaller batches |
| 429 / 503 | Busy | Waits (`Retry-After` if given, otherwise backoff), sends the same batch again |
| other 5xx, timeout, no connection | Failure | Backoff 1 s doubling to 60 s, sends the same batch again |

## 5. Event messages

Each kind of message is either **append-only** (stored once per `id`) or an **upsert** (one record per key, replaced by newer revisions). Full field lists are in the schema; the important fields are below.

| `type` | Kind | Key (for upserts) | When it is sent | Main fields |
|---|---|---|---|---|
| `camera` | upsert | `camera_id` | When the pipeline starts the camera | `branch_id`, `name`, `timezone` (IANA, e.g. `Asia/Karachi`), `source_type` (`file` / `rtsp` / `webcam`), `processing_fps`, `revision` |
| `run` | upsert | `run_id` | When processing a camera starts; refreshed while it runs; when it ends | `started_at`, `ended_at` (null while running), `last_seen_at`, `resumed_from` (after a restart), `layout_hash`, `revision` |
| `layout_version` | append-only | — | When a table layout comes into use (automatic layouts change while running) | `layout_hash`, `created_at`, `source` (`automatic` / `hand-drawn`), `layout`: tables with seats, capacity and polygons in image fractions (0–1) |
| `state_change` | append-only | — | A table's state changed | `table_id`, `at`, `since` (when the condition began; decisions are delayed on purpose), `from_state`, `to_state`, `reason`, `session_no`, `base`, `shown`, `run_id`, `layout_hash` |
| `party_size_change` | append-only | — | The locked party size changed | `table_id`, `at`, `from_count`, `to_count`, `reason`, `session_no` |
| `session` | upsert | (`camera_id`, `table_id`, `started_at`) | While a meal is going on (refreshed) and when it ends | `session_no`, `started_at`, `ended_at`, `cleared_at`, `status` (`open` / `completed` / `abandoned`), `duration_seconds`, `away_seconds`, `unobserved_seconds`, `peak_count`, `avg_count`, `needed_cleaning`, `cleaning_delay_seconds`, `short`, `revision` |
| `hourly_metrics` | upsert | (`camera_id`, `table_id`, `hour`) | About every 5 min for the current and previous hour | `hour` (UTC hour start), `in_use_seconds`, `unobserved_seconds`, `sessions_started`, `guest_seconds`, `seat_utilisation`, `revision` |
| `camera_health` | append-only | — | About every 10 s while running | `at`, `status` (`starting` / `connected` / `reconnecting` / `ended` / `failed` / `stopped`), `fps`, `latency_ms` |

**Table states** (`from_state`, `to_state`): `empty`, `occupied`, `away` (guests briefly not seated), `needs_cleaning`, `unknown` (not observable, e.g. camera offline), `needs_verification`.

- `shown = false` marks a change of the underlying dining cycle that did not change what is displayed.
- `base = false` marks the Unknown overlay used during camera outages.
- For a dashboard history, use the `shown` changes.

**Sessions:**

- `abandoned` means the session was still open when the pipeline stopped. It was closed at the restart and is not a completed meal.
- `short` means shorter than the minimum meal, probably not a real meal.

## 6. Storing events on the server

| Kind | Rule | Suggested database constraint |
|---|---|---|
| Append-only | Insert if the `id` is new; a known `id` counts as a duplicate | Unique index on (`pipeline`, `id`) |
| Upsert | Find the record by its key. Replace it if `revision` is **newer** than the stored revision (or there is none); otherwise count a duplicate. | Unique index on (`pipeline`, key fields); a `revision` column |

- **Upsert ids are not unique keys:** each revision has its own `id`, so use the key fields to find the record.
- **Concurrent batches:** two batches never arrive at the same time from one pipeline, because it waits for each answer. Still, let the unique index decide rather than a prior check (insert, and treat a unique-key violation as a duplicate).

**Checking:** `scripts/contract/check_contract.py` sends duplicates, older revisions and resends to your endpoint and checks the answers ([§13](#13-testing-your-server)).

## 7. Link: `WebSocket /pipeline/v1/link`

**Connecting:** the pipeline opens `wss://<server>/pipeline/v1/link` with the `Authorization` header (§2). Messages are JSON text frames ([up schema](../contracts/v1/link-up.schema.json), [down schema](../contracts/v1/link-down.schema.json)).

| Step | Direction | Message |
|---|---|---|
| 1 | pipeline → server | `hello`: `contract`, `pipeline_id`, `software_version`, `started_at`, `cameras` [`camera_id`, `name`, `branch_id`] ([example](../contracts/v1/examples/link-hello.json)) |
| 2 | server → pipeline | `welcome`: `contract` = the newest version the server understands, `server_time` ([example](../contracts/v1/examples/link-welcome.json)). For an unsupported major version, close with **4409** instead. |
| 3 | pipeline → server | `live` with the complete state (a snapshot) |
| then | pipeline → server | `live` on every visible change, and every 5 s as a heartbeat |
| any time after 2 | server → pipeline | `command` (§8) |
| | pipeline → server | `command_result`, one per command |

**`live`:** `{"type": "live", "state": {...}}` ([example](../contracts/v1/examples/link-live.json)).

- `state` is exactly the `/ws/live` message of the pipeline's local API, documented in `docs/api.md` ("Live push").
- The message has: `type` (`snapshot` / `update` / `heartbeat`), `seq`, `changed`, `time`, `totals`, and per camera: `status`, `camera_status`, `layout_source`, `layout_hash`, `people`, `capacity`, `totals`, and `tables` (each table with `state`, `state_seconds`, `party`, `seated_now`, `capacity`, `items`, `session`, `session_start`).
- Every message is complete, so the server only keeps the latest per pipeline and passes it on to browsers (SignalR).
- **Durations** (`state_seconds`) are counted up by the browser between messages; each message corrects them.
- **A changed `layout_hash`** means the tables changed: the server already has (or will soon get) the `layout_version` event with the geometry.

**Timeouts and reconnecting:**

| Situation | Behaviour |
|---|---|
| No message from the pipeline for 15 s | The server treats the link as lost: show the pipeline's cameras as offline, and raise an alert in 3.14 |
| Link closed or failed | The pipeline reconnects with backoff (1 s doubling to 30 s), then sends `hello` and a snapshot again |
| A second link with the same `pipeline_id` | The server keeps the new one and closes the old one with **4410** |
| Server shutting down | Close with 1001; the pipeline reconnects |
| Keep-alive | Use WebSocket ping/pong (e.g. `KeepAliveInterval` 15 s in ASP.NET Core); the pipeline answers pings |

**Close codes:** 1000 normal · 1001 going away · 1011 server error · **4401** unauthorised · **4409** unsupported contract version · **4410** replaced by a newer connection.

## 8. Commands

The server sends `{"type": "command", "command_id", "name", "camera_id", "args", "issued_at", "expires_at"}` ([example](../contracts/v1/examples/link-command.json)). The pipeline answers with `{"type": "command_result", "command_id", "status", "code", "message", "result"}`.

- **`status`:** `done`, `refused` (with a `code`) or `failed`.
- **At most once:** a command is carried out at most once per `command_id`. Repeating it returns the first result, or `refused` with `duplicate` if that result is no longer known.
- **Expiry:** a command arriving after `expires_at` is refused with `expired`.
- **Commands are not stored:** a command sent while the link is down is lost. Send it again after reconnecting, with the same `command_id`.
- **Timing:** answers come within 30 s; most within a second.

| `name` | `camera_id` | `args` | `result` when `done` | Refusals |
|---|---|---|---|---|
| `status` | optional | — | `cameras`: [{`camera_id`, `status` (`running` / `degraded` / `stopped` / `failed` / `not_running`), `camera_status`, `layout_hash`, `processing_fps`}] for every configured camera, or the one asked for | `unknown_camera` |
| `set_layout_override` | required | `layout`: a layout (same format as in `layout_version`) | `layout_hash` of the layout now used; `applied`: `false` if the camera is not running (the layout is used when it starts) | `invalid_layout` (with the reason), `unknown_camera` |
| `clear_layout_override` | required | — | `layout_hash` now used (the hand-drawn file, the automatic layout, or `null` while it is learned); `removed`: whether there was an override | `unknown_camera` |
| `reset_auto_layout` | required | — | `layout_hash`: `null` (tables are learned again) | `not_automatic`, `camera_not_running`, `unknown_camera` |
| `reference_picture` | required | `clean` (default `true`: nothing drawn) | `jpeg_base64`, `width`, `height` (at most 1280 px wide), `captured_at`, `faces_blurred`: `true` | `no_frame`, `camera_not_running`, `unknown_camera` |
| `stop_camera` | required | — | `camera_status`: `stopped` (the history is written before it stops) | `unknown_camera` |
| `start_camera` | required | — | `camera_status`; `already_running` | `unknown_camera` |
| `camera_sources` (1.1) | — | — | `cameras`: [{`camera_id`, `name`, `branch_id`, `running`, `camera_status`, `address` (`host:port` only, or `null` if not set), `scheme`}] for every configured **network** camera, running or not | — |
| `set_camera_address` (1.1) | required | `address`: an IP address or host (`192.168.1.40`, `192.168.1.40:8080`: the scheme, login, path and query of the current address are kept) or a full `rtsp://`, `rtsps://`, `http://` or `https://` address; `test` (default `true`: one frame must be read within 10 s first); `start` (default `false`: start the camera if it is not running) | `address` (`host:port`), `restarted`, `started`, `camera_status` | `invalid_address`, `no_picture` (nothing changed), `not_network_camera`, `unknown_camera` |

Any command can also be refused with `expired`, or answered `failed` (code `error`) if something unexpected went wrong on the pipeline.

**How the pipeline carries them out (Module 3.10):**

- **A layout override** is saved on the camera machine (`data/layout_overrides/<camera_id>.json`) and applied between two frames. It stays in use, also after a restart, until `clear_layout_override`.
  - While it is in use, automatic discovery keeps learning but does not change the layout.
  - If the camera is turned, the pipeline keeps the override and reports a health warning.
- **A new layout** (set or cleared) is also sent as a `layout_version` event, and the next `live` message carries its `layout_hash` together with its tables.
- **`reset_auto_layout`** is refused for a camera that uses a drawn layout (`not_automatic`).
- **`start_camera`** loads the models: it takes several seconds.
- **A camera address (1.1)** is kept where it always was, in the pipeline's `.env` (the camera's `url_env`); only that line changes. A running camera is restarted with it. The full address (which may hold a password) is never sent back, logged or stored by the server: results and messages show `host:port` only. Answers can take up to about 30 s (the 10 s test, then a restart).
- **Contract 1.1** adds `camera_sources` and `set_camera_address`; a 1.0 pipeline refuses them (`invalid_command`). Everything else is unchanged.
- **Order:** commands are carried out one after the other, in the order they arrive.

These details are optional result fields and refusal codes, added within version 1.0: `result` is free-form, and a client ignores fields it does not know (§3).

## 9. Video

Video is not part of the events or the link.

- **Source:** the pipeline's local API serves each camera as MJPEG at `http://<camera machine>:8000/stream/{camera_id}`, with faces blurred and overlays drawn. A single picture is at `/stream/{camera_id}/snapshot.jpg`. See `docs/api.md`, "Live video".
- **MVP set-up:** the server passes these streams on to logged-in users, for example with YARP. The camera machine must allow the server to reach port 8000, and **nobody else**, because the local API has no login.
- **Later:** for cameras at other sites, a relay or WebRTC (plan Phase 4).

## 10. C# types from the schemas

Generate the types rather than writing them by hand, and regenerate them when the contract version changes. For example:

```powershell
# NJsonSchema / NSwag
nswag jsonschema2csclient /input:contracts/v1/event-batch.schema.json /name:EventBatch /namespace:Restaurant.Pipeline.Contract /output:Contract/EventBatch.cs
# or quicktype
quicktype -s schema contracts/v1/link-up.schema.json -l cs --namespace Restaurant.Pipeline.Contract -o Contract/LinkUp.cs
```

For polymorphic messages with `System.Text.Json`:

```csharp
[JsonPolymorphic(TypeDiscriminatorPropertyName = "type")]
[JsonDerivedType(typeof(CameraMessage), "camera")]
[JsonDerivedType(typeof(RunMessage), "run")]
[JsonDerivedType(typeof(LayoutVersionMessage), "layout_version")]
[JsonDerivedType(typeof(StateChangeMessage), "state_change")]
[JsonDerivedType(typeof(PartySizeChangeMessage), "party_size_change")]
[JsonDerivedType(typeof(SessionMessage), "session")]
[JsonDerivedType(typeof(HourlyMetricsMessage), "hourly_metrics")]
[JsonDerivedType(typeof(CameraHealthMessage), "camera_health")]
public abstract record EventMessage(string Id, string CameraId);
```

- **Names:** use `JsonNamingPolicy.SnakeCaseLower` (.NET 8+), because the contract's names are `snake_case`.
- **Unknown fields:** keep `UnmappedMemberHandling` at its default (`Skip`), so unknown fields are ignored (§3).
- **Validating:** the example files are good inputs for your first unit tests. Each must deserialize and serialize back without losing a field.

## 11. Versions and compatibility

| Change | Version | Rule |
|---|---|---|
| New optional field, new message type, new command, new enum value | **minor** (1.0 → 1.1) | Receivers ignore unknown fields. The pipeline sends new message types and commands only after the server's `welcome` announced that minor version (or newer). New enum values follow the same rule. |
| Field removed or renamed, meaning changed, required field added | **major** (1.x → 2.0) | New paths (`/pipeline/v2/...`); the pipeline keeps sending v1 until the server supports v2 |

The pipeline reports its contract version in every batch (`contract`) and in `hello`. Schemas of each released version stay in `contracts/v<major>/`.

## 12. Typical sequences

**Pipeline starts:**

1. **Link:** `hello` → `welcome`, then a `live` snapshot.
2. **Events:** `camera` → `layout_version` (if a layout is known) → `run` → state changes, sessions, hourly figures and camera health as they happen.

**Server down for 20 minutes:**

1. **While it is down:** the pipeline keeps working and storing locally. The batch is retried with backoff, and the link reconnects with backoff.
2. **When it returns:** the link sends `hello` and a snapshot, and the browsers are current again at once.
3. **Catching up:** the outbox sends the 20 minutes of events in order, oldest first. The server answers some of them as `duplicates` (normal).

**Automatic layout changes** (the camera was moved and tables were learned again):

1. **Live:** the next `live` message has a new `layout_hash` and the new tables.
2. **Events:** a `layout_version` event with the geometry follows, then `state_change` events for the new tables.

**Editor saves a layout:**

1. **Server → pipeline:** `command` `set_layout_override`.
2. **Pipeline → server:** a `command_result` with the new `layout_hash`.
3. **Then:** a `live` message with that `layout_hash`, and a `layout_version` event with `source` `hand-drawn`.

## 13. Testing your server

Module 3.8 provides four tools, so you can build and test the server without a camera, a GPU or the pipeline. The ASP.NET Core server in [`server/`](../server/README.md) (Module 3.11) passes all of them:

| Tool | What it does |
|---|---|
| `contracts/recordings/stock_4385.jsonl` | A recording of what a pipeline sends during 3 minutes of a public stock clip. Every event type is in it, including an automatic layout growing from 4 to 6 tables, state changes, sessions and hourly figures, plus 218 live states. It is metadata only, with no pictures. It was made on the CPU by `scripts/contract/record_replay.py`. |
| `scripts/contract/simulate_pipeline.py` | Plays the recording against your server like a real pipeline: batches, retries with backoff, the link with hello, live updates and heartbeats, reconnecting, and answers to your commands. It ends with a report and PASS / FAIL. |
| `scripts/contract/check_contract.py` | 14 checks of your endpoints (below), each reported as PASS or FAIL with the reason |
| `scripts/contract/serve_reference.py` | An in-memory Python server that follows every server rule of this document. Use it to try the tools, or read `src/restaurant_ai/contract/reference_server.py` as an example of the rules in code (about 300 lines). |

**Running them** (the key comes from `RAI_SERVER_KEY`, never from the command line):

```powershell
$env:RAI_SERVER_KEY = "<the key your server gave pipeline restaurant-01>"
& $py scripts/contract/check_contract.py --server https://localhost:5001 --pipeline-id restaurant-01
& $py scripts/contract/simulate_pipeline.py --server https://localhost:5001 --pipeline-id restaurant-01 --speed 10
& $py scripts/contract/simulate_pipeline.py ... --scenario outage     # or duplicates, reverse, offline, invalid
& $py scripts/contract/simulate_pipeline.py ... --linger 120          # keep the link open to try your commands
```

**Checks** (`check_contract.py`; each run uses a new camera id `check-…`, so it can be repeated):

| Id | Check | Expected answer |
|---|---|---|
| E01 | Wrong key | 401 |
| E02 | `pipeline_id` not belonging to the key | 401 |
| E03 | A new batch, then the same batch again | All stored, then all duplicates |
| E04 | A session in revision order 0, +10, +5 minutes | +10 replaces, +5 is a duplicate |
| E05 | One unknown message type in a batch | That message rejected (`unknown_type`), the other stored |
| E06 | A message with an invalid value | That message rejected (400 for the batch is tolerated) |
| E07 | `contract` 2.0 | 409 |
| E08 | A body that is not JSON | 400 |
| E09 | 501 messages | 413 |
| L01 | Link with a wrong key | Close 4401 (or the handshake refused with 401/403) |
| L02 | `hello`, then live messages | `welcome` with contract 1.x within 5 s; the link stays open |
| L03 | `hello` with contract 2.0 | Close 4409 |
| L04 | A second link for the same pipeline | The first closed with 4410 |
| L05 | (optional, `--wait-command N`) a command from your server | Received and answered |

**Simulator scenarios:**

| Scenario | What happens | The server passes if |
|---|---|---|
| `normal` | The recording as it happened | Everything stored, nothing rejected |
| `duplicates` | Every batch is sent twice | Every second copy is all duplicates |
| `reverse` | At the end, everything again, newest first | All duplicates, and the newest revisions are kept |
| `outage` | No connection from 30 % to 50 % of the recording | The backlog arrives afterwards; the link reconnects |
| `offline` | The camera reconnects from 30 % to 50 % | Live `camera_status` and `camera_health` show `reconnecting` |
| `invalid` | One message of an unknown type in the first batch | Only that message rejected |

**Checking what your server stored:** after a `normal` run, your database should hold:

| Messages | What should be stored |
|---|---|
| Append-only (110) | One row per message `id` |
| Upserts | 13 records: 1 camera, 1 run (2 messages, newest kept), 5 sessions, 6 hourly records |

The `reverse` and `duplicates` scenarios must leave exactly the same data.
