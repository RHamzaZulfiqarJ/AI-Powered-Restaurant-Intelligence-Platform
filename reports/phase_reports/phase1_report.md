# Phase 1 Report — Computer Vision Foundation

| | |
|---|---|
| **Phase** | 1 — Python foundations, YOLO detection, counting, capacity, evaluation |
| **Period** | 2026-12-02 → 2026-12-04 |
| **Status** | **All 7 modules completed** — validated on **public stand-in footage only**; no restaurant CCTV has been tested yet |
| **Commits** | `ad3dadf` 1.1 · `1254c62` 1.2 · `b237500` 1.3 · `95044b3` 1.4 · `d659786` 1.5 · `3d4b0d9` 1.6 · `64afe70` 1.7 (local; not pushed) |

---

## A. Completed work

### Modules

| Module | What it delivers | Report |
|---|---|---|
| 1.1 Environment | Reproducible `yolo26` env (Python 3.12, torch CUDA 13.0, Ultralytics 8.4), isolation from user site-packages, environment checks, logging, settings, quality gates (ruff, mypy --strict, pytest, pre-commit) | [1.1](../module_reports/1.1_environment.md) |
| 1.2 Model selection | 32 YOLO26 variants benchmarked for speed and accuracy. Selected **`yolo26s-pose@960`** (detection + keypoints in one model) with a fallback model. SHA-256-verified weights. CPU pinning to P-cores (3.5× lower latency) | [1.2](../module_reports/1.2_model_selection.md) |
| 1.3 Ingestion & replay | Camera reader for RTSP / file / webcam: always delivers the newest frame, reconnects with backoff, keeps credentials out of logs. Replay timestamps run on video time. Fixed-rate throttle | [1.3](../module_reports/1.3_video_ingestion.md) |
| 1.4 People detection | Detection CLI → annotated video, per-frame JSONL log, summary. **Faces anonymised by default** (pose head regions + YuNet + low-confidence candidates). Verified video codec, explicit shutdown order | [1.4](../module_reports/1.4_people_detection.md) |
| 1.5 People counting | Count rule + **2 s rolling median** on the time axis; video header shows `People: smoothed (raw)` | [1.5](../module_reports/1.5_people_counting.md) |
| 1.6 Capacity readout | Capacity status (available / nearly full / full / **over capacity**, flagged rather than clipped / unknown), colour-coded badge, per-camera capacity, **no capacity assumed** | [1.6](../module_reports/1.6_capacity_readout.md) |
| 1.7 Evaluation harness | Labelling tool (counts, boxes, table states), validated ground-truth formats, scorers (counts, precision/recall, table states incl. transition delay), runner with SHA-256 provenance | [1.7](../module_reports/1.7_evaluation_harness.md) |

### Files

44 tracked source files under `src/restaurant_ai/` (~4 350 lines). Packages: `core`, `camera`, `detection`, `annotation`, `occupancy`, `analytics`, `evaluation`. Also 23 test files (~2 400 lines), 9 scripts, 5 executed evidence notebooks, and 7 module reports with benchmark evidence. Configuration is versioned and validated JSON in `config/`: `models`, `cameras`, `privacy`, `counting`, `settings`. Secrets live only in `.env`.

### Technologies

Python 3.12 · PyTorch 2.14 (CUDA 13.0) · Ultralytics 8.4 / YOLO26 pose · OpenCV 5.1 (FFmpeg, YuNet face detector) · NumPy · SciPy · Pydantic 2 · pytest · ruff · mypy --strict · Jupyter.

---

## B. Testing results

### Tests executed

| Level | Count | Result |
|---|---|---|
| Unit tests | 243 | **243 passed** (repeated runs; no flaky tests observed) |
| Integration tests (real models, GPU, real video, unreachable RTSP) | 11 | **11 passed** (user terminal) |
| Environment tests | 7 | Passed (Module 1.1) |
| Soak test (30 min + 10 min replay with live inference) | 2 | Passed: no lag or memory growth |
| Static analysis | ruff, mypy --strict (44 files) | Clean |

### Measured performance (public footage, RTX A2000 Laptop 8 GB, CPU pinned to P-cores)

| Measure | Value | Source |
|---|---|---|
| Selected model, isolated benchmark (1080p input) | 18.9 ms mean / 23.4 ms p95 | 1.2 |
| Detection in full pipeline (with YuNet competing for CPU) | 25–44 ms mean; p95 31–55 ms | 1.4 |
| Annotation + face anonymisation (YuNet, CPU) | 41–99 ms per frame | 1.4 |
| End-to-end live lag at 5 FPS (10-min soak) | 55 ms mean / 112 ms p95 | 1.3 |
| Offline export throughput (1080p, every frame, anonymised) | 6.6–6.7 FPS (13.6–13.9 FPS at 720p) | 1.4, 1.6 |
| **Detection precision / recall** (15 human-labelled frames, 94 people, IoU 0.5) | **P 1.00 (upper bound) / R 0.87 / F1 0.93** | 1.7 |
| Count accuracy, labelled frames (14) | Raw 13/14 (MAE 0.07); smoothed 12/14 (MAE 0.14) | 1.5 |
| Count flicker, raw → smoothed | 808 → 48 /min and 1 403 → 93 /min (15–17× less) | 1.5 |
| Faces still found by an independent checker after anonymisation | 2 / 107, 0 / 57, 4 / 294 (≥ 98.6 % removed) | 1.4 |
| False people on empty frames | 0 (6 empty frames × 32 model variants) | 1.2 |
| Exit crash (video writing) | 3–6 / 10 before the fix → **0 / 10** after | 1.4 |

### Verification level (as required by Section 11)

| Level | Status |
|---|---|
| Implemented | All Phase 1 modules |
| Unit tested | All Phase 1 modules |
| Integration tested | Detection, pose, camera ingestion (file + failing RTSP), shutdown |
| Tested on public footage | All modules: 3–5 Mixkit stock clips |
| **Tested on real restaurant CCTV** | **Nothing yet.** No footage available |
| Not yet tested | Live RTSP camera; webcam source; multi-hour soak; multi-camera |

### Known limitations

1. **All accuracy figures come from public stock footage**: 15 box-labelled frames and 14 count-labelled frames, on 3 clips. They show the pipeline works. They are not the system's accuracy in your restaurant.
2. **Recall misses small, distant and edge-cut people** (12 of 94 people missed, 7 of them far away). Precision 1.00 is an upper bound, because labels started from the model's boxes.
3. **Counts in crowded scenes still flicker** (~93 changes per minute after smoothing). Tracking (2.3) is the structural fix.
4. **YuNet face detection is CPU-heavy** and slows detection about 2× through contention. It's fine for exports; the live-stream policy is deferred to 3.4.
5. **Laptop performance varies run to run**: one day ran about 1.5× slower across all measurements. Benchmarks for the live budget must record the power mode and run on mains power.
6. Staff are counted as people until 2.5. A camera counts only what it sees.

---

## C. Issues and improvements

### Bugs discovered and fixed (selection; full lists in the module reports)

| Area | Bug | Severity |
|---|---|---|
| 1.3 | Password containing `@` partially leaked into logs | **Security**, fixed |
| 1.3 | Reopening a recording restarted at frame 0, so time went backwards | High, fixed |
| 1.3 | Throttle drift (2 FPS became 1.92); biased FPS metric; 15.6 ms clock resolution on Windows | Medium, fixed |
| 1.4 | Profile faces not anonymised (18 visible faces left on one clip) | **Privacy**, fixed |
| 1.4 | OpenCV silently substituted video codecs | Medium, fixed (codec read back from the file) |
| 1.4 | Intermittent segfault at process exit | High, fixed by ordered shutdown (0/10 after) |
| 1.7 | Labelling tool silently discarded drawn boxes | High (data loss), fixed |
| 1.7 | Evaluation runner crashed on a Windows console | Medium, fixed |

### Technical challenges

- **Windows CPU scheduling:** unpinned runs landed on efficiency cores and were 3.5× slower. Solved with a configurable CPU affinity; the invalid benchmark is kept as evidence.
- **YOLO26 dual head:** the NMS-free head produced 113 duplicate pairs (the same seated person detected twice), so the NMS head was selected.
- **Native-library teardown order** (FFmpeg / Media Foundation / CUDA): narrowed down by experiment and fixed by design, though the exact component was not pinpointed.

### Improvements required (recommended)

1. **Restaurant footage is the most important missing input.** Every threshold (confidence, smoothing window, anonymisation) and the model choice are provisional until measured on it.
2. **Recall on distant people:** re-evaluate `imgsz 1280` and the `yolo26m-pose` fallback on restaurant footage before Phase 2 tuning. *(Would need GPU benchmark runs by you, no training.)*
3. **Box labels without prefill** for part of the restaurant evaluation, to remove labelling bias.

### Unresolved decisions

| Decision | Status |
|---|---|
| Live-stream face anonymisation policy (YuNet on/off) given the latency budget | Deferred to Module 3.4 |
| Restaurant capacity | **Decided:** none assumed; per venue or camera, derived from tables/seats from 2.1 |
| Count acceptance target | **Decided:** MAE ≤ 0.5 and ≥ 90 % within band, on restaurant footage |
| Real camera access (RTSP URL, resolution, frame rate) | Open — needed for a live test |
| H.264 encoder (OpenH264 DLL) for smaller, standard exports | Open — current FFmpeg fallback works |

---

## D. Current project status

| Module | Status |
|---|---|
| 1.1 Environment setup | **Completed** |
| 1.2 Model selection | **Completed** (provisional: public footage) |
| 1.3 Video ingestion & replay | **Completed** (real RTSP camera not yet tested) |
| 1.4 People detection | **Completed** (provisional: public footage) |
| 1.5 People counting | **Completed** (provisional; target agreed) |
| 1.6 Capacity readout | **Completed** |
| 1.7 Evaluation harness | **Completed** |
| 2.1 – 2.10 | Pending |
| 3.1 – 3.9 | Pending |

Nothing is blocked by code. **Real-footage validation of Phase 1 is blocked on restaurant footage.**

---

## E. Next phase plan — Phase 2: Table identification & occupancy intelligence

**Why:** Phase 1 counts people in the whole view. The product's core value is **per-table** occupancy, durations and turnover. That needs tables and seats, stable identities over time, sitting versus standing, staff exclusion, and a state machine that does not flicker.

| Module | Delivers | Depends on | Acceptance (from plan) |
|---|---|---|---|
| 2.1 Table, seat & zone mapping | Click-to-draw polygon tool; validated `tables.json` / `zones.json`; **derived capacity** for 1.6 | 1.3 | All tables of the test camera configured and visually verified |
| 2.2 Duplicate removal (verify-first) | Only as much de-duplication as measured to be needed | 1.4 | Duplicate rate and effect on counts reported; no loss of real people |
| 2.3 Tracking & dwell time | Stable person IDs, velocity, dwell | 2.2 | Processing FPS chosen with evidence; ID switches documented |
| 2.4 Sitting / standing | Sitting / Standing / Unknown from pose keypoints | 1.2, 2.3 | Per-class accuracy and Unknown rate reported |
| 2.5 Staff & walker filtering | Exclude non-customers from table counts | 2.1, 2.3 | Staff-near-table false-occupied rate reported |
| 2.6 Seat association | Each seated person → exactly one seat and table | 2.1, 2.4, 2.5 | No double assignment; per-table count accuracy |
| 2.7 Table state machine | Empty / Occupied / Away / Needs Cleaning / Unknown / Needs Verification, asymmetric timings | 2.6, 2.9 | All transition tests pass; false transitions on real clips reported |
| 2.8 Locked occupancy count | Stable per-table count that still updates on real change | 2.7 | No permanently wrong locked count |
| 2.9 Tabletop analysis | Objects left on the table → Away / Needs Cleaning | 2.1 | Tabletop accuracy; cleaning-delay metric |
| 2.10 Timers & session history | Durations, sessions, restart-safe | 2.7, 2.8 | Timers correct; restart resumes the session |

**Expected deliverables:** packages `table_mapping`, `tracking`, `posture`, `occupancy` (states/sessions), config schemas, tests, module reports, and evidence notebooks.

**Testing criteria:** table-state labels every 10 s with the 1.7 tool, scored with `score_table_states` (accuracy, false occupied/empty, transition delay). Phase 2 ends with "table occupancy accuracy reported on **real footage**".

**Inputs needed from you for Phase 2:**

| Need | Why | When |
|---|---|---|
| **Restaurant CCTV clips** (ideally 2–3 × 30–60 min, quiet and busy periods, the real camera angle) | Table mapping, tuning, and the Phase 2 acceptance on real footage. Public clips have no fixed tables seen over time | Before 2.1 if possible; at the latest before 2.7 |
| Floor plan or table list with seat counts (any restaurant you have access to) | Table/seat mapping and derived capacity | 2.1 |
| ~1 h of your labelling per real clip (table states every 10 s) | Ground truth for Phase 2 acceptance | During 2.6 – 2.7 |
| GPU runs (you run them; I provide the commands) | Tracking FPS selection, posture evaluation | 2.3 – 2.4 |

No model training is planned for Phase 2. An optional posture classifier (2.4) is trained only if keypoint rules prove insufficient. If so, I'll give you the training command and its expected cost first.

**Recommendation:** Phase 2 can start on public footage: 2.1 and 2.2 can be built and tested there. But at least one restaurant clip is needed before 2.3, so that the tracking/FPS choice and all later thresholds are tuned on real conditions rather than stock video.

---

## F. Approval

Phase 1 is complete. **I am stopping here and will not start Phase 2 until you approve.**

Nothing in Phase 1 needs fixing before Phase 2. The open items are about validation on restaurant footage, not missing functionality. Please confirm:

1. Approval to start **Phase 2** (beginning with Module 2.1).
2. Whether restaurant footage can be provided, and roughly when.
3. Whether to push the 7 local commits to GitHub (nothing has been pushed yet).

### Decision (2026-12-04)

- **Phase 2 approved.**
- **No restaurant footage will be available until final production.** All Phase 2 and Phase 3 development and testing uses public stock clips, labelled with the Module 1.7 tool. Every report states this explicitly. Re-validation on the deployment camera (thresholds, model choice, accuracy targets) becomes a **production-readiness gate** for the final release.
- Pushing to GitHub: not now; commits stay local.
