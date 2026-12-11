# Dataset: Footage and Labels

This document describes the footage and labels behind every accuracy number in the project. No restaurant CCTV is available until final production (decision 2026-12-04). All development and testing uses five free public stock clips from Mixkit, three of them with people. None of these clips is a fixed, real-time restaurant camera. One is a time-lapse, one drifts, and one is handheld. Ground truth is small: 15 box-labelled frames, 20 AI-made count labels, and 230 people with human posture and role labels. No new manual labelling has been done since 2026-12-05, also by decision. Later evaluations use ground truth derived from these labels, synthetic scenarios and label-free comparisons. Footage, frames and model weights are never committed, and faces are blurred in all output. **Every accuracy number in the project is therefore provisional.** Re-validation on the deployment camera is a production-readiness gate.

## 1. Decisions that shape the dataset

| Date | Decision | Source |
|---|---|---|
| 2026-12-04 | No restaurant footage until final production. All Phase 2 and Phase 3 work uses public stock clips. Re-validation on the deployment camera becomes a production-readiness gate | phase_reports/phase1_report.md |
| 2026-12-05 | No new labelling. Per-table truth is derived from the existing posture and role labels | module_reports/2.6_seat_association.md |
| 2026-12-07 | Production acceptance by automatic consistency checks only, no manual labelling | phase_reports/phase2_report.md |

Report paths are relative to `reports/`.

## 2. The clips

All clips are in `data/raw/public_mixkit/` (git-ignored). Source: Mixkit Free License, `https://assets.mixkit.co/videos/<id>/<id>-<720|1080>.mp4` (data/ground_truth/README.md).

| Clip | Kind | Resolution, length | Content | Used for | Known problems |
|---|---|---|---|---|---|
| `mixkit_4385-1080.mp4` | Fixed high camera, **time-lapse** | 1920×1080, 15 s, 359 frames at 24 fps | CCTV-like dining room: 4 tables, bar with stools, aisle, street window; 2–10 people per frame | Primary clip: model selection, box labels, counting, posture, roles, both layout evaluations, state machine, tabletop, restart tests, service soak (`cam01`) | Time-lapse: 2 s of video is minutes of real time, so diners appear and leave within seconds and walkers are ghosted. Useless for calibrating "still". Hanging lamp detected as a table; bar not found automatically |
| `mixkit_12933-720.mp4` | Eye level, **real time, drifting** | 720p, about 11 s, 317 frames | One table, 2 seated diners, a waiter serving | Count labels, posture, roles, seat association, state machine, locked count, automatic layout | Camera drifts up to 33 px/s. Table hides hips and legs (0 % hip and knee visible). Table carries a meal all clip, so it never changes state. Background chairs inflate automatic capacity |
| `mixkit_4043-1080.mp4` | **Handheld**, real time, panning | 1920×1080, about 15 s, 445 frames | Crowded bar, 8–17 people detected per frame, heavy blur | Speed, model agreement, duplicates, tracking, posture, roles, face-blur check | Camera moves 20–60 px/s; motion cues unusable. **No count labels**: counts could not be determined reliably. No layout (handheld), so no table results |
| `mixkit_4195-720.mp4` | Panning / handheld | 720p | Empty dining room | False-positive check (empty frames) in model selection | No people to track |
| `mixkit_29050-720.mp4` | Panning / handheld | 720p | Empty dining room | False-positive check (empty frames) in model selection | No people to track |

Sources for the table: module_reports/1.2_model_selection.md, module_reports/1.4_people_detection.md, module_reports/2.3_tracking_dwell.md, module_reports/2.1_table_mapping.md, module_reports/3.5_auto_layout.md, data/ground_truth/README.md. Exact length and frame count of 4195 and 29050 are not recorded in the reports. The length of 12933 is given as 11 s (module_reports/1.2_model_selection.md); 317 frames is from module_reports/1.4_people_detection.md.

### What each clip can and cannot show

Global image motion was measured before tuning (module_reports/2.3_tracking_dwell.md):

- **4385** is a hard test for identity and the only clip with several tables. It cannot test timers or stillness in real time. The camera itself is static: 0.1 px drift over 15 s (module_reports/1.5_people_counting.md).
- **12933** is the only real-time view of seated people. Results there are the closest to fixed CCTV: seat association MAE 0.00 and track coverage 0.99 (module_reports/2.6_seat_association.md, benchmarks/fps_study.md). It is one table and two people.
- **4043** stresses detection in a crowd. Pose models find 10–15 points fewer people than detect models there (module_reports/1.2_model_selection.md).

A search for a free fixed-camera, real-time restaurant clip found none (module_reports/2.3_tracking_dwell.md). Production CCTV is expected to be easier for tracking than all three clips, and different in angle, light and density (phase_reports/phase2_report.md).

### Live sources used in tests

The user also ran the system live on a webcam and on a phone camera over Wi-Fi (an office table, held still and by hand). These runs checked streaming and automatic layout behaviour (module_reports/3.4_live_video.md, module_reports/3.5_auto_layout.md). They were not recorded, and per-frame detections of live runs are not saved, so they cannot be replayed (module_reports/3.5_auto_layout.md).

## 3. Ground truth

### 3.1 Label files

All in `data/ground_truth/`. Label files contain no images and are committed. Formats, validation rules and labelling guidelines are in `data/ground_truth/README.md`.

| File | Content | Who labelled | Size | Used by |
|---|---|---|---|---|
| `public_mixkit_counts.csv` | People per frame (certain + uncertain band), seated count | Claude (AI), from 800×450 previews | 20 frames: 8 of 4385, 6 of 12933, 6 empty frames of 4195 / 29050 | Model selection (1.2), counting (1.5), room-level seated check (2.6) |
| `public_mixkit_boxes.json` | Person boxes and ignore regions per frame | The user, with model prefill | 15 frames of 4385, 94 people | Detection precision / recall (1.7), duplicate check (2.2) |
| `public_mixkit_posture.json` | Per detected person: sitting / standing / unknown | The user, without seeing model output | 230 people (185 sitting, 45 standing) on 4385, 12933, 4043 | Posture (2.4), derived per-table truth (2.6) |
| `public_mixkit_roles.json` | Per detected person: customer / staff / other / unknown | The user | 230 people (214 customers, 16 staff) | Staff filter (2.5), derived per-table truth (2.6) |
| `README.md` | Formats and guidelines | – | – | – |

Sources: data/ground_truth/README.md, module_reports/1.2_model_selection.md, module_reports/1.7_evaluation_harness.md, module_reports/2.4_posture.md, module_reports/2.5_staff_filter.md.

No `*_table_states.csv` file exists. The format and the labelling tool (`label_clip.py tables`) are ready, but per-table labelling was declined (module_reports/2.6_seat_association.md).

### 3.2 How the labels were made and their biases

- **Counts are AI-made**, not human. They have ±1 uncertainty on busy frames. They validate tooling and must not be final accuracy evidence (module_reports/1.7_evaluation_harness.md).
- **Boxes were prefilled from the model.** 81 of 94 boxes were kept unchanged (mean IoU 0.995), none deleted, 12 added. So precision is an upper bound; the misses are genuine (module_reports/1.7_evaluation_harness.md).
- **Posture and roles** were labelled per person crop, judged from the whole scene, without model output. People were sampled every 1 s or 1.5 s. Views and leaning were not tagged; there are no children in the clips (module_reports/2.4_posture.md).
- **Only detected people are labelled** for posture and roles. People the detector missed carry no label (module_reports/2.6_seat_association.md).

### 3.3 Derived ground truth (no new labelling)

Per-table truth for Modules 2.6, 2.7 and 2.8 was derived, not labelled (module_reports/2.6_seat_association.md):

- At each labelled frame, a table's seated count = people labelled *sitting* and *customer* whose box anchor lies inside the table outline or one of its seats in the hand-drawn layout.
- 93 seated customers, 5 at no table.
- It measures association, dwell and eligibility **given the detections**. It cannot see missed people, and table choice is geometric.
- Table-state transitions for 2.7 were derived from the same per-table counts (benchmarks/table_states_eval.md).

### 3.4 Evaluations without labels

| Method | Used for | Source |
|---|---|---|
| Synthetic dining scenarios (3 noise levels × 20 seeds) | State machine, locked count, cleaning delay | benchmarks/table_states_eval.md, benchmarks/locked_count_eval.md, benchmarks/tabletop_eval.md |
| Agreement with a stronger model (`yolo26x@1280`) | Model selection; this is agreement, not accuracy | module_reports/1.2_model_selection.md |
| Independent face checker (YuNet at 0.6 and 0.3) | Face-blur effectiveness | benchmarks/face_blur_check.md |
| Visual review sheets (faces pixelated, not committed) | Duplicates, tracking, tabletop | module_reports/2.2_duplicate_removal.md, module_reports/2.9_tabletop.md |
| Same clip run with the hand-drawn and the automatic layout | Automatic layout | benchmarks/auto_layout_eval.md |
| Database consistency checks | History integrity; planned production acceptance | module_reports/3.1_database.md |

## 4. Layouts drawn on the stock clips

Two hand-drawn development layouts exist (module_reports/2.1_table_mapping.md). They were drawn by eye on stock clips, not by restaurant staff.

| File | Clip | Content | Capacity |
|---|---|---|---|
| `config/layouts/cam01.json` | 4385 | T1–T4, bar with 4 stools; staff-only, walkway and ignore zones | 15 |
| `config/layouts/stock_12933.json` | 12933 | T1 with 2 chairs | 2 |

Clip 4043 has no layout, because it is handheld (module_reports/2.5_staff_filter.md).

## 5. Generated data

| Location | Content | Committed |
|---|---|---|
| `data/processed/detections/<clip>/` | `detections.jsonl` (log schema v2 with keypoints), `summary.json`, annotated video | No |
| `data/processed/objects/<clip>/` | COCO object logs for tabletop and layout work | No |
| `data/processed/database_runs/` | History databases from evaluation runs | No |
| `data/auto_layouts/` | Learned automatic layouts | No |
| `data/db/` | Live history database | No |

Detection logs keep raw detector output, so thresholds can be re-evaluated on CPU without a GPU run (module_reports/2.2_duplicate_removal.md). The evaluation runner records the SHA-256 of every label file and log used (module_reports/1.7_evaluation_harness.md).

## 6. Privacy rules

- **Footage, frames and weights are never committed.** `.gitignore` excludes `data/raw/*`, `data/processed/*`, all video files, `models/**/*.pt`, `data/auto_layouts/*` and databases.
- **Secrets** (RTSP URLs, server key) live only in `.env` (module_reports/1.3_video_ingestion.md).
- **Faces are blurred in all output**: exported videos, review sheets, the live stream, snapshots and overlay pictures. If blurring fails, the live stream publishes nothing (module_reports/1.4_people_detection.md, module_reports/3.4_live_video.md).
- **Exception:** the local labelling tool shows original frames. It runs locally, and label files contain no images (module_reports/1.7_evaluation_harness.md).
- The plan requires that restaurant footage stays local, no face crops are kept, and data use is agreed with the restaurant (docs/PROJECT_PLAN.md §11).

## 7. The gap: no restaurant CCTV

Every result above is from stock footage. The reports say this explicitly. Specific consequences:

| Area | Why the stock-footage number is weak | Source |
|---|---|---|
| Detection | 15 labelled frames of one clip; precision is an upper bound | module_reports/1.4_people_detection.md |
| Counting | 14 labels: one frame = 7 points. Target agreed (MAE ≤ 0.5, ≥ 90 % within band) but must be measured on restaurant footage | module_reports/1.5_people_counting.md |
| Tracking, stillness | Stationary radius rests on one real-time table | module_reports/2.3_tracking_dwell.md |
| Posture | 60 people with visible legs; no children | module_reports/2.4_posture.md |
| Staff | 16 staff observations, 2 at a mapped table | module_reports/2.5_staff_filter.md |
| Timers | Clips are 10–15 s long; timers tested only scaled down | phase_reports/phase2_report.md |
| Tabletop | Plates and small items weak at distance | module_reports/2.9_tabletop.md |
| Automatic layout | Two clips; live phone tests only | module_reports/3.5_auto_layout.md |

**Production gate.** On the deployment camera: calibrate timers, stationary radius, seat tolerance, posture bands and tabletop items, and re-check the model choice (phase_reports/phase2_report.md). Acceptance is by automatic consistency checks, not labelling (decision 2026-12-07).

The original plan for real footage was at least 2–3 hours over at least 10 clips, split by clip or day (never by frame), with a calibration set and a held-out test set. Custom training would happen only for a measured gap (docs/PROJECT_PLAN.md §11). With the labelling decision, the held-out test set is not planned. No model has been trained; all weights are pre-trained COCO YOLO26 / YOLOE (phase_reports/phase2_report.md).
