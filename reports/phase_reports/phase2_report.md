# Phase 2 Report — Table Identification & Occupancy Intelligence

| | |
|---|---|
| **Phase** | 2 — tables, tracking, posture, staff filtering, seat association, table states, locked counts, tabletop, timers and session history |
| **Period** | 2026-12-04 → 2026-12-07 |
| **Status** | **All 10 modules completed** — validated on **public stock footage only** (decision 2026-12-04). One completion criterion, "table occupancy accuracy reported on **real footage**", cannot be met before production (§B, §D) |
| **Commits** | `88a50bf` 2.1 · `a50eb8f` 2.2 · `5621e9e` 2.3 · `167469d` 2.4 · `ea239fa` 2.5 · `3e17b7a` 2.6 · `02b7122` 2.7 · `32d3971` 2.8 · `aafecbe` 2.9 · `2497ab3` 2.10 (local; not pushed) |

---

## A. Completed work

### What the pipeline now does

Each camera frame (3 FPS) passes through one shared per-frame pipeline, then the per-table logic:

```
detections (1.4) → duplicate removal (2.2) → tracking + dwell (2.3) → posture (2.4)
  → staff filter (2.5) → seat association (2.6) ──► table state machine (2.7) ──► timers & sessions (2.10)
                         tabletop objects (2.9) ──┘   locked count (2.8) ──────┘     event log, snapshots
```

Per table, the system now reports: **Empty / Occupied / Away / Needs Cleaning**, with *Unknown* and *Needs Verification* overlays. It also reports a stable party size, how long the table has been in its state, and one session record per party: start, end, away time, unobserved time, peak and average guests, and cleaning delay. All of this survives camera disconnects and process restarts.

### Modules

| Module | What it delivers | Report |
|---|---|---|
| 2.1 Table, seat & zone mapping | Click-to-draw mapping tool. Validated per-camera layouts in normalised coordinates: tables, typed seats, tabletops, and staff / walkway / ignore zones. JSON Schema and a layout content hash. **Capacity derived from the layout** (no capacity assumed). 2 stock layouts | [2.1](../module_reports/2.1_table_mapping.md) |
| 2.2 Duplicate removal | Measured first: the plan's box-overlap rule would have removed about **4 real people per duplicate**. Redesigned around **pose keypoints**: 22 of 8 269 detections removed (0.27 %), 21 / 22 checked by eye as true duplicates, no real people lost. Keypoint log schema v2 | [2.2](../module_reports/2.2_duplicate_removal.md) |
| 2.3 Tracking & dwell | ByteTrack wrapper (tuned), torso-based place dwell, optional camera-motion compensation. **FPS study → 3 FPS**: 0.92–0.99 track coverage at about 130–190 ms of GPU per camera-second | [2.3](../module_reports/2.3_tracking_dwell.md) |
| 2.4 Sitting / standing | Keypoint rules (body bend, knee cross-check, stool rule) with place-bound track memory. **Decided precision 0.95** on 230 human-labelled people. Legs are hidden for 74 % of them, so posture is mostly *Unknown* by design. Classifier (I-06) not triggered | [2.4](../module_reports/2.4_posture.md) |
| 2.5 Staff & non-customer filtering | Staff-only zones with sticky staff status, walkway and ignore zones, standing / moving exclusion. **0 / 214 customers excluded; staff-near-table false occupied 0 / 2** | [2.5](../module_reports/2.5_staff_filter.md) |
| 2.6 Seat association | Seated = posture-or-seat evidence + stationary dwell. Hungarian assignment with a tolerance and ambiguity flags. **No double assignment** (property test, 300 random scenes). Per-table count MAE 0.32 overall, **0.00 on the real-time clip** | [2.6](../module_reports/2.6_seat_association.md) |
| 2.7 Table state machine | All six states, asymmetric timers, a 5 s evidence window. Per-camera timers. **24 / 24 transition tests pass; 0 false transitions per hour** in synthetic dining under light and moderate noise | [2.7](../module_reports/2.7_table_state_machine.md) |
| 2.8 Locked occupancy count | Quantile count rule. Slow increases and slower decreases, stuck-count refresh, occlusion hold. Party size kept while the guests are away. **100 % right under light noise**, 97–100 % under moderate | [2.8](../module_reports/2.8_locked_count.md) |
| 2.9 Tabletop & Needs Cleaning | COCO objects inside the tabletop polygon. **Each table learns its own setting** while Empty, so no venue-specific item list is needed. Covered tabletops read as "not observable". Away → Needs Cleaning → Empty end to end | [2.9](../module_reports/2.9_tabletop.md) |
| 2.10 Timers & session history | Retrospective timelines; outages counted as **unobserved**, never empty. Local-day split with time zone and DST handling. Sessions, JSONL event log, atomic snapshots every 30 s, `--resume` | [2.10](../module_reports/2.10_timers_history.md) |

### Files

80 source files under `src/restaurant_ai/` (~8 600 lines; Phase 1 ended at 44 / ~4 350). New packages: `table_mapping`, `tracking`, `posture`, `state`, `timers`; `occupancy` extended (staff filter, association, tabletop). Also 32 test files (~4 900 lines), 23 scripts (mapping tool, layout render, per-module evaluations), the posture notebook, and 10 module reports with benchmark evidence in `reports/benchmarks/`. New versioned configs: `tracking`, `posture`, `staff_filter`, `association`, `table_states` (incl. locked count), `tabletop`, plus the venue `timezone` in `settings`. Layouts live per camera in `config/`, with a JSON Schema in `config/schemas/`.

### Technologies

Added in Phase 2: Ultralytics ByteTrack · SciPy `linear_sum_assignment` · YOLO26 COCO detector (`yolo26s@960`) for tabletop items · `zoneinfo` · JSON Schema. No model was trained.

---

## B. Testing results

### Tests executed

| Level | Count | Result |
|---|---|---|
| Unit tests (fake clock for all time logic) | 421 (243 at the end of Phase 1; +178) | **421 passed** |
| Property test | Seat association vs brute force, 300 random scenes | Passed: never a double assignment |
| Scenario simulations | 2.7: 5 dining scenarios × 3 noise levels × 20 seeds · 2.8: 4 × 3 × 20 · 2.9: 3 noise levels × 3 delays × 20 | §B results below |
| End-to-end GPU runs (your terminal) | Every module on the stock clips at 3 FPS, incl. a live restart with `--resume` | All verified; one crash found and fixed (2.6) |
| Machine-dependent suites (environment, integration, performance: 18 tests) | Opt-in; deselected in the default run | Not re-run as suites by me in Phase 2 (GPU): command in §F |
| Static analysis | ruff, mypy --strict (80 files + changed scripts), pre-commit | Clean |

### Measured results (public stock footage; real-footage numbers do not exist yet)

| Measure | Value | Source |
|---|---|---|
| Duplicates removed / real people lost | 22 of 8 269 (0.27 %) / **0 found** | 2.2 |
| Track coverage at 3 FPS (share of counted people in a confirmed track) | 0.92 (time-lapse) · **0.99 (real time)** · 0.92 (handheld) | 2.3 |
| Detection GPU time at 3 FPS | 129–194 ms per camera-second (RTX A2000 Laptop) | 2.3 |
| Posture: decided precision / Unknown rate | **0.952** / 73 % (230 labelled people; legs hidden) | 2.4 |
| Customers wrongly excluded as staff | **0 / 214** | 2.5 |
| Staff near a table counted as occupying it | **0 / 2** (one waiter: thin evidence) | 2.5 |
| **Per-table seated count**, 68 table observations | MAE **0.32**, exact 84 %, **occupied/empty agreement 90 %**; real-time clip: MAE **0.00**, 100 % | 2.6 |
| False state transitions, synthetic dining (3 FPS, plan timers) | **0 / h** light and moderate noise; ≤ 1.6 / h heavy noise | 2.7 |
| State transitions on the stock clip (timers × 0.1) | All 5 truth transitions reproduced, about 3 s late (seated dwell); 1 false (half-perched bar guest) | 2.7 |
| Locked count correct after settling | **100 %** light noise · 97–100 % moderate · undercounts large parties at heavy noise | 2.8 |
| Needs Cleaning detected / cleaning-delay error | **100 %** of sessions / within ~10 s up to 30 % of items missed | 2.9 |
| Restart: sessions resumed, outage accounting | Same session ids and start times; the 60 s (offline) and 9.0 s (live) outages counted as **unobserved**, not empty | 2.10 |

### Phase 2 completion criteria (plan §10)

| Criterion | Status |
|---|---|
| Tables / seats / zones configured | Met (stock layouts) |
| Duplicates handled | Met |
| Tracking stable at chosen FPS | Met by proxies (no identity labels exist) |
| Sitting vs standing distinguished | Met where legs are visible; Unknown otherwise, by design |
| Staff filtered | Met; thin evidence (16 staff observations) |
| People correctly associated | Met (MAE 0.32; 0.00 real time) |
| Per-table counts stable | Met |
| States incl. Away and Needs Cleaning | Met |
| Timers survive disconnect and restart | Met (unit, offline replay, live run) |
| Session history recorded | Met |
| **Table occupancy accuracy reported on real footage** | **Not met.** No restaurant footage until production (decision 2026-12-04). Stock-footage accuracy reported instead, against ground truth derived from existing human labels (no new labelling, decision 2026-12-05) |

### Verification level (Section 15.2)

| Level | Status |
|---|---|
| Implemented | All Phase 2 modules |
| Unit tested | All Phase 2 modules |
| Integration tested | End-to-end `run_detection.py` on stock clips with GPU, per module, incl. restart |
| Tested on public footage | All modules: clips 4385 (time-lapse), 12933 (real time, drifting), 4043 (handheld) |
| **Tested on real restaurant CCTV** | **Nothing.** No footage available |
| Not yet tested | Fixed real-time CCTV; live RTSP; hours-long runs; multi-camera; joined tables (S-17) |

### Known limitations

1. **No result here is a restaurant accuracy.** The stock clips are worse than fixed CCTV in some ways (time-lapse, drift, handshake) and easier in others (short, few staff, well lit).
2. **All timers are the plan's defaults**: Occupied 20 s, Absent 30 s, Away grace 5 min, cleaning confirmation 30 s, count change 30 s / 120 s. The clips are 10–15 s long, so the timers were only exercised scaled down. They must be calibrated on the deployment camera.
3. **Posture rarely decides** (73 % Unknown). Occupancy rests on seat zones and dwell, so **careful seat mapping per camera is essential**.
4. **Staff-filter evidence is thin.** A still staff member at a table, outside any staff zone and with legs hidden, would count as seated (known gap; options in the 2.5 report).
5. **Undercounts under heavy missed detections** hide over-capacity and large parties (2.7, 2.8).
6. **Tabletop:** plates and small items are weak spots for the COCO detector at distance. A table never empty for 60 s has no learned setting.
7. **History is a JSONL log.** Querying and dashboards arrive with the SQLite store in Phase 3 (same interface).
8. The capacity badge (1.6) still counts everyone in view, staff included. Phase 3 should decide whether it uses seated customers instead (§C).

---

## C. Issues and improvements

### Bugs and design flaws discovered and fixed (selection; full lists in the module reports)

| Area | Finding | Severity |
|---|---|---|
| 2.2 | The plan's box-overlap duplicate rule would remove about 4 real people per duplicate (measured before building) | **Design**, redesigned around pose |
| 2.4 | A plain 10 s majority vote turned 1 posture contradiction into 51 (camera motion, votes carried across places, old votes outvoting the present) | High, fixed (place-bound votes, current evidence first) |
| 2.6 | Run summary crashed on clip 4385 (numpy bool → not JSON-serialisable) | High, fixed + regression test |
| 2.7 | First design required every condition on every frame: one false blip reopened an Away table, one missed frame reset Occupied (17.8 false transitions per run under light noise) | **Design**, fixed with the 5 s evidence window |
| 2.8 | Median count undercounted parties | Medium, replaced by a quantile rule (tuned by sweep) |
| 2.9 | Cleaning delay biased by about 40 s (measured from confirmation, not from when the table cleared) | Medium, fixed (`since` on every transition) |
| 2.10 | After a restart, the outage was counted as **occupied** when the first event was an observation | High, fixed (silence reconciled as unobserved) |
| 2.10 | Open sessions in the run summary showed placeholder guests (peak 0) | Medium, fixed + unit test |
| 2.3 | `libopenh264` error printed when writing video (output was fine) | Low, fixed (explicit backend order) |

### Technical challenges

- **No fixed, real-time restaurant clip exists among free stock footage.** Each clip had to be characterised (global motion measured) before tuning. Thresholds that depend on real time, such as the stationary radius and the timers, rest on one real-time table.
- **Legs under the table** (risk MR-06): posture alone cannot carry occupancy. The design moved the decision to seat zones plus dwell, with posture as a veto and a tiebreak.
- **Ground truth without new labelling:** per-table truth was derived from the existing posture and role labels, placed by geometry. It cannot see people the detector missed.
- **"Any restaurant" constraint:** capacity comes from the layout; tables learn their own setting; per-camera overrides exist for timers, posture and motion. No venue-specific constants are in the code.

### Improvements required (recommended)

1. **Calibration on the deployment camera is the production gate.** It covers the timers, the stationary radius, seat tolerance, posture bands and tabletop items. The code is built for per-camera values; only the numbers are missing.
2. **Feed low-confidence detections to ByteTrack's second stage** to bridge occlusions (2.3, limitation 3). Measurable only with new logs.
3. **A small tabletop-items model** only if restaurant footage shows plates and cutlery are missed (no training planned now).
4. **Use the ambiguity flag** (2.6) to raise *Needs Verification* when an assignment stays ambiguous.

### Unresolved decisions

| Decision | Status |
|---|---|
| **How real-footage accuracy will be accepted at production**, given that no labelling will be done | **Open.** Options: (a) label-free consistency checks plus a short visual spot-check of state changes on the deployment camera; (b) a one-time minimal labelling of one clip at deployment. I recommend (a) as the default |
| Capacity badge: everyone in view vs seated customers | Open — product decision for the dashboard (3.6) |
| Optional mechanisms kept off: reference-image difference (2.9), `hop_tables` staff rule (2.5), camera-motion compensation (2.3) | Off by default; revisit on restaurant footage |
| Live-stream face anonymisation policy | Deferred to 3.4 (unchanged) |
| Push the 20 local commits to GitHub | Declined for now (2026-12-04) |

---

## D. Current project status

| Module | Status |
|---|---|
| 1.1 – 1.7 | **Completed** (Phase 1, approved 2026-12-04) |
| 2.1 Table, seat & zone mapping | **Completed** (stock footage) |
| 2.2 Duplicate removal | **Completed** (stock footage; pose-aware, enabled) |
| 2.3 Tracking & dwell time | **Completed** (stock footage; 3 FPS; stationary threshold provisional) |
| 2.4 Sitting / standing | **Completed** (stock footage; rules; classifier not triggered) |
| 2.5 Staff & non-customer filtering | **Completed** (stock footage; few staff in the clips) |
| 2.6 Seat association | **Completed** (stock footage; derived ground truth) |
| 2.7 Table state machine | **Completed** (timers = plan defaults) |
| 2.8 Locked occupancy count | **Completed** (timers = defaults) |
| 2.9 Tabletop & Needs Cleaning | **Completed** (stock footage; reference difference off) |
| 2.10 Timers & session history | **Completed** (restart and disconnect tested, incl. live restart) |
| 3.1 – 3.9 | Pending |

Nothing is blocked by code. **Real-footage accuracy and calibration are blocked on the deployment camera.**

---

## E. Next phase plan — Phase 3: Backend, database & dashboard

**Why:** Phase 2 produces correct per-table states, counts and sessions, but only as files from a command-line run. Phase 3 turns this into a running product: a service that runs continuously, stores history, serves an API, streams privacy-safe video, and shows a live dashboard with business analytics.

| Module | Delivers | Depends on | Acceptance (from plan) |
|---|---|---|---|
| 3.1 Database layer | SQLite store for events, sessions, snapshots and aggregates, behind the 2.10 `EventStore` interface | 2.10 | No duplicate events; restore after restart verified |
| 3.2 Pipeline runtime service | The Phase 2 pipeline as a long-running service, separate from the API | 3.1, Phase 2 | Stable for the soak duration; no memory growth |
| 3.3 FastAPI backend | REST API: tables, occupancy, history, analytics, health | 3.2 | All endpoints tested, incl. error cases |
| 3.4 Live video in browser | Annotated, anonymised stream | 3.3 | Visible in browser with overlays; faces blurred |
| 3.5 Live analytics | Live state pushed to the browser | 3.3 | Dashboard values match pipeline output |
| 3.6 Dashboard | Floor-plan view of table states, timers, counts | 3.4, 3.5 | All required information visible and live |
| 3.7 Business analytics & alerts | Turnover, dwell, cleaning SLA, party-to-table fit (I-14, I-15) | 3.1, 3.6 | KPIs match hand-calculated values |
| 3.8 Browser table editor | Draw and edit layouts in the browser | 2.1, 3.3 | A moved table is reflected in live output |
| 3.9 Integration & demonstration | One application, demonstrated end to end | All | All Phase 3 criteria met; limitations documented |

**Testing criteria:** API tests with a test database; KPI values checked against hand calculations from the session records; a soak test of the runtime service on looped stock clips; restart and disconnect handled end to end. Footage stays stock until production.

**Inputs needed from you for Phase 3:**

| Need | Why | When |
|---|---|---|
| GPU runs (you run them; I provide the commands) | Soak test of the runtime service; live-stream latency (3.2, 3.4) | 3.2, 3.4 |
| A decision on the production acceptance method (§C) | Defines what "done" means at deployment | Before 3.9 |
| Dashboard preferences (optional), e.g. language, branding, which KPIs first | 3.6, 3.7 | Before 3.6 |

No model training is planned for Phase 3.

---

## F. Approval

Phase 2 is complete within the agreed stock-footage constraint. **I am stopping here and will not start Phase 3 until you approve.**

Optional before approving: re-run the GPU integration suite once, to confirm Phase 2 did not affect it:

```powershell
$env:PYTHONNOUSERSITE = "1"; & $py -m pytest -m integration -q
```

Please confirm:

1. Approval to start **Phase 3** (beginning with Module 3.1).
2. The production acceptance method (§C, recommended option (a)).
3. Whether the capacity badge should count seated customers instead of everyone in view (can also wait until 3.6).

### Decision (2026-12-07)

- **Phase 2 approved; Phase 3 starts with Module 3.1.**
- **Production acceptance: automatic consistency checks only, no manual labelling.** They run when you deploy in your own test environment. Phase 3 builds them into the runtime service and the health reporting.
- **Staff handling is deprioritised.** The 2.5 filter stays as built; no further work on it, and the capacity-badge question is dropped.
- **Cleaning status (Needs Cleaning / tabletop) is not a primary goal.** 2.9 stays as built; Phase 3 shows it but does not invest further. The focus is occupancy, party size, durations and sessions.
- Commits stay local (not pushed).
