# Plate check on the stock clips: check by eye (Module 4.2, Step E)

2026-12-17. Detector r1 + classifier r3, `config/plates.json`. Runs:
`plates_clips_run1.md` (GPU, the user's run, before the fixes below) and `plates_clips.md`
(CPU, after the fixes; its times are CPU times). Per check, the tables were viewed side by
side with faces anonymised (`data/processed/plates_eval/`, git-ignored).

## Speed (GPU, `fps_profile_plates.md`)

| Target | Reached | Errors | Plate check p50 / p95 | Cycle p95 | Live picture age p50 / p95 |
|---|---|---|---|---|---|
| 10 fps | 10.0 | 0 | 78.9 / 86.4 ms, every 2 s | 108 ms | 101 / 191 ms |
| 15 fps | 15.0 | 0 | 63.1 / 69.7 ms, every 2 s | 44 ms | 130 / 184 ms |

The rate holds. The frame that runs the plate check (1 in 20 at 10 fps) takes about 80 ms
longer, which shows in the cycle p95 and the live picture's p95 age.

## What the pictures show

**4385** (time-lapse: half a second of clip is tens of seconds of real time; slanted view,
1080p, plates 30-60 px):

- The meals on T3 (2 plates) and T4 (4 plates) are found once served, and read "food".
- False plates: white paper placemats on T1 at the start (2), menus or papers on T4 at times.
- Many plates stay undecided ("?"): between two checks of a time-lapse the plates move or
  change, so 3 agreeing checks in a row are rare. Not representative of live video.

**12933** (real time, low camera at table height, 720p):

- The mussels plate: "has food" throughout, stable (correct).
- Two saucers holding a small black object: "empty" with high confidence. Correct (no food),
  but they are not meal plates; later steps must not read them as "finished".
- The salad plate, seen almost edge-on, is found only now and then (missed).

## Fixed after the first run

- **Ghost plates**: seated guests overlap plates in slanted views, so plates of a cleared
  table were kept as "hidden" for as long as people sat there. A plate unseen for
  `drop_after_hidden` checks (15, about 30 s) is now gone even if covered.
- **Same plate twice**: a box that grew or shrank between checks (IoU below 0.3) started a
  second plate. Now also the same plate when the smaller box lies mostly inside the other
  (`match_contained` 0.6).
- **One table per plate**: where table outlines overlap (automatic layouts can), a plate
  is kept only by the table whose tabletop holds its centre.

## Not measurable on the stock clips

- A plate going from "has food" to "empty" (no clip shows a meal finished in real time).
- Accuracy per plate over time on a fixed, real-time, overhead camera.
