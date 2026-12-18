# AI-Powered Restaurant Intelligence Platform — Project Plan & Roadmap

| | |
|---|---|
| **Document status** | Draft v1.0 — awaiting review and approval |
| **Date** | 2026-12-02 |
| **Implementation status** | Not started. No code has been written. Everything below is a plan, not a result. |
| **Source of requirements** | The "Master Development Prompt" (the project proposal). No separate SRS, architecture diagram or workflow document exists yet; this plan serves as the first version of them. |

---

## Contents

1. [Requirements Analysis](#1-requirements-analysis)
2. [Approved Pipeline Improvements](#2-approved-pipeline-improvements)
3. [Missing Requirements & Clarifications](#3-missing-requirements--clarifications)
4. [System Architecture](#4-system-architecture)
5. [AI Processing Pipeline](#5-ai-processing-pipeline)
6. [Data Flow](#6-data-flow)
7. [Table State Machine](#7-table-state-machine)
8. [Module Dependency Diagram](#8-module-dependency-diagram)
9. [Project Directory Structure](#9-project-directory-structure)
10. [Development Roadmap (module by module)](#10-development-roadmap)
11. [Dataset Strategy](#11-dataset-strategy)
12. [Model Selection Strategy](#12-model-selection-strategy)
13. [Database Design](#13-database-design)
14. [API Design](#14-api-design)
15. [Testing Strategy](#15-testing-strategy)
16. [Performance Evaluation Strategy](#16-performance-evaluation-strategy)
17. [Deployment Strategy](#17-deployment-strategy)
18. [Risk Register](#18-risk-register)
19. [Open Decisions Requiring Approval](#19-open-decisions-requiring-approval)
20. [Status Tracker](#20-status-tracker)

---

## 1. Requirements Analysis

### 1.1 Core goal

Turn CCTV footage into reliable, table-level restaurant intelligence:

> **Which tables are occupied, by how many seated customers, for how long — and how is the restaurant being used over time?**

### 1.2 Functional requirements (from the proposal)

| ID | Requirement | Phase |
|---|---|---|
| FR-01 | Detect people in CCTV frames | 1 |
| FR-02 | Count total people | 1 |
| FR-03 | Restaurant capacity / occupancy % | 1 |
| FR-04 | Identify (manually configure) individual tables | 2 |
| FR-05 | Determine table state: Empty / Occupied / Unknown / Needs Verification | 2 |
| FR-06 | Count seated people per table | 2 |
| FR-07 | Distinguish sitting customers from standing people (staff, walkers) | 2 |
| FR-08 | Track occupied duration per table | 2 |
| FR-09 | Track empty duration per table | 2 |
| FR-10 | Stable counts without flicker | 2 |
| FR-11 | Live annotated video in a browser | 3 |
| FR-12 | Store historical occupancy in a database | 3 |
| FR-13 | Generate restaurant analytics | 3 |
| FR-14 | Start with one camera; design for many cameras and branches | All |

### 1.3 Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-01 | Accuracy before speed — never raise FPS at the cost of occupancy accuracy |
| NFR-02 | Modular: CV, persistence, API and UI are separate layers |
| NFR-03 | Configuration outside source code; no hardcoded paths |
| NFR-04 | Resilient to camera disconnects and application restarts |
| NFR-05 | Logging instead of print statements |
| NFR-06 | All development in the Miniconda environment / Jupyter kernel `yolo26` |
| NFR-07 | Pre-trained weights first; train only if tests prove a need |
| NFR-08 | No enterprise infrastructure (Redis, RabbitMQ, SQL Server, ASP.NET Core) in the MVP |
| NFR-09 | Python AI system stays independent of restaurant business logic, but integrable with the existing ASP.NET Core application later |
| NFR-10 | Honest reporting: every result is labelled Implemented / Unit tested / Integration tested / Tested on real CCTV / Not yet tested |

### 1.4 Key observations from the analysis

1. **Detection accuracy ≠ occupancy accuracy.** A model with excellent mAP can still produce a wrong table state. Both are measured separately (Section 15).
2. **Single-frame decisions are fragile.** Posture, occlusion and staff walking past all cause errors in one frame. Time (tracking + dwell) is the most reliable signal and is added as a core part of the pipeline (Improvement I-01).
3. **Table-level polygons are too coarse.** People near two tables and partial overlap are best solved with seat-level zones (I-02).
4. **"Stabilization" and "locked count" are the same problem** — deciding when a change is real. They are implemented as one explicit state machine with asymmetric timings (I-03), keeping the original requirements intact.
5. **The original state list lacks the two states managers care about most** — a customer briefly away, and a table waiting for cleaning (I-03, I-04).
6. **Ground truth is the biggest hidden dependency.** Without labelled footage, accuracy can't be measured. The evaluation harness moves to Phase 1 (I-11).
7. **Restart and disconnect handling is a data-model decision**, not an afterthought — it needs an event log and state snapshots (I-12).

### 1.5 Mapping: original modules → planned modules

No original requirement is removed. Some modules are split or merged so each has one clear responsibility.

| Original module | Planned module(s) | Change |
|---|---|---|
| 1.1 Environment | 1.1 | + `.env` secrets template |
| 1.2 YOLO model setup | 1.2 | + single-model (pose) evaluation, NMS-free check |
| — | **1.3 Video ingestion & replay** | **New** (I-10, I-11) |
| 1.3 People detection | 1.4 | — |
| 1.4 People counting | 1.5 | — |
| 1.5 Capacity readout | 1.6 | — |
| — | **1.7 Evaluation harness** | **New** (I-11) |
| 2.1 Table mapping | 2.1 | + seats, exclusion zones (I-02, I-05) |
| 2.2 Duplicate removal | 2.2 | Verify-first (I-08) |
| — | **2.3 Tracking & dwell time** | **New** (I-01, I-09) |
| 2.4 Sitting/standing | 2.4 | + optional classifier (I-06) |
| — | **2.5 Staff filtering** | **New** (I-05) |
| 2.3 Occupancy detection + 2.5 People per table | 2.6 Seat association & people per table | Merged association logic (I-02) |
| 2.3 states + 2.6 Stabilization | 2.7 Table state machine | Formalised (I-03) |
| 2.7 Locked count | 2.8 | — |
| — | **2.9 Tabletop analysis / Needs Cleaning** | **New** (I-04) |
| 2.8 Timers | 2.10 Timers & session history | + unobserved time, event log (I-12) |
| 3.4 Database | 3.1 | Moved first (API depends on it) |
| — | **3.2 Pipeline runtime service** | **New** — separates CV from API |
| 3.1 FastAPI | 3.3 | — |
| 3.2 Live video | 3.4 | + face blurring (I-16) |
| — | **3.5 Automatic table layout** | **New** (decision 2026-12-08) |
| 3.3 Live analytics | 3.6 | WebSocket/SSE push (I-13) |
| — | **3.7–3.10 Pipeline contract, simulator, bridge, commands** | **New** (decision 2026-12-09, Section 4.3) |
| — | **3.11–3.12 ASP.NET Core server** | **New** (built by the user) |
| 3.5 Dashboard | 3.13 | + table map (I-13); in ASP.NET Core |
| — | **3.14 Business analytics & alerts** | **New** (I-14, I-15); in ASP.NET Core |
| — | **3.15 Layout editor** | **New** (I-17); ASP.NET Core UI + Python commands |
| 3.6 System integration | 3.16 | Both sides |

---

## 2. Approved Pipeline Improvements

All 17 recommendations are included in this plan.

| ID | Improvement | Why | Module(s) | Priority |
|---|---|---|---|---|
| I-01 | **Tracking + dwell time.** Seated = sitting pose AND inside a seat zone AND stationary > N s | Works across camera angles; filters staff and walkers | 2.3, 2.4, 2.6 | Must |
| I-02 | **Seat-level zones** with hip-midpoint anchor and one-to-one (Hungarian) assignment | Correct table for people between tables; no double counting | 2.1, 2.6 | Must |
| I-03 | **Table state machine with asymmetric timings** and an *Occupied – Away* state | Stable counts; customers going to the restroom don't end the session | 2.7, 2.8 | Must |
| I-04 | **Needs Cleaning state** from tabletop objects / reference-image difference | Cleaning-latency metric; reliable session end | 2.9 | High |
| I-05 | **Staff exclusion zones** (counter, kitchen door, walkways); optional uniform colour later | Cheap staff filtering without training | 2.1, 2.5 | High |
| I-06 | **Rules first, small posture classifier only if needed** (keypoints + box + motion) | Handles difficult angles without retraining YOLO | 2.4 | Conditional |
| I-07 | **One pose model** for both person detection and keypoints | Roughly half the compute per frame | 1.2, 1.4 | High |
| I-08 | **Verify NMS-free YOLO26 output** before building heavy duplicate removal | Avoid unnecessary work | 1.2, 2.2 | Verify |
| I-09 | **FPS study: 1 vs 3 vs 5 FPS** for tracking stability | Trackers lose IDs at very low FPS | 2.3 | Must |
| I-10 | **Latest-frame capture thread** + reconnect with exponential backoff | No growing lag on RTSP; robust to disconnects | 1.3 | High |
| I-11 | **Evaluation harness in Phase 1**: replay mode, labelling script, automatic scoring | Repeatable, honest accuracy numbers | 1.3, 1.7 | Must |
| I-12 | **Event log + state snapshots**; *Unobserved* time never counted as empty | Restart recovery; correct timers | 2.10, 3.1 | Must |
| I-13 | **Floor-plan view**; analytics pushed via WebSocket/SSE, video via MJPEG | Faster for managers; efficient updates | 3.6, 3.7 | Nice |
| I-14 | **Business metrics**: turnover, dining time by party size, seat utilisation, cleaning delay, heatmaps, party-vs-table fit | Real business value | 3.8 | Nice |
| I-15 | **Alerts**: long occupancy, long Needs Cleaning, camera offline | Actionable output | 3.8 | Nice |
| I-16 | **Privacy by design**: face blur, metadata-only storage, secrets in `.env` | Legal/ethical compliance | 1.1, 3.4 | High |
| I-17 | **Browser table/seat editor** | Staff can reconfigure without editing JSON | 3.9 | Nice |

---

## 3. Missing Requirements & Clarifications

Recommended solutions below are proposals. Items marked **(Decision)** need your input (see Section 19).

| # | Missing requirement | Why it matters / impact | Proposed solution | Priority | Phase |
|---|---|---|---|---|---|
| MR-01 | Seated detection across camera angles | A fixed posture ratio fails on high or side angles → false empty/occupied | Combine pose + seat zone + dwell (I-01); per-camera thresholds in config; calibration notebook | Critical | 2 |
| MR-02 | Customers temporarily leaving seats | Sessions split; timers reset; wrong turnover | *Occupied – Away* state with grace period (default 5 min, configurable) (I-03) | Critical | 2 |
| MR-03 | Staff counted as customers | Inflated occupancy | Dwell + posture + exclusion zones (I-01, I-05); optional uniform colour | Critical | 2 |
| MR-04 | Associating people with the correct table | Wrong per-table counts | Seat zones + hip anchor + Hungarian assignment (I-02) | Critical | 2 |
| MR-05 | People between two tables | Double counting or wrong table | One-to-one assignment; nearest seat centroid tie-break; *Needs Verification* if ambiguous for > N s | High | 2 |
| MR-06 | Partially visible people | Missed customers; Unknown posture | Use visible keypoints with confidence thresholds; fall back to seat-zone + dwell; *Unknown* posture class | High | 2 |
| MR-07 | Camera disconnections | Timers counted as empty; false transitions | Reconnect with backoff (I-10); state frozen as *Unknown*; gap stored as *Unobserved* (I-12) | Critical | 1–3 |
| MR-08 | Restart recovery | Timers reset to zero | Snapshots every N s + event log; restore on start; reconcile with first observations (I-12) | Critical | 2–3 |
| MR-09 | False occupancy transitions | Noisy history, wrong analytics | Asymmetric confirmation timings, minimum session length (I-03) | Critical | 2 |
| MR-10 | Tables of different capacities | Wrong utilisation; count > seats goes unnoticed | `capacity` and seat list per table; count > capacity → *Needs Verification* | High | 2 |
| MR-11 | Table utilisation definition | Ambiguous KPI | Define: time utilisation (occupied time / open hours) and seat utilisation (seated / capacity) (I-14) | Medium | 3 |
| MR-12 | Data retention | DB growth; privacy compliance | Events kept 12 months, hourly aggregates indefinitely, **no images stored** **(Decision)** | Medium | 3 |
| MR-13 | Multiple cameras seeing the same table | Double counting in future | Each table has one *primary* camera in MVP; fusion designed for Phase 4 | Low (MVP) | 4 |
| MR-14 | CCTV credentials and customer privacy | Security/legal exposure | RTSP URLs in `.env`; face blur in stream; metadata only (I-16) | High | 1, 3 |
| MR-15 | **Tables pushed together** for large groups | Two tables report half a party each | Configurable *table groups*; when both occupied with continuous seating, report a merged session | Medium | 2–3 |
| MR-16 | **Operating hours & time zone** | Utilisation and night-time false states | `settings.json` opening hours and IANA time zone; outside hours processing optional | Medium | 2 |
| MR-17 | **Ground-truth footage availability** | Cannot measure accuracy | Collect and label representative clips (Section 11) **(Decision)** | Critical | 1 |
| MR-18 | **Definition of "staff"** | Ambiguous classification target | Staff = anyone not seated in a seat zone; optional uniform-based label later **(Decision)** | High | 2 |
| MR-19 | **Children, high chairs, booths, bar stools** | Posture rules may fail | Seat type per seat (`chair`, `booth`, `stool`); per-type thresholds; test scenarios | Medium | 2 |
| MR-20 | **Reserved/blocked tables** | Shown as empty though unavailable | Manual flag via API (future link to ASP.NET reservations) | Low | 3–4 |
| MR-21 | **Night / low light** | Detection drop | Test scenario; report confidence; *Unknown* when detection confidence collapses | Medium | 2 |
| MR-22 | **Configuration versioning** | History meaningless if tables move | Config version stored with every event | Medium | 3 |

---

## 4. System Architecture

```text
                         ┌───────────────────────────────────────────────┐
                         │                CONFIGURATION                  │
                         │ settings.json · tables.json · tabletops.json  │
                         │ zones.json · .env (RTSP credentials)          │
                         └───────────────────────┬───────────────────────┘
                                                 │
┌──────────────┐   frames   ┌────────────────────▼───────────────────────────────────┐
│ CCTV camera  │──RTSP/────►│             PROCESSING SERVICE (per camera)            │
│ or video file│  file      │                                                        │
└──────────────┘            │  Camera ──► Inference ──► Tracking ──► Posture         │
                            │  Ingest     (YOLO pose     (ByteTrack/  (rules or      │
                            │  (latest    + detector)    BoT-SORT)    classifier)    │
                            │  frame)                                    │           │
                            │                                            ▼           │
                            │  Staff filter ──► Seat association ──► Table state     │
                            │                    (Hungarian)          machine        │
                            │                                            │           │
                            │  Tabletop analysis ───────────────────────►│           │
                            │                                            ▼           │
                            │                        Timers & sessions / Event bus   │
                            └───────────────┬────────────────────────┬───────────────┘
                                            │ events, snapshots      │ latest frame +
                                            ▼                        │ state (in memory)
                            ┌───────────────────────────┐            │
                            │   DATA ACCESS LAYER       │            │
                            │   (repository interface)  │            │
                            │   SQLite (MVP)            │            │
                            │   → PostgreSQL/SQL Server │            │
                            │     later (same interface)│            │
                            └─────────────┬─────────────┘            │
                                          │                          │
                            ┌─────────────▼──────────────────────────▼──────────────┐
                            │                   FASTAPI BACKEND                     │
                            │  REST: tables, occupancy, history, analytics, health  │
                            │  MJPEG: /stream/{camera_id}  (annotated, faces blurred)│
                            │  WebSocket/SSE: live state push                       │
                            └─────────────┬─────────────────────────────────────────┘
                                          │ HTTP / WS
                            ┌─────────────▼─────────────────────────────────────────┐
                            │                 BROWSER DASHBOARD                     │
                            │ Live video · Floor plan · Table cards · Timers ·      │
                            │ Camera health · History · Analytics · Alerts · Editor │
                            └───────────────────────────────────────────────────────┘

        Up to Module 3.6 (MVP, single process). From 3.7 on, see 4.3: the FastAPI
        backend becomes the pipeline's local server and ASP.NET Core takes over the
        public side.
```

### 4.1 Architectural principles

| Principle | How it is applied |
|---|---|
| CV independent of the API | The processing service runs in its own thread/process; API routes only read its state and the DB |
| Persistence behind an interface | `Repository` classes; SQLite now, other databases later without changing CV code |
| Everything keyed by `branch_id` + `camera_id` | Multi-camera and multi-branch ready from day one |
| Time-based, not frame-based | Every observation carries a wall-clock (or replayed) timestamp |
| Pure-logic core | Association, state machine and timers are pure Python, unit-testable without video or GPU |
| Integration-ready | A written, versioned pipeline contract (4.3) is the only thing Python and ASP.NET Core share; no shared database |

### 4.2 Runtime threads (single process, MVP)

| Thread | Responsibility |
|---|---|
| Capture | Read frames continuously; keep only the latest; reconnect with backoff |
| Processor | At the configured FPS: inference → tracking → posture → association → state machine → events |
| Writer | Persist events, sessions and snapshots asynchronously (queue) so the DB never blocks inference |
| API (uvicorn) | Serve REST, MJPEG and WebSocket/SSE |

### 4.3 Target architecture: ASP.NET Core server + Python pipeline (decision 2026-12-09, "Option B")

The user builds an **ASP.NET Core server from scratch**. It owns everything public and every business feature; Python becomes the **pipeline worker** that runs the cameras and the AI. Goal: new features can keep being added on the ASP.NET Core side without touching the vision code.

```text
 CCTV / phone                         ASP.NET CORE SERVER (built by the user)
      │                               ┌────────────────────────────────────────┐
      ▼                               │ Ingest API ◄────── events (HTTP, ids)  │
 PYTHON PIPELINE SERVICE (GPU)        │ Pipeline link ◄─── live state (WS)     │
  capture → detection → tracking →    │               ───► commands (WS)       │
  posture → association → states →    │ Database: system of record             │
  timers → automatic layout           │   (SQL Server or PostgreSQL)           │
      │              │                │ Public REST · SignalR · users & roles  │
      ▼              ▼                │ Dashboard · analytics · alerts · editor│
  Local SQLite   Bridge (3.9, 3.10) ─►│ Video proxy (e.g. YARP)                │
  (outbox,       outbox sender,       └───────────────────┬────────────────────┘
  recovery)      pipeline link                            │ HTTPS / SignalR / MJPEG
      │                                                   ▼
  Local FastAPI (diagnostics, MJPEG video, /ws/live) ◄─ video ─ Browser dashboard
```

| Concern | Owner | How |
|---|---|---|
| Cameras, AI, table states, timers, automatic layout | Python | Unchanged (Phases 1–2, 3.1–3.6) |
| Contract between the two | Both | `docs/pipeline_contract.md` + JSON Schemas generated from the Python models, versioned (3.7) |
| Events: state changes, sessions, party sizes, hourly figures, camera health, layout versions | Python → ASP.NET Core | **Outbox:** Python writes them to its local SQLite first (as today), a sender forwards them over HTTP with stable ids; at-least-once, the receiver ignores duplicates; nothing is lost while ASP.NET Core is down (3.9) |
| Live state | Python → ASP.NET Core | One WebSocket that **Python opens** to ASP.NET Core (outbound only, so a camera machine behind a router works), carrying the `/ws/live` message (3.9) |
| Commands (layout override, reset layout, reference picture, camera start/stop) | ASP.NET Core → Python | Down the same WebSocket, each with an id and a reply (3.10) |
| Video | Python → browser | Python keeps rendering the blurred MJPEG; ASP.NET Core passes it on behind its login (local network in the MVP) |
| Public API, users and roles, system-of-record database, dashboard, analytics, alerts, editor UI | ASP.NET Core (`server/`) | Module 3.11 built as a starter at the user's request (2026-12-09); 3.12–3.15 built by the user on top of it |
| Local FastAPI | Python | Stays as the pipeline's **local** server: diagnostics, health, MJPEG source, standalone mode; bound to this machine |
| Service-to-service security | Both | A shared key per pipeline (in `.env` on both sides) in the MVP; certificates later |

---

## 5. AI Processing Pipeline

For every processed frame (at the configured processing FPS):

| Step | Operation | Output |
|---|---|---|
| 1 | Take latest frame + timestamp from capture | `Frame(image, ts, camera_id)` |
| 2 | **YOLO pose inference** (person boxes + 17 COCO keypoints) (I-07) | `PersonDetection[]` |
| 3 | Duplicate safety filter (only if needed — I-08) | Clean detections |
| 4 | **Tracking** → stable `track_id`, velocity, dwell time per track (I-01) | `Track[]` |
| 5 | **Exclusion zones**: drop tracks whose anchor is in staff-only zones (I-05) | Candidate tracks |
| 6 | **Posture**: Sitting / Standing / Unknown + confidence (rules; classifier if needed) | Posture per track |
| 7 | **Seated decision**: Sitting (smoothed over track) AND anchor in a seat zone AND stationary ≥ dwell threshold | Seated tracks |
| 8 | **Seat association**: Hungarian assignment, one person ↔ one seat ↔ one table (I-02) | Seat → track map |
| 9 | Per-table raw observation: seated count, ambiguity flags | `TableObservation` |
| 10 | **Tabletop analysis** (lower rate, e.g. every 5 s): objects present? (I-04) | `TabletopObservation` |
| 11 | **Table state machine** with asymmetric timers (I-03) | Confirmed state + locked count |
| 12 | Timers & sessions; emit **events only on confirmed transitions** | `OccupancyEvent[]` |
| 13 | Annotate frame (boxes, keypoints, zones, states, timers; faces blurred) | Annotated JPEG |
| 14 | Publish state to API layer; queue events for DB | Live dashboard + history |

**Anchor point:** midpoint of the two hip keypoints when both are visible with confidence ≥ threshold; otherwise the bottom-centre of the upper 60 % of the box (approximate seat contact point under occlusion by tables). Exact rule to be calibrated in Module 2.6.

---

## 6. Data Flow

```text
 Video source ──► Frame + ts ──► Detections ──► Tracks ──► Seated tracks ──► Seat assignment
                                                                                   │
                                     Tabletop objects (every ~5 s) ───────────────►│
                                                                                   ▼
                                                                     TableObservation (raw, per frame)
                                                                                   │
                                                                     State machine (in-memory)
                                                                                   │
                              ┌────────────────────────────────────────────────────┼─────────────────┐
                              ▼                                                    ▼                 ▼
                    Confirmed transitions                                 Live state object    Annotated frame
                     (OccupancyEvent)                                      (dict, in memory)    (JPEG buffer)
                              │                                                    │                 │
                              ▼                                                    ▼                 ▼
                     SQLite: occupancy_events ──► occupancy_sessions        WebSocket/SSE push   MJPEG stream
                              │                                                    │                 │
                              ▼                                                    └──────┬──────────┘
                     hourly_metrics (aggregation job)                                     ▼
                              │                                                       Dashboard
                              └──────────────► REST /history, /analytics ────────────────►┘

 Every 30 s: state_snapshots ◄── state machine   (restored on restart)
```

Raw per-frame observations are **not** stored in the DB (volume). They can be written to a JSONL debug log when `debug_logging=true` for offline evaluation.

---

## 7. Table State Machine

```text
                       person seated ≥ T_enter
           ┌──────────┐ ───────────────────────────────► ┌──────────┐
           │  EMPTY   │                                  │ OCCUPIED │◄────────────────┐
           └──────────┘ ◄──────┐                         └────┬─────┘                 │
                ▲              │ tabletop clear               │ no seated person      │ person back
                │              │ ≥ T_clean_confirm            │ ≥ T_absent            │ (any time)
                │      ┌───────┴────────┐                     ▼                       │
                │      │ NEEDS CLEANING │◄──── grace ──── ┌─────────────────┐ ────────┘
                │      └────────────────┘   expired AND   │ OCCUPIED – AWAY │
                │                           objects on    └─────────────────┘
                └──── grace expired AND table clear ───────────────┘

   Any state ──(camera offline / table occluded ≥ T_unknown)──► UNKNOWN   (time = Unobserved)
   Any state ──(conflicting evidence ≥ T_verify)──────────────► NEEDS VERIFICATION
```

| Parameter | Initial default | Meaning |
|---|---|---|
| `T_enter` | 20 s | Seated presence needed to confirm occupied |
| `T_absent` | 30 s | No seated person before moving to *Away* |
| `T_away_grace` | 5 min | Max time in *Away* before the session ends |
| `T_clean_confirm` | 30 s | Tabletop clear time to confirm *Empty* after cleaning |
| `T_count_change` | 30 s | New count must persist before the locked count updates |
| `T_unknown` | 10 s | Missing observations before *Unknown* |
| `T_verify` | 60 s | Conflict duration before *Needs Verification* |
| `min_session` | 2 min | Shorter sessions are flagged, not counted in analytics |

All values live in `settings.json`, per camera if required, and will be calibrated on real footage. **Needs Verification** triggers: seated count > table capacity; person assigned with ambiguity (between tables) for > `T_verify`; tabletop objects but no person for longer than the cleaning SLA; posture *Unknown* for all people at a table.

---

## 8. Module Dependency Diagram

```text
PHASE 1
 1.1 Env ──► 1.2 Model selection ──► 1.4 Detection ──► 1.5 Counting ──► 1.6 Capacity
   │                                    ▲
   └──► 1.3 Ingestion & replay ─────────┘
                    │
                    └──► 1.7 Evaluation harness  (used by every later module)

PHASE 2
 1.3 ──► 2.1 Table/seat/zone mapping
 1.4 ──► 2.2 Duplicate filter ──► 2.3 Tracking & dwell
 1.2 ──► 2.4 Posture ◄── 2.3
 2.1 + 2.3 ──► 2.5 Staff filter
 2.1 + 2.4 + 2.5 ──► 2.6 Seat association & people per table
 2.6 ──► 2.7 State machine ──► 2.8 Locked count
 2.1 ──► 2.9 Tabletop analysis ──► 2.7
 2.7 + 2.8 ──► 2.10 Timers & sessions

PHASE 3
 2.10 ──► 3.1 Database ──► 3.2 Pipeline runtime ──► 3.3 FastAPI
 3.3 ──► 3.4 Live video
 3.2 + 3.3 ──► 3.5 Automatic table layout
 3.3 ──► 3.6 Live analytics
 3.6 ──► 3.7 Pipeline contract ──► 3.8 Simulator & contract kit
 3.7 + 3.1 ──► 3.9 Pipeline bridge ──► 3.10 Command channel
 3.7 + 3.8 ──► 3.11 ASP.NET Core ingest & storage          (user)
 3.11 ──► 3.12 ASP.NET Core public API, auth, live hub, video (user)
 3.12 ──► 3.13 Dashboard ──► 3.14 Analytics & alerts          (user)
 3.10 + 3.12 ──► 3.15 Layout editor                           (user + Python commands)
 all ──► 3.16 System integration & demo                       (both)
```

---

## 9. Project Directory Structure

The actual layout (reorganised 2026-12-09). The ASP.NET Core server (plan §4.3) is a separate project and repository.

```text
AI-Powered Restaurant Intelligence Platform/
├── config/                      # JSON configuration (no secrets)
│   ├── cameras.json  models.json  settings.json  service.json  api.json
│   ├── auto_layout.json  tracking.json  posture.json  staff_filter.json  ...
│   ├── layouts/                 # optional hand-drawn layouts per camera
│   └── schemas/                 # JSON Schema of the layout files
├── contracts/v1/                # pipeline contract: JSON Schemas + examples (generated, 3.7)
├── .env.example                 # camera URLs and keys (the real .env is git-ignored)
├── data/                        # mostly git-ignored
│   ├── raw/                     # footage (public stock clips until production)
│   ├── processed/               # cached detection and object logs used by the evaluations
│   ├── ground_truth/            # existing labels (committed; no new labelling)
│   ├── auto_layouts/            # learned layouts per camera
│   └── db/                      # local history database (outbox for the server)
├── models/                      # weights (git-ignored) + manifest.json (SHA-256)
│   ├── detection/  pose/  open_vocab/  privacy/
├── notebooks/phase1/  phase2/   # evidence notebooks
├── src/restaurant_ai/
│   ├── core/                    # config loading, paths, logging, secrets, environment
│   ├── camera/                  # sources (file, RTSP/HTTP, webcam), reader, replay clock
│   ├── detection/               # YOLO wrappers, duplicate filter, open-vocabulary tables
│   ├── tracking/                # tracker, dwell
│   ├── posture/                 # sitting / standing
│   ├── occupancy/               # staff filter, seat association, counting, tabletop
│   ├── state/                   # table state machine, locked count
│   ├── timers/                  # sessions, durations, events
│   ├── table_mapping/           # layout model, geometry, validation
│   ├── layout_discovery/        # automatic tables (3.5), view monitor
│   ├── analytics/               # capacity, hourly figures
│   ├── annotation/              # drawing, face blur
│   ├── database/                # SQLite schema, repository, writer, consistency checks
│   ├── pipeline/                # engine, camera service, live frames
│   ├── api/                     # local FastAPI: REST, MJPEG, /ws/live, viewer page
│   ├── contract/                # pipeline contract models and converters (3.7)
│   └── evaluation/              # ground-truth stores, scorers, runner
├── scripts/
│   ├── evaluate/                # replays and scorers per module
│   ├── measure/                 # stream, push and soak measurements
│   ├── run/                     # detection logs, service on a clip
│   ├── layout/                  # optional hand-drawn layout tools
│   ├── export/                  # API docs, config schemas, contract files
│   └── verify_env.py
├── tests/unit/  integration/
├── reports/module_reports/  phase_reports/  benchmarks/
├── docs/                        # this plan, pipeline_contract.md, api.md, database.md, openapi.json
├── environment.yml  requirements.txt  requirements-dev.txt  pyproject.toml
├── README.md
└── main.py                      # starts the camera services + local API
```

---

## 10. Development Roadmap

Each module ends with a **module test report** (Section 15.3) and a progress update. Each phase ends with a **phase report (A–F)** and a **stop for approval**.

### PHASE 1 — Foundation: Environment, YOLO, Detection & Evaluation

#### Module 1.1 — Environment Setup
| Field | Detail |
|---|---|
| Objective | Reproducible `yolo26` Miniconda environment registered as a Jupyter kernel |
| Technologies | Miniconda, Python 3.11 (to confirm with Ultralytics support), Jupyter, ipykernel, PyTorch (CUDA build if GPU), python-dotenv |
| Input | Machine with Miniconda; GPU details |
| Output | Working `yolo26` env and kernel; `environment.yml`; `requirements.txt`; `.env.example`; `.gitignore` |
| Dependencies | None |
| Implementation | Verify/create env; install pinned packages; `python -m ipykernel install --name yolo26`; verify `sys.executable` from inside the notebook; check `torch.cuda.is_available()`; initialise git |
| Testing | Notebook prints interpreter path inside `yolo26`; package versions; CUDA check; import smoke test |
| Acceptance | Kernel `yolo26` selected and verified; all imports pass; GPU status documented (available or not) |
| Deliverables | `environment.yml`, `requirements.txt`, `.env.example`, `notebooks/phase1/01_environment.ipynb`, `reports/module_reports/1.1.md` |

#### Module 1.2 — Model Evaluation & Selection
| Field | Detail |
|---|---|
| Objective | Choose detection and pose models on measured speed and accuracy, not size |
| Technologies | Ultralytics (YOLO26 n/s/m/l/x detect + pose variants), OpenCV |
| Input | Sample images + first frames of restaurant footage |
| Output | Benchmark table (latency, FPS, memory, detections per class); chosen models with justification |
| Dependencies | 1.1 |
| Implementation | Download weights; run each variant on the same frame set; record inference time (warm-up excluded), GPU/CPU memory; inspect person/chair/dining-table detections; **check whether YOLO26 output is NMS-free (I-08)**; **compare pose-model person recall vs detection model (I-07)** |
| Testing | Same frames for all models; repeated runs (≥ 50) for timing; visual review of boxes |
| Acceptance | Model choice documented with numbers; pose-only vs pose+detect decision made; duplicate-removal need assessed |
| Deliverables | `notebooks/phase1/02_model_selection.ipynb`, `src/restaurant_ai/detection/yolo.py`, `reports/benchmarks/model_selection.md` |

#### Module 1.3 — Video Ingestion & Replay *(new)*
| Field | Detail |
|---|---|
| Objective | One camera interface for files, RTSP and webcams; always-latest frame; replay with realistic timestamps |
| Technologies | OpenCV, threading, python-dotenv |
| Input | Video file / RTSP URL (from `.env`) |
| Output | `FrameSource` yielding `(frame, timestamp, camera_id)`; connection status |
| Dependencies | 1.1 |
| Implementation | Capture thread keeps only the newest frame (I-10); throttle to processing FPS; reconnect with exponential backoff (1 s → 30 s max); replay clock derives timestamps from video position at real or accelerated speed (I-11) |
| Testing | Unit: throttling, backoff timing (fake clock); integration: file playback, simulated disconnect (kill source mid-stream) |
| Acceptance | No growing lag over 30 min replay; reconnects automatically; status reported correctly |
| Deliverables | `src/restaurant_ai/camera/`, tests, `reports/module_reports/1.3.md` |

#### Module 1.4 — People Detection
| Field | Detail |
|---|---|
| Objective | Detect people in footage and save annotated video |
| Technologies | Ultralytics, OpenCV |
| Input | Restaurant footage via 1.3 |
| Output | Annotated video with boxes + confidences; per-frame detection log |
| Dependencies | 1.2, 1.3 |
| Implementation | `PersonDetector` wrapper returning typed detections; configurable confidence and image size; annotation helper |
| Testing | Visual review; precision/recall on labelled frames (via 1.7); inference time per frame |
| Acceptance | Annotated video generated; precision/recall reported on labelled frames |
| Deliverables | `src/restaurant_ai/detection/`, `notebooks/phase1/03_detection.ipynb`, output video in `reports/`, module report |

#### Module 1.5 — People Counting
| Field | Detail |
|---|---|
| Objective | Stable total people count displayed on video |
| Technologies | NumPy, `collections.deque` |
| Input | Detections from 1.4 |
| Output | Raw and smoothed counts per frame |
| Dependencies | 1.4 |
| Implementation | Confidence threshold; duplicate check (per 1.2 finding); rolling median over a time window |
| Testing | Count MAE vs ground truth; count variance on static scenes (flicker metric) |
| Acceptance | Counts within agreed MAE on test clips; flicker reduced vs raw (numbers reported) |
| Deliverables | `src/restaurant_ai/occupancy/counting.py`, tests, module report |

#### Module 1.6 — Capacity Readout
| Field | Detail |
|---|---|
| Objective | Current occupancy, available capacity, occupancy % |
| Technologies | Python |
| Input | Smoothed count; `max_capacity` in `settings.json` |
| Output | Overlay + dict `{count, capacity, available, percent}` |
| Dependencies | 1.5 |
| Implementation | Pure function with bounds handling (count > capacity flagged, not clipped silently) |
| Testing | Unit tests including 0, = capacity, > capacity, missing config |
| Acceptance | All unit tests pass; overlay visible on output video |
| Deliverables | `src/restaurant_ai/analytics/capacity.py`, tests, module report |

#### Module 1.7 — Evaluation Harness *(new)*
| Field | Detail |
|---|---|
| Objective | Repeatable accuracy measurement for every later module |
| Technologies | OpenCV (simple labelling UI), Pandas, pytest |
| Input | Footage clips |
| Output | Ground-truth CSVs (per table, every 10 s: state, seated count); scorer producing metrics; benchmark runner |
| Dependencies | 1.3 |
| Implementation | Keyboard-driven labelling script (step 10 s, enter table states/counts); scorer computes accuracy, false occupied/empty, count MAE, transition delay; results saved as Markdown/CSV |
| Testing | Unit tests of scorer on synthetic labels |
| Acceptance | At least one clip labelled; scorer validated |
| Deliverables | `src/restaurant_ai/evaluation/`, `data/ground_truth/`, module report |

**Phase 1 completion criteria:** inference works; detection, counting and capacity work; annotated video produced; model benchmark documented; ingestion handles disconnects; evaluation harness ready. → **Phase 1 report, stop for approval.**

---

### PHASE 2 — Table Identification & Occupancy Intelligence

#### Module 2.1 — Table, Seat & Zone Mapping
| Field | Detail |
|---|---|
| Objective | Configure tables, tabletops, seats and exclusion zones per camera |
| Technologies | OpenCV (polygon tool), JSON Schema (`jsonschema`) |
| Input | Reference frame from 1.3 |
| Output | `tables.json` (id, camera_id, polygon, capacity, seats[{id, polygon, type}], group), `tabletops.json` (polygon, empty reference image), `zones.json`; **derived venue/camera capacity** (sum of seat capacities) used by 1.6 when `settings.json` sets none (decision 2026-12-04: system must work in any restaurant without a fixed capacity) |
| Dependencies | 1.3 |
| Implementation | Click-to-draw polygon tool; schema validation on load; config version hash |
| Testing | Schema validation tests (valid/invalid); overlay check of saved polygons on reference frame |
| Acceptance | All tables of the test camera configured and visually verified |
| Deliverables | `src/restaurant_ai/table_mapping/`, `config/*.json`, `config/schemas/`, module report |

#### Module 2.2 — Duplicate Detection Removal
| Field | Detail |
|---|---|
| Objective | Remove duplicate person detections — only to the extent measured as necessary (I-08) |
| Technologies | NumPy |
| Input | Detections |
| Output | Filtered detections |
| Dependencies | 1.4 |
| Implementation | Measure duplicate rate first. If needed: IoU + containment ratio (intersection / smaller area) with confidence ranking; configurable thresholds. Document limitation: genuinely overlapping people can be merged |
| Testing | Unit tests on synthetic boxes; count MAE before/after on labelled frames |
| Acceptance | Duplicate rate and effect on counting reported; no measurable loss of real people |
| Deliverables | `src/restaurant_ai/detection/dedup.py`, tests, module report with algorithm explanation |

#### Module 2.3 — Person Tracking & Dwell Time *(new)*
| Field | Detail |
|---|---|
| Objective | Stable identity per person; velocity and dwell time |
| Technologies | Ultralytics tracking (ByteTrack / BoT-SORT) |
| Input | Detections + timestamps |
| Output | `Track(id, box, keypoints, velocity, stationary_since)` |
| Dependencies | 2.2 |
| Implementation | Tracker wrapper; stationary = anchor movement < X % of box height over a window; **FPS study at 1 / 3 / 5 FPS (I-09)** |
| Testing | ID switches per minute and track fragmentation on labelled clips; dwell accuracy |
| Acceptance | Processing FPS chosen with evidence; ID switches documented |
| Deliverables | `src/restaurant_ai/tracking/`, `reports/benchmarks/fps_study.md`, module report |

#### Module 2.4 — Sitting / Standing Classification
| Field | Detail |
|---|---|
| Objective | Sitting / Standing / Unknown per tracked person |
| Technologies | YOLO pose keypoints, NumPy; scikit-learn only if I-06 is triggered |
| Input | Keypoints + confidences, box, track motion |
| Output | Posture label + confidence, smoothed over the track |
| Dependencies | 1.2, 2.3 |
| Implementation | Evaluate the thigh-to-torso ratio method; extend with knee angle, hip-to-knee vertical vs horizontal extent, box aspect ratio, all normalised by box height; keypoint confidence gating → *Unknown*; per-camera thresholds. **If rule accuracy < target on real footage, train a small classifier on labelled crops (I-06)** |
| Testing | Sitting/standing accuracy, confusion matrix on labelled crops: front/side/back, partially occluded, leaning, child, booth |
| Acceptance | Per-class accuracy reported; Unknown rate reported; decision on classifier documented |
| Deliverables | `src/restaurant_ai/posture/`, `notebooks/phase2/04_posture.ipynb`, module report |

#### Module 2.5 — Staff & Non-Customer Filtering *(new)*
| Field | Detail |
|---|---|
| Objective | Exclude staff and walkers from table counts |
| Technologies | Shapely (polygon geometry) |
| Input | Tracks, posture, `zones.json` |
| Output | Candidate customer tracks |
| Dependencies | 2.1, 2.3 |
| Implementation | Drop anchors in exclusion zones; standing + moving tracks never count as seated; optional uniform-colour histogram later |
| Testing | Scenario clips: staff serving at a table, staff passing, customer standing briefly |
| Acceptance | Staff-near-table false-occupied rate reported |
| Deliverables | `src/restaurant_ai/occupancy/staff_filter.py`, tests, module report |

#### Module 2.6 — Seat Association & People per Table
| Field | Detail |
|---|---|
| Objective | Assign each seated person to exactly one seat and table; count per table |
| Technologies | SciPy (`linear_sum_assignment`), Shapely |
| Input | Seated tracks, seat polygons |
| Output | Seat → track map; per-table seated count; ambiguity flags |
| Dependencies | 2.1, 2.4, 2.5 |
| Implementation | Seated = Sitting AND anchor in seat zone AND stationary ≥ dwell (I-01); cost = distance from anchor to seat centroid (∞ outside tolerance); Hungarian assignment (I-02); ambiguity when two seats have similar cost |
| Testing | Unit: synthetic layouts incl. person between tables; real: per-table count MAE |
| Acceptance | No double assignment (property test); per-table count accuracy reported |
| Deliverables | `src/restaurant_ai/occupancy/association.py`, tests, module report |

#### Module 2.7 — Table State Machine & Stabilisation
| Field | Detail |
|---|---|
| Objective | Confirmed table states without flicker (Section 7) |
| Technologies | Python (pure logic) |
| Input | `TableObservation` + `TabletopObservation` + timestamps |
| Output | Confirmed state per table; transition events |
| Dependencies | 2.6, 2.9 |
| Implementation | Explicit state machine; asymmetric timers; all parameters configurable (I-03) |
| Testing | Unit tests with a fake clock for every transition; scenario replays; transitions per hour vs ground truth |
| Acceptance | 100 % of transition unit tests pass; false transitions on real clips reported |
| Deliverables | `src/restaurant_ai/state/`, tests, module report |

#### Module 2.8 — Locked Occupancy Count
| Field | Detail |
|---|---|
| Objective | Stable customer count per table that still updates on real change |
| Technologies | Python |
| Input | Raw per-table counts over time |
| Output | Locked count + last-confirmed time |
| Dependencies | 2.7 |
| Implementation | Update when a new count persists ≥ `T_count_change`; temporary drops during occlusion ignored; forced refresh when session restarts or count exceeds capacity; occlusion-held count expires after a max time |
| Testing | Unit: arrivals, departures, occlusion, stuck-count refresh |
| Acceptance | No permanently locked wrong count in tests; count accuracy reported |
| Deliverables | `src/restaurant_ai/state/locked_count.py`, tests, module report |

#### Module 2.9 — Tabletop Analysis & Needs Cleaning *(new)*
| Field | Detail |
|---|---|
| Objective | Detect objects left on a table to support *Away* and *Needs Cleaning* |
| Technologies | YOLO detection (COCO: cup, bowl, bottle, wine glass, fork, knife, spoon…), OpenCV image difference |
| Input | Tabletop crops every ~5 s; empty reference image |
| Output | `TabletopObservation(has_items, confidence)` |
| Dependencies | 2.1 |
| Implementation | Object detection within tabletop polygon; fallback: structural difference vs empty reference with lighting normalisation |
| Testing | Labelled tabletop crops: clear vs items, different lighting |
| Acceptance | Tabletop accuracy reported; cleaning-delay metric produced on a test clip |
| Deliverables | `src/restaurant_ai/occupancy/tabletop.py`, module report |

#### Module 2.10 — Timers & Session History
| Field | Detail |
|---|---|
| Objective | Occupied/empty durations and session history based on timestamps |
| Technologies | Python, JSONL event log (SQLite in Phase 3 via the same interface) |
| Input | State transitions |
| Output | Current durations; sessions (start, end, peak/avg count, away time, cleaning delay) |
| Dependencies | 2.7, 2.8 |
| Implementation | Timestamp arithmetic only; *Unknown* periods tracked as *Unobserved* (I-12); snapshots every 30 s; restore + reconcile on start |
| Testing | Fake-clock unit tests: disconnect mid-session, restart mid-session, midnight crossing, DST-safe (UTC storage) |
| Acceptance | Timers correct in all unit cases; restart test resumes the session |
| Deliverables | `src/restaurant_ai/timers/`, tests, module report |

**Phase 2 completion criteria:** tables/seats/zones configured; duplicates handled; tracking stable at chosen FPS; sitting vs standing distinguished; staff filtered; people correctly associated; per-table counts stable; states incl. Away and Needs Cleaning; timers survive disconnect and restart; session history recorded; table occupancy accuracy reported on real footage. → **Phase 2 report, stop for approval.**

---

### PHASE 3 — Backend, Database & Dashboard

#### Module 3.1 — Database Layer
| Field | Detail |
|---|---|
| Objective | Persist events, sessions, snapshots and aggregates; restart-safe |
| Technologies | SQLite (WAL mode), SQLAlchemy Core or `sqlite3` + simple migrations |
| Input | Events, snapshots |
| Output | Schema (Section 13); repositories |
| Dependencies | 2.10 |
| Implementation | Repository interface replacing the JSONL log; idempotent event insert (unique key); background writer queue |
| Testing | Unit tests with in-memory DB; duplicate-event test; restart test |
| Acceptance | No duplicate events; restore after restart verified |
| Deliverables | `src/restaurant_ai/database/`, `docs/database.md`, module report |

#### Module 3.2 — Pipeline Runtime Service *(new)*
| Field | Detail |
|---|---|
| Objective | Run the full CV pipeline as a long-running service, independent of the API |
| Technologies | threading, queue, logging |
| Input | Config, camera source |
| Output | Live state object, annotated frame buffer, events, performance metrics |
| Dependencies | 3.1, Phase 2 |
| Implementation | Capture / processor / writer threads (Section 4.2); graceful shutdown; health & performance counters |
| Testing | 1-hour soak test on replay; memory growth; graceful stop |
| Acceptance | Stable for soak duration; no memory leak trend |
| Deliverables | `src/restaurant_ai/pipeline/`, module report |

#### Module 3.3 — FastAPI Backend
| Field | Detail |
|---|---|
| Objective | REST API for tables, occupancy, history, analytics, health (Section 14) |
| Technologies | FastAPI, Pydantic, uvicorn |
| Input | Live state, repositories |
| Output | Documented API (OpenAPI) |
| Dependencies | 3.2 |
| Implementation | Routers per domain; pipeline started in app lifespan; consistent error responses |
| Testing | pytest + `TestClient`; Postman collection |
| Acceptance | All endpoints tested, including error cases |
| Deliverables | `src/restaurant_ai/api/`, `docs/api.md`, module report |

#### Module 3.4 — Live Video in Browser
| Field | Detail |
|---|---|
| Objective | Annotated, privacy-safe live video |
| Technologies | MJPEG (`multipart/x-mixed-replace`), OpenCV face blur from pose face keypoints (I-16) |
| Input | Annotated frame buffer |
| Output | `/stream/{camera_id}` |
| Dependencies | 3.3 |
| Implementation | MJPEG chosen: simplest, works in an `<img>` tag, adequate at low FPS; WebRTC considered only if latency requirements demand it |
| Testing | Stream latency; multiple viewers; blur verified visually |
| Acceptance | Stream visible in browser with overlays; faces blurred |
| Deliverables | Stream route, module report |

#### Module 3.5 — Automatic Table Layout *(new, decision 2026-12-08)*
| Field | Detail |
|---|---|
| Objective | Every camera finds its own tables, seats and capacity, with no drawing and no labelling, and keeps them up to date while it runs (fully automatic, keeps adapting) |
| Technologies | Object model (dining table, chair, couch, bench), the seated-person signal of 2.4–2.6, shapely (Voronoi seats) |
| Input | Object detections every 2 s; seated people every frame |
| Output | A `CameraLayout` (same model as 2.1) used by the whole pipeline; persisted per camera; each version recorded in the database |
| Dependencies | 2.1 model, 2.6, 3.1, 3.2 |
| Implementation | Persistent table tracks (duplicates suppressed, touching pieces joined); places from seated people (outranking furniture) and chairs; capacity = max(places, peak seated at once, 2), never dropping; seats = Voronoi cells around the places; neighbours cut between what each owns (raised-camera bias for stacked tables); seating areas without a table; removal only when unseen and not in use; structural changes at once, moved outlines after holding; engine switches layouts keeping each table's state, party, timers and session |
| Testing | Discovery rules on synthetic detections; engine relayout and restart; API; replay of the stock clips with automatic vs hand-drawn layouts (`scripts/evaluate/evaluate_auto_layout.py`, no labelling) |
| Acceptance | Tables of the stock clips found; occupancy with the automatic layout agrees with the hand-drawn layout; live run on the user's camera |
| Deliverables | `src/restaurant_ai/layout_discovery/`, `config/auto_layout.json`, evaluation script, module report |

#### Module 3.6 — Live Analytics
| Field | Detail |
|---|---|
| Objective | Push live state to the browser |
| Technologies | WebSocket (or SSE) |
| Input | Live state |
| Output | Messages: total people, occupied/empty tables, per-table counts, capacity %, durations, camera status |
| Dependencies | 3.3 |
| Implementation | Push on change + heartbeat every few seconds |
| Testing | Values compared to pipeline state in integration test |
| Acceptance | Dashboard values match pipeline output |
| Deliverables | WS route, module report |

> **Rework (decision 2026-12-09, Section 4.3).** The user builds an ASP.NET Core server from scratch, and Python becomes the pipeline worker. Modules 3.7–3.10 are built in this repository (Python); 3.11–3.15 are built by the user in ASP.NET Core against the contract, with the simulator and conformance checks of 3.8 for testing; 3.16 brings both together. The former 3.7 Dashboard, 3.8 Analytics & alerts and 3.9 Table editor are now 3.13, 3.14 and 3.15, with unchanged content requirements.

#### Module 3.7 — Pipeline Contract *(new)*
| Field | Detail |
|---|---|
| Objective | The one written agreement between Python and ASP.NET Core: what is sent, when, and in which format |
| Technologies | JSON over HTTP and WebSocket; JSON Schema generated from the Pydantic models; semantic versioning |
| Input | Existing models: live state (`/ws/live`), occupancy events, sessions, party-size changes, hourly metrics, camera health, layout versions |
| Output | `docs/pipeline_contract.md`; `contracts/v1/*.schema.json`; example messages |
| Dependencies | 3.1, 3.6 |
| Implementation | Message envelope (`type`, `version`, `id`, `pipeline_id`, `camera_id`, `sent_at`); stable event ids for idempotency; UTC ISO 8601 times; ordering rules per camera; error and acknowledgement format; versioning rules (additive changes = minor version, removals = new major version); shared-key authentication |
| Testing | Schemas regenerated from code in a test (no drift); every example message validates; round-trip of real messages from a stock-clip run |
| Acceptance | Contract reviewed and approved by the user; schemas match the code |
| Deliverables | Contract document, schemas, examples, module report |

#### Module 3.8 — Pipeline Simulator & Contract Kit *(new)*
| Field | Detail |
|---|---|
| Objective | Let the ASP.NET Core side be built and tested on any machine, without a GPU or a camera |
| Technologies | Python (no models loaded); recorded messages |
| Input | A recording of contract messages from a real pipeline run (stock clip); synthetic scenarios |
| Output | `scripts/contract/simulate_pipeline.py`: behaves like a pipeline towards a given ASP.NET Core address (sends events and live state, answers commands); `scripts/contract/check_contract.py`: checks the ASP.NET Core endpoints (acknowledgements, duplicate handling, errors) |
| Dependencies | 3.7 |
| Implementation | Replay at real or faster speed; scenarios: normal service, duplicate and out-of-order sends, a long outage then catch-up, camera offline, layout change; a recording made once on the GPU by the user |
| Testing | Simulator against a fake receiver in the tests; checker against a deliberately faulty receiver |
| Acceptance | Simulator output validates against the schemas; checker finds the planted faults |
| Deliverables | Simulator, checker, recordings (metadata only, no frames), module report |

#### Module 3.9 — Pipeline Bridge: Outbox & Live Link *(new)*
| Field | Detail |
|---|---|
| Objective | Deliver every event and the live state to ASP.NET Core reliably |
| Technologies | Local SQLite (outbox), `httpx`, `websockets` |
| Input | History written by 3.1; live state of 3.6 |
| Output | Events delivered at least once, in order per camera; live state on a WebSocket that the pipeline opens |
| Dependencies | 3.1, 3.6, 3.7 |
| Implementation | Sent-up-to marker per stream in the local database; batches with retry and backoff; stops and resumes cleanly across restarts; live link reconnects by itself and sends a full snapshot on connecting; health shows the backlog and the link state; works unchanged with the local FastAPI when no ASP.NET Core address is configured |
| Testing | Fake receiver: delivery, duplicates, receiver down for minutes, pipeline restart mid-batch, slow receiver; nothing lost or reordered |
| Acceptance | After any outage the receiver's data equals the local history (automatic comparison) |
| Deliverables | `src/restaurant_ai/bridge/`, config, module report |

#### Module 3.10 — Command Channel *(new)*
| Field | Detail |
|---|---|
| Objective | ASP.NET Core can act on the pipeline: needed by the editor (3.15) and operations |
| Technologies | Commands down the live link of 3.9 |
| Input | Commands with ids |
| Output | Replies (done / refused with a reason); the effect visible in the next live state |
| Dependencies | 3.9 |
| Implementation | First commands: set or clear a layout override (validated with the 2.1 schema, versioned), reset automatic layout, take a reference picture (faces blurred), start/stop a camera, report status; each command at most once (ids remembered) |
| Testing | Valid and invalid commands; repeated ids; commands while the camera is offline |
| Acceptance | A layout sent as a command is used by the live pipeline without a restart |
| Deliverables | Command handlers, contract section, module report |

#### Module 3.11 — ASP.NET Core: Ingest & Storage *(starter built here at the user's request, 2026-12-09)*
| Field | Detail |
|---|---|
| Objective | Receive the pipeline's events and live state and store them as the system of record |
| Technologies | ASP.NET Core, EF Core, SQL Server or PostgreSQL (D-12) |
| Input | Contract 3.7 |
| Output | Ingest endpoints; database schema mirroring Section 13 (keyed by branch, camera, table) |
| Dependencies | 3.7, 3.8 |
| Implementation | Idempotent inserts on event id; per-pipeline keys; latest live state kept in memory per camera |
| Testing | `check_contract.py` and the simulator's scenarios (user runs; I review the results) |
| Acceptance | All contract checks pass; after the outage scenario the database equals the simulator's data |
| Deliverables | User's ASP.NET Core project; module report written together |

#### Module 3.12 — ASP.NET Core: Public API, Auth, Live Hub & Video *(built here at the user's request, 2026-12-10)*
| Field | Detail |
|---|---|
| Objective | The API that browsers and other systems use |
| Technologies | ASP.NET Core, ASP.NET Core Identity or JWT, SignalR, YARP |
| Input | Database of 3.11; live state; the pipeline's MJPEG |
| Output | REST routes (the FastAPI routes of 3.3 and `docs/openapi.json` are the reference), users and roles, a SignalR hub with the live state, video passed on behind the login |
| Dependencies | 3.11 |
| Implementation | Same error format as Section 14; authorisation per branch; live updates as in 3.6 |
| Testing | API tests; live values equal to the simulator's; video only for logged-in users |
| Acceptance | Values match the pipeline; no anonymous access |
| Deliverables | User's project; module report |

#### Module 3.13 — Dashboard *(former 3.7; built here at the user's request, 2026-12-10)*
| Field | Detail |
|---|---|
| Objective | Clean, responsive monitoring UI |
| Technologies | The user's choice within ASP.NET Core (D-13) |
| Input | 3.12 REST + SignalR + video |
| Output | Sections: live video, occupancy summary, **table map** (I-13; in the camera's view, no drawing needed), table cards with timers, camera health, history, performance |
| Dependencies | 3.12 |
| Implementation | Colour + icon + text for states (accessible): Empty, Occupied, Away, Needs Cleaning, Unknown, Needs Verification |
| Testing | Manual checklist; desktop + tablet widths |
| Acceptance | All required information visible and live |
| Deliverables | Dashboard, module report with screenshots (kept out of git: they contain video frames) |

#### Module 3.14 — Business Analytics & Alerts *(former 3.8; built here at the user's request, 2026-12-10)*
| Field | Detail |
|---|---|
| Objective | KPIs and actionable alerts (I-14, I-15) |
| Technologies | ASP.NET Core over its database (SQL aggregation) |
| Input | Sessions, events, hourly metrics from the pipeline |
| Output | Turnover per hour, avg dining time by party size, time & seat utilisation, cleaning delay, hourly heatmap, party-vs-table fit; alerts (long occupancy, long Needs Cleaning, camera offline, pipeline link lost) |
| Dependencies | 3.11, 3.13 |
| Implementation | Python keeps computing the per-table hourly figures it already has (3.1); business KPIs and alert rules live in ASP.NET Core |
| Testing | Synthetic sessions with known answers (the simulator can produce them) |
| Acceptance | KPIs match hand-calculated values |
| Deliverables | User's project; module report |

#### Module 3.15 — Layout Editor *(former 3.9; built here at the user's request, with a Settings page, 2026-12-10)*
| Field | Detail |
|---|---|
| Objective | Correct or override the automatic layout of 3.5 in the browser (I-17) |
| Technologies | Canvas UI in ASP.NET Core; commands of 3.10 |
| Input | Reference picture (command), current layout |
| Output | Validated, versioned layout used by the pipeline without a restart |
| Dependencies | 3.10, 3.12 |
| Implementation | Edit → send as a command → pipeline validates (2.1 schema) and applies → new layout version arrives as an event |
| Testing | Invalid polygon refused with a reason; change visible in the live state |
| Acceptance | A table moved in the editor is reflected in live output |
| Deliverables | Editor page, module report |

#### Module 3.16 — System Integration & Final Demonstration *(both; former 3.10)*
| Field | Detail |
|---|---|
| Objective | One integrated system (Python pipeline + ASP.NET Core server), demonstrated on representative footage |
| Technologies | All above |
| Input | Representative footage |
| Output | End-to-end test results; demo recording; final documentation |
| Dependencies | All |
| Implementation | Scenario matrix of Section 15.4; drills: ASP.NET Core down (outbox catches up), pipeline down (camera offline, Unknown), network loss, restarts of either side; auto-start of both services |
| Testing | Full scenario matrix; performance benchmark; automatic comparison of the server's data with the pipeline's local history |
| Acceptance | All Phase 3 criteria met; known limitations documented |
| Deliverables | `reports/phase_reports/final.md`, docs set (Section 17.3) |

**Phase 3 completion criteria:** pipeline runs as a service; video streams; analytics live and correct; history stored in the ASP.NET Core database with nothing lost across outages; dashboard complete; disconnects and restarts of either side handled. → **Final report.**

### PHASE 4 — Future (not in MVP, design-compatible only)

Multi-camera fusion for shared tables (MR-13) · multi-branch deployment (several pipelines feeding one ASP.NET Core server; video across sites, e.g. WebRTC or a relay) · Docker deployment · ONNX/TensorRT optimisation · reservations link (MR-20). (ASP.NET Core integration moved into Phase 3, Section 4.3.)

---

## 11. Dataset Strategy

| Stage | Plan |
|---|---|
| 1. Pre-trained first | COCO-trained YOLO26 detect + pose weights. COCO provides `person`, `chair`, `dining table`, tableware classes and 17 body keypoints. |
| 2. Know COCO's limits | COCO has **no** labels for sitting/standing, staff/customer, table occupancy or seat assignment. These are solved with post-processing (tracking, geometry, rules) — not new detection classes. |
| 3. Collect representative footage | From the target camera(s): busy & quiet periods, day & night, staff serving, people between tables, children, booths, temporary standing. Target ≥ 2–3 h total across ≥ 10 clips. |
| 4. Ground truth | Every 10 s per table: state + seated count (Module 1.7). Posture crops labelled Sitting/Standing/Unknown. Tabletop crops labelled clear/items. |
| 5. Splits | Split **by clip / day**, never by frame (adjacent frames leak). Calibration set (tune thresholds) vs held-out test set (report numbers). |
| 6. Train only on evidence | Custom training is triggered only if a measured gap exists (e.g., person recall < target at the camera angle, posture accuracy < target). Annotation via CVAT or Label Studio. Result compared against pre-trained baseline. |
| 7. Privacy | Footage stays local and git-ignored; no face crops retained; data use agreed with the restaurant. |

If no training is done, the final report will state that pre-trained weights were used and why training was unnecessary.

---

## 12. Model Selection Strategy

| Criterion | How measured |
|---|---|
| Person recall/precision **on our footage** | Labelled frames (1.7) |
| Keypoint usability | % of seated people with hips + knees above confidence threshold |
| Latency / FPS | Mean and p95 over ≥ 50 warm runs at chosen image size |
| Memory | GPU (`torch.cuda.max_memory_allocated`) and process RSS |
| Hardware fit | Must sustain chosen processing FPS with ≥ 30 % headroom |

**Rule:** choose the smallest model whose accuracy on our footage is within tolerance of the best model. Candidates: YOLO26 n/s/m/l/x (detect) and n/s/m (pose). Image size (640 vs 960/1280) is evaluated too — small, distant customers may benefit more from resolution than from model size.

---

## 13. Database Design

SQLite (WAL mode). All timestamps stored in **UTC**; display converted with the configured time zone.

| Table | Key columns | Purpose |
|---|---|---|
| `branches` | id, name, timezone | Multi-branch ready |
| `cameras` | id, branch_id, name, source_ref, status, last_seen_at | Camera registry (no credentials) |
| `config_versions` | id, camera_id, hash, created_at, content_json | Table layouts over time (MR-22) |
| `restaurant_tables` | id, camera_id, label, capacity, group_id, active | Tables |
| `seats` | id, table_id, seat_type, polygon_json | Seats |
| `occupancy_events` | id, table_id, ts, from_state, to_state, people_count, config_version_id, **UNIQUE(table_id, ts, to_state)** | Confirmed transitions (idempotent) |
| `occupancy_sessions` | id, table_id, started_at, ended_at, peak_count, avg_count, away_seconds, unobserved_seconds, cleaning_delay_seconds, flagged | Derived sessions |
| `state_snapshots` | camera_id, ts, state_json | Restart recovery |
| `camera_health` | camera_id, ts, status, fps, latency_ms | Health history |
| `hourly_metrics` | table_id, hour, occupied_seconds, sessions, seat_utilisation | Aggregated analytics |
| `alerts` | id, table_id/camera_id, type, raised_at, cleared_at | Alerts |

---

## 14. API Design (draft)

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/health` | Service + camera status, processing FPS |
| GET | `/api/cameras` | Cameras and connection status |
| GET | `/api/tables` | Table configuration |
| GET | `/api/occupancy/current` | Live state for all tables + totals + capacity |
| GET | `/api/occupancy/tables/{id}` | One table: state, count, durations |
| GET | `/api/history/sessions?table_id&from&to` | Historical sessions |
| GET | `/api/history/events?table_id&from&to` | Transition events |
| GET | `/api/analytics/summary?from&to` | KPIs |
| GET | `/api/alerts` | Active alerts |
| GET/PUT | `/api/config/tables` | Editor read/write (validated, versioned) |
| GET | `/api/metrics/performance` | FPS, latencies, resource use |
| GET | `/stream/{camera_id}` | MJPEG annotated stream |
| WS | `/ws/live` | Live state push |

Errors use one format: `{"error": {"code": "...", "message": "..."}}`. Authentication is out of MVP scope (local network) but recommended before any external exposure.

**From Module 3.7 on (Section 4.3):** this table is implemented by the Python FastAPI as the pipeline's **local** API, and is the reference for the public API that the ASP.NET Core server provides (3.12), with login. Analytics, alerts and the editor (3.14, 3.15) are built in ASP.NET Core; the pipeline's side of the editor is a command (3.10).

---

## 15. Testing Strategy

### 15.1 Test levels

| Level | Scope | Tooling |
|---|---|---|
| Unit | Pure logic: geometry, association, state machine, timers, capacity, scorers | pytest, fake clock |
| Integration | Pipeline on short clips; API with test DB | pytest, `TestClient` |
| Real-footage evaluation | Accuracy against ground truth | Evaluation harness (1.7) |
| Performance | FPS, latency, resources | Benchmark runner |
| Soak / resilience | Long runs, disconnects, restarts | Replay mode + fault injection |

### 15.2 Reporting status labels

Every feature in every report carries exactly one: **Implemented · Unit tested · Integration tested · Tested on real CCTV · Not yet tested.** Untestable items state what is missing, why, what data is needed, and how the test would be run.

### 15.3 Module test report format

| Test ID | Module | Test Scenario | Input | Expected Result | Actual Result | Status | Remarks |
|---|---|---|---|---|---|---|---|
| `T-2.7-001` | 2.7 | Customer away 3 min returns | Fake-clock sequence | Stays one session, state Away→Occupied | *(filled after run)* | Pass/Fail | |

IDs: `T-<module>-<nnn>`.

### 15.4 Real-world scenario matrix

| # | Scenario | Primary modules | Metric |
|---|---|---|---|
| S-01 | Empty restaurant | 1.4, 2.7 | False occupied |
| S-02 | One occupied table | 2.6, 2.7 | State accuracy |
| S-03 | Multiple occupied tables | 2.6 | Per-table accuracy |
| S-04 | Many people at one table | 2.6, 2.8 | Count MAE |
| S-05 | Staff standing near tables | 2.4, 2.5 | False occupied |
| S-06 | Customers walking between tables | 2.3, 2.5 | False occupied |
| S-07 | Customer temporarily standing | 2.7 | No session split |
| S-08 | Partially hidden people | 2.4, 2.8 | False empty |
| S-09 | Adjacent-table seating | 2.6 | Wrong-table rate |
| S-10 | Poor lighting | 1.4, 2.9 | Recall, Unknown rate |
| S-11 | Overlapping people | 2.2, 2.3 | Count MAE, ID switches |
| S-12 | Camera disconnection | 1.3, 2.10 | Timer correctness |
| S-13 | Application restart | 2.10, 3.1 | Session resumed |
| S-14 | Sudden occupancy change | 2.7, 2.8 | Transition delay |
| S-15 | Customer away (restroom) | 2.7 | Away handled |
| S-16 | Table left with dishes | 2.9 | Needs Cleaning detected |
| S-17 | Tables pushed together | 2.6, MR-15 | Merged session |

### 15.5 Task-specific accuracy metrics

Detection: precision, recall, F1, mAP50, mAP50-95 (only if a labelled detection set exists). Posture: sitting accuracy, standing accuracy, Unknown rate. Occupancy: table-state accuracy, false occupied, false empty, per-table count MAE, transition delay (s), false transitions per hour. Tabletop: clear/items accuracy.

---

## 16. Performance Evaluation Strategy

1. **Baseline first** at 1 FPS, chosen model, default image size, before any optimisation.
2. Measure per stage: capture, inference (pose, detector), tracking, logic, annotation, encoding; plus end-to-end latency, CPU %, RAM, GPU utilisation and memory (`psutil`, `torch.cuda`, `nvidia-smi`).
3. Increase to 3 and 5 FPS; keep the lowest FPS that meets tracking and accuracy targets (I-09).
4. Optimise only proven bottlenecks (e.g., FP16, ONNX/TensorRT export, lower tabletop rate).
5. **Accuracy gate:** any optimisation that reduces occupancy accuracy beyond tolerance is rejected.

Results go to `reports/benchmarks/` with hardware details and model versions.

---

## 17. Deployment Strategy

### 17.1 MVP (standalone)
Single machine at the restaurant (ideally with an NVIDIA GPU). `python main.py` starts the pipeline + API; dashboard on the local network. Config in `config/`, secrets in `.env`, DB in `data/`. Logs rotated in `logs/`. Auto-start via Windows Task Scheduler/NSSM (Windows) or systemd (Linux).

### 17.2 Later
Two services on the restaurant machine: the Python pipeline (GPU) and the ASP.NET Core server, each auto-started; the server's database (SQL Server or PostgreSQL) on the same machine or a server. Then: Docker image (CUDA base) for the pipeline · one pipeline per camera group · several branches' pipelines feeding a central ASP.NET Core server.

### 17.3 Final documentation set
Roadmap (this file) · architecture · AI pipeline · dataset documentation · model selection report · installation & environment guide · module documentation · API docs · database schema · test reports · performance benchmarks · known limitations · future improvements.

---

## 18. Risk Register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| No representative footage / labels | High | Critical | Request early (Section 19); public restaurant clips as temporary stand-in, clearly labelled as such |
| Camera angle hides legs → posture fails | High | High | Dwell + seat zone carry the decision; Unknown class; optional classifier |
| No GPU | Medium | High | Nano/small models; lower FPS (occupancy tolerates 1–3 FPS); ONNX on CPU |
| Tracking breaks at low FPS | Medium | Medium | FPS study; seat-level dwell tolerant to ID switches |
| Tabletop detection weak (small objects) | Medium | Medium | Reference-image difference fallback; Needs Verification |
| Privacy/legal objections | Low–Medium | High | Blur, metadata only, retention policy, restaurant agreement |
| Scope creep from added modules | Medium | Medium | Nice-to-have modules (3.14, 3.15, parts of 3.13) can be deferred without blocking the core |
| Contract drift between Python and ASP.NET Core | Medium | High | Schemas generated from the Python code and checked in tests (3.7); version numbers; `check_contract.py` run on every ASP.NET Core change (3.8) |
| Events lost while ASP.NET Core is down | Medium | High | Outbox in the local SQLite, at-least-once delivery with ids, automatic comparison after outages (3.9, 3.16) |
| ASP.NET Core side not ready blocks end-to-end testing | Medium | Medium | Simulator lets it be built without the pipeline (3.8); the local FastAPI keeps the pipeline testable on its own |
| Two services to deploy and keep running | Medium | Medium | Health on both sides; pipeline link state visible; auto-start for both (3.16) |

---

## 19. Open Decisions Requiring Approval

| # | Decision | Recommendation |
|---|---|---|
| D-01 | Approve this roadmap including all 17 improvements | Approve |
| D-02 | Hardware: GPU model / CPU / RAM of dev and target machines | Needed before Module 1.2 |
| D-03 | Footage source and permission to use it | Needed before Module 1.4 |
| D-04 | Who labels ground truth (and how much time) | ~2 h of labelling for Phase 1–2 baseline |
| D-05 | Restaurant max capacity, opening hours, time zone | Needed for 1.6 and 2.10 |
| D-06 | Away grace period and cleaning SLA defaults | 5 min / 10 min |
| D-07 | Data retention period | Events 12 months, aggregates indefinitely |
| D-08 | Staff definition (positional vs uniform) | Positional in MVP |
| D-09 | Move `YOLO26/notebook.ipynb` into `notebooks/phase1/` and initialise git | Approve |
| D-10 | Thigh-to-torso reference video (Module 2.4) | Please share link or summary |
| D-11 | Architecture for the server side | **Decided 2026-12-09:** Option B, ASP.NET Core server built by the user, Python pipeline worker (Section 4.3) |
| D-12 | ASP.NET Core database | SQL Server (Express is free) if the company uses Microsoft tools, else PostgreSQL; EF Core either way |
| D-13 | Dashboard technology | User's choice (Razor Pages + JavaScript, Blazor, or a separate React/Angular app); the requirements of 3.13 are the same |
| D-14 | Contract format | **Decided 2026-12-09:** JSON over HTTP/WebSocket with JSON Schema; gRPC/Protobuf possible later as a new contract version |
| D-15 | Connection direction | **Decided 2026-12-09:** the pipeline opens the connections to ASP.NET Core (works behind a router, one address to configure); video in the MVP from the pipeline on the local network |

---

## 20. Status Tracker

| Module | Status |
|---|---|
| Requirements analysis & roadmap | **Completed — approved 2026-12-02** |
| 1.1 Environment setup | **Completed** — [report](../reports/module_reports/1.1_environment.md) |
| 1.2 Model selection | **Completed (provisional — public footage)** — [report](../reports/module_reports/1.2_model_selection.md) |
| 1.3 Video ingestion & replay | **Completed** — [report](../reports/module_reports/1.3_video_ingestion.md) |
| 1.4 People detection | **Completed (provisional — public footage)** — [report](../reports/module_reports/1.4_people_detection.md) |
| 1.5 People counting | **Completed (provisional — public footage; target: MAE ≤ 0.5, ≥ 90 % within band on restaurant footage)** — [report](../reports/module_reports/1.5_people_counting.md) |
| 1.6 Capacity readout | **Completed** (no capacity assumed; derived from tables/seats from 2.1) — [report](../reports/module_reports/1.6_capacity_readout.md) |
| 1.7 Evaluation harness | **Completed** — [report](../reports/module_reports/1.7_evaluation_harness.md) |
| 2.1 Table, seat & zone mapping | **Completed** (stock footage) — [report](../reports/module_reports/2.1_table_mapping.md) |
| 2.2 Duplicate removal | **Completed** (stock footage; pose-aware, enabled) — [report](../reports/module_reports/2.2_duplicate_removal.md) |
| 2.3 Tracking & dwell time | **Completed** (stock footage; 3 FPS; stationary threshold provisional) — [report](../reports/module_reports/2.3_tracking_dwell.md) |
| 2.4 Sitting / standing | **Completed** (stock footage; rules, classifier not triggered) — [report](../reports/module_reports/2.4_posture.md) |
| 2.5 Staff & non-customer filtering | **Completed** (stock footage; few staff in the clips) — [report](../reports/module_reports/2.5_staff_filter.md) |
| 2.6 Seat association & people per table | **Completed** (stock footage; derived ground truth, no new labelling) — [report](../reports/module_reports/2.6_seat_association.md) |
| 2.7 Table state machine | **Completed** (logic + scenario and stock-clip replays; timers = plan defaults) — [report](../reports/module_reports/2.7_table_state_machine.md) |
| 2.8 Locked occupancy count | **Completed** (logic + scenario and stock-clip evaluation) — [report](../reports/module_reports/2.8_locked_count.md) |
| 2.9 Tabletop analysis & needs cleaning | **Completed** (stock footage; learned table setting; reference difference measured, off) — [report](../reports/module_reports/2.9_tabletop.md) |
| 2.10 Timers & session history | **Completed** (stock footage; restart and disconnect tested, incl. live restart) — [report](../reports/module_reports/2.10_timers_history.md) |
| Phase 2 report | **Approved 2026-12-07** — [report](../reports/phase_reports/phase2_report.md) |
| 3.1 Database layer | **Completed** (stock footage; restart verified in the live pipeline) — [report](../reports/module_reports/3.1_database.md) |
| 3.2 Pipeline runtime service | **Completed** (approved 2026-12-08; soak failed marginally on native memory, no Python/GPU leak; run-time memory-growth check) — [report](../reports/module_reports/3.2_runtime_service.md) |
| 3.3 FastAPI backend | **Completed** (approved 2026-12-08; live GPU runs: stock clip and webcam; selectable camera sources) — [report](../reports/module_reports/3.3_fastapi_backend.md) |
| 3.4 Live video in browser | **Completed** (approved 2026-12-08; GPU: 3 FPS to 3 viewers, frame age 0.1–0.3 s; blur checked; stock clip, webcam and phone camera) — [report](../reports/module_reports/3.4_live_video.md) |
| 3.5 Automatic table layout | **Completed** (approved 2026-12-09; stock clips: table states 98.5 % / 100 % in agreement with the hand-drawn layouts; live phone tests, held still and by hand: layout follows small camera moves, capacity from chairs seen at once) — [report](../reports/module_reports/3.5_auto_layout.md) |
| 3.6 Live analytics (push) | **Completed** (approved 2026-12-09; WebSocket `/ws/live`: full state on change plus a 5 s heartbeat; equal to the pipeline and REST in the integration test; phone camera: table changes pushed, state 0.2–0.5 s old when sent) — [report](../reports/module_reports/3.6_live_push.md) |
| Phase 3 rework for ASP.NET Core (Option B) | **Approved 2026-12-09** (Section 4.3; modules 3.7–3.16; D-14 JSON + schemas, D-15 pipeline opens the connections) |
| 3.7 Pipeline contract | **Completed** (approved 2026-12-09; `docs/pipeline_contract.md`; schemas generated from the code in `contracts/v1/`; real history converted and validated) — [report](../reports/module_reports/3.7_pipeline_contract.md) |
| 3.8 Simulator & contract kit | **Completed** (approved 2026-12-09; recording made on the CPU; simulator with 6 scenarios; 14-check checker; reference server; checker finds all 8 planted faults) — [report](../reports/module_reports/3.8_contract_kit.md) |
| 3.9 Pipeline bridge | **Completed** (approved 2026-12-09; change log by database triggers, existing history queued; sender resumes from the confirmed position; live link; off until your server exists) — [report](../reports/module_reports/3.9_pipeline_bridge.md) |
| 3.10 Command channel | **Completed** (approved 2026-12-09; all contract commands on the running cameras; layout from the server reaches the live output end to end; live check optional) — [report](../reports/module_reports/3.10_command_channel.md) |
| 3.11 ASP.NET Core ingest & storage (`server/`) | **Completed** (approved 2026-12-10; .NET 10, EF Core + SQLite; passes all 14 contract checks and every simulator scenario with an exact database match; real pipeline → server with a layout command) — [report](../reports/module_reports/3.11_server_ingest.md) |
| 3.12 Public API, login, live hub, video (`server/`) | **Completed** (approved 2026-12-10; cookie login, roles and branches; `/api/v1`; SignalR `/hubs/live`; video behind the login; real pipeline end to end) — [report](../reports/module_reports/3.12_public_api.md) |
| 3.13 Dashboard (`server/RestaurantServer/wwwroot`) | **Completed** (approved 2026-12-10; sign-in, live summary, video, table map, table cards with timers, health, today's history, users; tested in headless Edge at 3 widths; live with your phone camera 2026-12-10, the whole chain 3.7–3.13 working) — [report](../reports/module_reports/3.13_dashboard.md) |
| 3.14 Analytics & alerts (`Api/Analytics.cs`, `Api/Alerts.cs`, `analytics.html`) | **Completed** (approved 2026-12-10; KPIs match hand-calculated values; alerts raised and cleared, including a real outage end to end; existing database kept) — [report](../reports/module_reports/3.14_analytics_alerts.md) |
| 3.15 Layout editor and Settings (`editor.html`, `settings.html`, `Api/Layouts.cs`, `Api/Settings.cs`) | **Completed** (approved 2026-12-10; a table moved through the server changes the live output of the real pipeline; invalid layouts refused with a reason; alert settings changed in the browser) — [report](../reports/module_reports/3.15_layout_editor_settings.md) |
| 3.15b MVC structure, SQL Server, theme (`server/`) | **Completed** (approved 2026-12-10, your request before 3.16; controllers and Razor views with clean addresses; SQL Server LocalDB with EF Core migrations, decision D-12 for development; one-time copy of the SQLite history; Tailwind CSS light/dark theme; every earlier test passes unchanged) — [report](../reports/module_reports/3.15b_mvc_sqlserver_theme.md) |
| 3.16 System integration & demo | **Completed** (approved 2026-12-11; 5 outage drills with an exact comparison of server and pipeline, 3 runs; two run-revision bugs fixed; comparison tool; auto-start of both services; benchmark and demonstration tools; final documents) — [report](../reports/module_reports/3.16_system_integration.md) |
| 4.1 Processing rate | **Completed** (approved 2026-12-15, checked live on the dashboard; 3 → 10 FPS on every camera; live picture 2–3 → 10 pictures per second, 0.13 s old; 30-min soak passed; label-free accuracy at 10 FPS equal to or better than 3 FPS; no model changed) — [report](../reports/module_reports/4.1_processing_rate.md) |
| 4.2 Plates: has food or empty | **Completed** (approved 2026-12-19, checked live on the phone camera; own plate detector and has-food / empty classifier trained on public photos; classifier 96.5 % sharp / 93.0 % far on 431 crops checked by eye; detector round 2 (cleaned labels) 82.1 % precision / 71.5 % recall on cleaned test photos, about 80 % recall on dining plates by eye; plates per table and seat every 2 s, 3 agreeing readings to change; 7 public clips checked by eye; 30-min soak at 10 FPS passed) — [report](../reports/module_reports/4.2_plates.md) |
| Phase 4 items | Future |

**Next step after approval:** Module 1.1 — Environment Setup.
