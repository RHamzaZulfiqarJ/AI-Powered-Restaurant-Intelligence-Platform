# AI Pipeline

This document explains how the Python pipeline turns camera frames into per-table occupancy, for an engineer new to the project. Each camera is read in its own thread. The newest frame is processed 10 times per second: YOLO26 pose detection, duplicate removal, ByteTrack tracking, sitting/standing rules, staff filtering and seat assignment. The result feeds a per-table state machine (Empty, Occupied, Away, Needs Cleaning, with Unknown and Needs Verification overlays), a locked party size, tabletop checks, plates (has food or empty), timers and session history. Tables are found automatically (YOLOE-26s-seg plus the COCO detector) unless a hand-drawn layout exists. Faces are blurred in every frame that leaves the process. History goes to a local SQLite database. An outbox in that database feeds a bridge to the ASP.NET Core server. **Every number below was measured on public stock footage. None of it is restaurant CCTV.** All accuracy figures are provisional until the pipeline is re-validated on the deployment camera (phase_reports/phase1_report.md, decision 2026-12-04).

All report paths below are relative to `reports/`. Configuration files are in `config/`.

## 1. Flow

```text
 camera (file / webcam / RTSP)                      config/cameras.json
   │  capture thread: newest frame only, reconnect with backoff
   ▼
 people detection  yolo26s-pose @960, conf 0.25     config/models.json
   │                  └─► face blurring (pose heads + candidates + YuNet) ─► live JPEG / exports
   ▼
 duplicate removal (pose-aware)                     config/dedup.json
   ▼
 tracking (ByteTrack) + dwell, 10 FPS               config/tracking.json
   ▼
 posture: sitting / standing / unknown              config/posture.json
   ▼
 staff and non-customer filter                      config/staff_filter.json
   ▼
 seated decision + seat association (Hungarian)     config/association.json
   │        ▲
   │        └── table layout: hand-drawn (config/layouts/) or automatic (config/auto_layout.json)
   ▼
 table state machine ◄── tabletop items (yolo26s @960, every 5 s)   config/table_states.json, config/tabletop.json
   │   + locked occupancy count
   │   plates per table: has food / empty (own detector + classifier, every 2 s)   config/plates.json
   ▼
 timers and sessions ─► SQLite history (data/db/history.sqlite) ─► outbox ─► bridge ─► ASP.NET Core server
                                        config/service.json             config/bridge.json
```

The per-frame logic lives in one engine (`pipeline/engine.py`, `CameraEngine`). The command-line tool and the long-running service run the same code (module_reports/3.2_runtime_service.md).

## 2. Stages at a glance

| Stage | Module | Key config | Headline number (stock footage) | Source |
|---|---|---|---|---|
| Ingestion | 1.3 | `cameras.json` | End-to-end lag 55.0 ms mean / 112.4 ms p95 at 5 FPS, 10-min soak | module_reports/1.3_video_ingestion.md |
| Detection | 1.2, 1.4 | `models.json` | Precision 1.00 (upper bound) / recall 0.87 on 15 labelled frames | benchmarks/evaluation/public_mixkit.md |
| Face blurring | 1.4, 3.4 | `privacy.json` | Faces still found after blurring: 2 / 107, 0 / 57, 4 / 294 | benchmarks/face_blur_check.md |
| Duplicate removal | 2.2 | `dedup.json` | 22 of 8 269 detections removed, 0 real people lost | module_reports/2.2_duplicate_removal.md |
| Tracking | 2.3 | `tracking.json` | Track coverage 0.92 / 0.99 / 0.92 at 3 FPS | benchmarks/fps_study.md |
| Posture | 2.4 | `posture.json` | Decided precision 0.952, Unknown 73 % (230 people) | benchmarks/posture_eval.md |
| Staff filter | 2.5 | `staff_filter.json` | 0 / 214 customers excluded; staff near a table counted 0 / 2 | benchmarks/staff_filter_eval.md |
| Seat association | 2.6 | `association.json` | Per-table seated count MAE 0.32 (0.00 on the real-time clip) | benchmarks/association_eval.md |
| Table states | 2.7 | `table_states.json` | 0 false transitions per hour, light and moderate synthetic noise | benchmarks/table_states_eval.md |
| Locked count | 2.8 | `table_states.json` | 100 % settled accuracy under light synthetic noise | benchmarks/locked_count_eval.md |
| Tabletop | 2.9 | `tabletop.json` | Needs Cleaning detected in 100 % of synthetic sessions | benchmarks/tabletop_eval.md |
| Timers, sessions | 2.10 | `settings.json` (time zone) | 60 s outage counted as 60.3 s unobserved; sessions resumed | benchmarks/timers_eval.md |
| Plates | 4.2 | `plates.json` | Classifier 96.5 % sharp / 93.0 % far; detector r2 82.1 % precision / 71.5 % recall on cleaned test photos (about 80 % recall on dining plates by eye) | module_reports/4.2_plates.md |
| Automatic layout | 3.5 | `auto_layout.json` | State agreement 98.5 % with the hand-drawn layout (clip 4385) | benchmarks/auto_layout_eval.md |
| History, bridge | 3.1, 3.9 | `service.json`, `bridge.json` | Replaying all events adds 0 rows; event handover p50 about 2 µs | benchmarks/database_eval.md |

## 3. Camera ingestion (Module 1.3)

**What it does.** `CameraReader` runs a capture thread per camera. It always hands over the newest frame and drops the rest. It reconnects with exponential backoff and reopens a stream after repeated read failures. RTSP URLs come only from `.env` and are masked in logs (module_reports/1.3_video_ingestion.md).

**Sources** (`config/cameras.json`):

| `camera_id` | Type | Default | Notes |
|---|---|---|---|
| `cam01` | `file` | enabled | Replays `data/raw/public_mixkit/mixkit_4385-1080.mp4`, `loop: true`, `realtime: true` |
| `webcam` | `webcam` | disabled | `index: 0` |
| `ipcam` | `rtsp` | disabled | URL from `RAI_CAMERA_IPCAM_URL` in `.env`, TCP transport |

All three use `processing_fps: 10.0` (3.0 until Module 4.1; module_reports/4.1_processing_rate.md). Reconnect: 1 s initial delay, doubling up to 30 s, 10 % jitter, no attempt limit, reopen after 5 consecutive read failures.

**Looping replays.** A recorded file is stamped with video time (`start_time + position in video`). Time keeps increasing across loops and reopens. So a replay at 8× gives the same timestamps as watching live, and timers can be tested fast (module_reports/1.3_video_ingestion.md).

**Measured** (module_reports/1.3_video_ingestion.md, benchmarks/soak_camera.md):
- Frame pickup latency p95 1.1 ms.
- End-to-end lag 55.0 ms mean, 112.4 ms p95, 127.8 ms max, no growth over 10 minutes (at 5 FPS, the rate before 2.3 chose 3 FPS).
- A real RTSP camera was not tested in 1.3, only an unreachable RTSP endpoint. A webcam and a phone camera over Wi-Fi were later run live in 3.4 (module_reports/3.4_live_video.md).

## 4. People detection (Modules 1.2, 1.4)

**What it does.** One pose model gives person boxes and 17 keypoints per person. The keypoints are reused by posture, duplicate removal and seat anchoring, so no second model is needed (module_reports/1.2_model_selection.md).

**Models** (`config/models.json`, weights hashed in `models/manifest.json`):

| Role | Weights | Image size | Confidence | Other |
|---|---|---|---|---|
| People (primary) | `yolo26s-pose.pt` | 960 | 0.25 | NMS IoU 0.5, person class only, FP32 |
| People (fallback) | `yolo26m-pose.pt` | 960 | 0.25 | FP16 |
| Tabletop and furniture objects | `yolo26s.pt` | 960 | 0.1 (logging) | all COCO classes |
| Tables, open vocabulary | `yoloe-26s-seg.pt` | 960 | 0.15 | in `auto_layout.json` |

The selected status in `models.json` is "provisional - validated on public stand-in footage only".

**Why this model.** 32 YOLO26 variants were benchmarked. The rule was "the smallest model within tolerance of the best". The NMS head was chosen over the NMS-free head because the NMS-free head produced 113 duplicate person pairs (the same seated person twice) against 0 (module_reports/1.2_model_selection.md).

**Measured:**

| Measure | Value | Source |
|---|---|---|
| Isolated speed, 1080p input, P-cores pinned | 19.2 ms mean / 22.3 ms p95, 127 MB peak GPU | module_reports/1.2_model_selection.md |
| Count accuracy, 20 AI-labelled frames | 0.95 (MAE 0.05) | module_reports/1.2_model_selection.md |
| False people on 6 empty frames | 0 (all 32 variants) | module_reports/1.2_model_selection.md |
| Box precision / recall / F1, 15 frames of 4385, 94 people, IoU 0.5 | 1.00 / 0.872 / 0.932 | benchmarks/evaluation/public_mixkit.md |
| Detection time in the full pipeline (YuNet on) | 25.2–44.0 ms mean | module_reports/1.4_people_detection.md |

Precision 1.00 is an upper bound: the box labels started from the model's boxes. The 12 misses are 7 small, distant people, 2 cut by the frame edge and 3 partly hidden (module_reports/1.4_people_detection.md). mAP was not measured (module_reports/1.2_model_selection.md).

Windows put the process on efficiency cores and made inference 3.5× slower. `RAI_CPU_AFFINITY` pins it to performance cores (phase_reports/phase1_report.md).

## 5. Privacy: face blurring (Modules 1.4, 3.4)

**What it does.** Before anything is drawn, each person's head region is pixelated. The region is the union of a face box from pose keypoints and a head estimate from the box. Low-confidence person candidates (0.05 to 0.25) are also blurred but never counted. YuNet (OpenCV, SHA-256-pinned, in `models/privacy/`) catches faces the pose model missed (module_reports/1.4_people_detection.md).

`config/privacy.json`: `method: pixelate`, `candidate_conf: 0.05`, YuNet `enabled: true`, `score_threshold: 0.6`.

**Live stream rules** (module_reports/3.4_live_video.md):
- Frames reach the browser only through the render path, which blurs first.
- If blurring fails, no frame is published (fail closed). Analysis continues.
- Frames are rendered only while someone watches (`render_without_viewers: false` in `service.json`).
- Rendering runs on its own thread, so it cannot slow the analysis (module_reports/3.2_runtime_service.md).
- The picture is shrunk to `stream_max_width` (1280) **before** faces are found and blurred, so YuNet runs on exactly what is shown (`draw_at_stream_size: true`, Module 4.1). Checked on the published picture: 2 faces left at 0.6 and 23 at 0.3, against 5 and 25 when blurring at full size and then shrinking (benchmarks/face_blur_check_display.md).

**Measured** (benchmarks/face_blur_check.md, independent YuNet checker at 0.6 on 30 frames per clip):

| Clip | Faces before | Faces after (configured) | Removed |
|---|---|---|---|
| 4385 | 107 | 2 | 98 % |
| 12933 | 57 | 0 | 100 % |
| 4043 | 294 | 4 | 98.6 % |

Cost: about 120–160 ms per 1080p frame on CPU with YuNet (benchmarks/face_blur_check.md). Since Module 4.1 the live picture is blurred at 1280 wide: 41–46 ms, and the whole picture (blur, drawing, JPEG) 67 ms p50 at 10 FPS, against 232.8 ms before (benchmarks/service_soak_10fps.md, benchmarks/stream_latency_cam01.md).

## 6. Counting and capacity (Modules 1.5, 1.6)

Room-level count: people with confidence ≥ 0.25, smoothed with a 2 s rolling median (`config/counting.json`). Smoothing cut count changes from 808 to 48 per minute on 4385, and from 1 403 to 93 on 4043. On 14 labelled frames, raw counts were within band 13/14 and smoothed 12/14 (module_reports/1.5_people_counting.md). Capacity is never assumed: it comes from `settings.json` or from the layout, otherwise it reads "unknown" (module_reports/2.1_table_mapping.md).

## 7. Duplicate removal (Module 2.2)

**What it does.** A duplicate is the same skeleton detected twice. For strongly overlapping boxes (containment ≥ 0.8 or IoU ≥ 0.7), the median distance between shared keypoints decides. Distance ≤ 0.15 (relative to box size) means duplicate. With too few keypoints, only near-identical boxes (IoU ≥ 0.7) are merged. Containment alone never merges (`config/dedup.json`).

**Why.** Measured first: a box-only rule would have removed about four real people for every true duplicate (module_reports/2.2_duplicate_removal.md).

**Measured:** 22 of 8 269 detections removed (0.27 %). 21 of 22 checked by eye, all true duplicates. No real people lost. Cost 0.11 ms per frame (module_reports/2.2_duplicate_removal.md). The detection log stays raw; face blurring still uses all detections.

## 8. Tracking and dwell (Module 2.3)

**What it does.** ByteTrack (Ultralytics, boxes and scores only, no ReID) gives each person a `track_id`. Movement is measured on the torso keypoints, in box heights. A person is stationary after 2 s within 0.3 box heights of one place (`config/tracking.json`: `match_thresh 0.9`, `fuse_score false`, `lost_seconds 4.0`, `stationary_radius 0.3`, `stationary_window_seconds 2.0`). Camera-motion compensation exists but is off by default.

**Processing rate: 10 FPS** since Module 4.1 (module_reports/4.1_processing_rate.md). 3 FPS had been chosen by a study of 5 rates when each frame cost far more. Module 4.1 removed that cost (threads waiting on each other, Windows slowing the worker down, full-size face blurring) without changing a model. At 10 FPS the 30-minute soak passed with 10.0 live pictures per second, at most 0.13 s old (p95). Label-free accuracy checks at 10 FPS equal or beat 3 FPS: posture standing correct 15.6 → 44.4 %, seat occupied agreement 89.7 → 94.1 %, automatic layout places 13 → 15 of 15. One more of 68 seat labels is off by one, and table changes arrive 0.3 s later on 4385.

The earlier study (benchmarks/fps_study.md):

| Clip | Coverage at 3 FPS | GPU ms per camera-second |
|---|---|---|
| 4385 (time-lapse) | 0.92 | 194 |
| 12933 (real time) | 0.99 | 129 |
| 4043 (handheld) | 0.92 | 189 |

At 1 FPS coverage dropped to 0.81–0.85 on the busy clips. 5 FPS gave no gain for two-thirds more GPU time. No identity labels exist, so ID switches are measured only by proxies (module_reports/2.3_tracking_dwell.md).

## 9. Posture: sitting and standing (Module 2.4)

**What it does.** Rules on keypoints: torso-thigh bend ≤ 25° is standing, ≥ 45° is sitting, between is Unknown. A contradicting knee angle, a straight thigh at a stool, or no visible legs give Unknown. Walking (≥ 0.5 box heights/s) means standing when `use_motion` is on. Per track, current evidence comes first; votes from the same place (at least 2) fill gaps (`config/posture.json`).

**Measured** on 230 human-labelled people (benchmarks/posture_eval.md):
- Decided precision 0.952; Unknown 73 %; 3 contradictions.
- Legs visible (60 people): sitting accuracy 0.93, decided precision 0.94–0.98.
- Legs hidden (170 people): Unknown by design, 0 contradictions.

Posture rarely decides, because legs are under the table. Occupancy therefore rests on seat zones plus dwell, and posture acts as a veto (module_reports/2.4_posture.md). No classifier was trained.

## 10. Staff and non-customer filtering (Module 2.5)

**What it does.** Each tracked person is either eligible to be a seated customer or excluded: in an ignore zone, a walkway, a staff-only zone, marked as staff (≥ 1 s in a staff-only zone, sticky for the track), standing, or moving (`config/staff_filter.json`; `hop_tables` off). Zones come only from hand-drawn layouts; automatic layouts cannot discover them (module_reports/3.5_auto_layout.md).

**Measured** (benchmarks/staff_filter_eval.md): 0 of 214 customers marked as staff. Staff near a table counted as occupying it: 0 of 2. The evidence is thin: 16 staff observations in total. Staff handling was deprioritised on 2026-12-07 (phase_reports/phase2_report.md).

## 11. Seat association (Module 2.6)

**What it does.** A person is seated when eligible, at the same place for 3 s, and within 0.25 box heights of a seat. The anchor is the hip midpoint, with a box-based fallback. Seats are assigned one-to-one with the Hungarian algorithm (`scipy`), so no seat or person is used twice. A person whose best other table is within 0.1 cost is flagged as ambiguous (`config/association.json`).

**Measured** on derived ground truth, 68 table observations after warm-up (benchmarks/association_eval.md):

| Clip | MAE | Exact | Occupied/empty agreement |
|---|---|---|---|
| All | 0.32 | 84 % | 90 % |
| 12933 (real time) | 0.00 | 100 % | 100 % |
| 4385 (time-lapse) | 0.37 | 82 % | 88 % |

No double assignment in a property test of 300 random scenes (module_reports/2.6_seat_association.md).

## 12. Table state machine (Module 2.7)

**What it does.** One machine per table. Observations are summarised over a 5 s evidence window: "someone seated" if seated in ≥ 30 % of frames (module_reports/2.7_table_state_machine.md).

| State | Entered when | Timer (`table_states.json`) |
|---|---|---|
| Empty | Start; grace expired and table clear; cleaning confirmed | – |
| Occupied | Someone seated for `t_enter` (session backdated to first seated frame) | 20 s |
| Away | Nobody seated for `t_absent` (same session continues if a guest returns) | 30 s |
| Needs Cleaning | Away grace expired with items on the table | grace 300 s |
| Empty after cleaning | Tabletop clear for `t_clean_confirm` | 30 s |
| Unknown (overlay) | No observation for `t_unknown`; time counts as unobserved | 10 s |
| Needs Verification (overlay) | Conflict (over capacity, mostly ambiguous) for `t_verify` | 60 s |

Overlays keep the base state underneath. Per-camera overrides are supported. All timers are the plan's initial defaults and are not calibrated (phase_reports/phase2_report.md).

**Measured** (benchmarks/table_states_eval.md):
- 24 / 24 transition tests pass.
- Synthetic dining at 3 FPS: 0 false transitions per hour under light and moderate noise; up to 1.56 per hour under heavy noise. At 10 FPS: 0 under all three (more frames average out independent per-frame noise; benchmarks/rate/table_states_10fps.md).
- Stock clips (timers × 0.1): all 5 derived-truth transitions reproduced, about 2–3 s late, plus 1 false (a guest half-perched at the bar).

## 13. Locked occupancy count (Module 2.8)

**What it does.** A stable party size per table. The evidence is the largest *k* seen seated in ≥ 15 % of frames over 5 s. Increases apply after 30 s, decreases after 120 s. A new session adopts the observed count at once. The party size is kept during Away. After 5 minutes of disagreement the count is refreshed, so it cannot stay wrong forever (`table_states.json` → `locked_count`).

**Measured** (benchmarks/locked_count_eval.md): settled accuracy 100 % under light synthetic noise, 97–100 % mean under moderate noise. Heavy noise undercounts large parties. On stock clips: 12933 exact 0.857 (7 observations), 4385 exact 0.582 (55 observations); the 4385 gap is mostly by definition (party kept during Away) and time-lapse effects (module_reports/2.8_locked_count.md).

## 14. Tabletop analysis and Needs Cleaning (Module 2.9)

**What it does.** Every 5 s the COCO model (`yolo26s.pt`) looks for 22 item classes (cups, glasses, bottles, cutlery, food, bags, phones, laptops, books) whose base point is inside the tabletop. Each table learns its own setting while Empty for 60 s, so no venue item list is needed. A tabletop more than half covered by people is "not observable", never "clear" (`config/tabletop.json`). The image-difference fallback is off: it reacted to table runners and passers-by.

**Measured** (benchmarks/tabletop_eval.md): Needs Cleaning detected in 100 % of synthetic sessions at every noise level; cleaning-delay error about +10 s up to 30 % of items missed. On clip 4385 the per-second decisions were checked by eye (module_reports/2.9_tabletop.md). Plates are not a COCO class (they have their own models since Module 4.2, section 14b). Cleaning status is not a primary goal (decision 2026-12-07, phase_reports/phase2_report.md).

## 14b. Plates: has food or empty (Module 4.2)

**What it does.** Every 2 s up to 4 tables are cropped (tabletop plus 20 %) and searched for plates with our own detector (YOLO26s, one class, trained on Open Images V7 and LVIS photos). Each plate is read by our own classifier (YOLO26s-cls): P(empty) ≥ 0.8 is empty; finished and clean both count as empty. Plates are followed from check to check; a plate changes state only when 3 readings in a row agree. While a guest's wrist is over a plate it keeps its state. A plate covered by people is "not visible", never empty. Each plate belongs to the nearest seat. Sizes are relative to the table (`config/plates.json`); weights in `models/plates/` (git-ignored). Plates are drawn on the live picture; they do not reach the server yet.

**Measured** (module_reports/4.2_plates.md): classifier 96.5 % right on sharp crops and 93.0 % on far-camera copies (431 test crops checked by eye); detector round 2 (cleaned labels) 82.1 % precision and 71.5 % recall on cleaned test photos at confidence 0.4 (round 1: 76.4 % / 73.1 %), about 80 % recall on dining plates by eye; 7 public clips checked by eye; 30-min soak at 10 FPS passed with plates on (check about 80 ms every 2 s).

## 15. Timers and session history (Module 2.10)

**What it does.** Per table: current state, how long, and durations per state. Camera outages are a separate category, **unobserved**, never empty. Per session: start, end, away time, unobserved time, peak and average guests, cleaning delay. Sessions under 2 minutes are flagged. State is snapshotted every 30 s and restored on restart if the camera and layout hash match. Days are split in the venue time zone (`settings.json`, default UTC) (module_reports/2.10_timers_history.md).

**Measured** (benchmarks/timers_eval.md): after a restart with a 60 s outage, sessions in progress kept their id and start, and every table recorded 60.3 s unobserved.

## 16. Table layout: automatic or hand-drawn (Modules 2.1, 3.5)

A hand-drawn layout (`config/layouts/<camera>.json`, normalised coordinates, schema in `config/schemas/`) always wins. Without one, the camera learns its own layout (module_reports/3.5_auto_layout.md):

- **Tables:** COCO "dining table" boxes plus YOLOE-26s-seg detections prompted with "table, dining table, desk, office desk, coffee table, counter, bar counter, workbench, picnic table". A box becomes a table after ≥ 5 hits that are ≥ 40 % of its last 30 checks (every 2 s; every frame while learning).
- **Places and capacity:** learned from where seated people's hips fall (≥ 30 s) and from chairs, couches and benches near the table edge. Capacity = max(places, most people seated at once, 2) and never drops while the table exists.
- **Changes:** new tables apply at once; moved outlines after 30 s; removal only when unseen for 30 min and not in use.
- **Camera moves:** ORB background points decide same / moved / different view. Small moves are followed when ≥ 60 points match.
- Learned layouts are saved in `data/auto_layouts/` (git-ignored).

**Measured** (benchmarks/auto_layout_eval.md, replay against hand-drawn layouts, timers × 0.1):

| Clip | Tables matched | State agree | Party agree | First layout |
|---|---|---|---|---|
| 4385 | 4 of 5 (bar not found; 1 extra) | 98.5 % | 83.7 % | 1.3 s |
| 12933 | 1 of 1 | 100 % | 100 % | 1.3 s |

COCO alone vs YOLOE alone on sampled frames of 4385 matched 3 / 5 and 1 / 5 hand-drawn tables (benchmarks/table_detector_compare.md). Zones cannot be discovered.

## 17. Runtime service, history database and bridge (Modules 3.1, 3.2, 3.9)

**Service** (`config/service.json`): capture, processor, render and writer threads per camera. Automatic checks flag low FPS (< 80 % of target), failed frames, database backlog > 1 000, consistency errors and memory growth > 20 MB/h (module_reports/3.2_runtime_service.md). In the 1-hour soak, 10 103 of 10 800 frames were processed and GPU memory stayed at 228 MB. The memory criterion failed (private memory slope 45 MB/h); no Python or GPU leak was found (benchmarks/service_soak.md).

**History database** (`data/db/history.sqlite`, git-ignored): events, sessions, snapshots, health and hourly metrics. Each event has a natural unique key, so replaying adds 0 rows. Label-free consistency checks run every 5 minutes. Retention is 365 days (module_reports/3.1_database.md).

**Outbox and bridge** (`config/bridge.json`): database triggers record every history change in `outbox_changes`. The bridge sends batches of 100 to `server_url` and advances its position only after the server confirms. It retries with backoff up to 60 s. A live link sends state every 0.2 s and a heartbeat every 5 s. The key is `RAI_SERVER_KEY` in `.env` (module_reports/3.9_pipeline_bridge.md; contract in `docs/pipeline_contract.md`).

## 18. Not measured

- mAP of any model (module_reports/1.2_model_selection.md).
- True ID-switch rate (no identity labels; module_reports/2.3_tracking_dwell.md).
- Per-table occupancy accuracy from human per-table labels (only derived truth; module_reports/2.6_seat_association.md).
- Any timer on real-time dining: the clips are 10–15 s long (phase_reports/phase2_report.md).
- A real RTSP CCTV camera, multi-hour runs and several cameras on one GPU beyond the two-camera run in 3.4 (phase_reports/phase2_report.md, module_reports/3.4_live_video.md).
- A plate going from "has food" to "empty" at the end of a meal: free clips last 6-26 s (module_reports/4.2_plates.md).
- Any figure on restaurant CCTV.
