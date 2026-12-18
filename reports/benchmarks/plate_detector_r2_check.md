# Plate detector round 2 against round 1 (Module 4.2)

2026-12-18. Same classifier (r3) and settings (`config/plates.json`) in both; only the
detector changes. Round 2 was trained on `yolo_detect_r2` (YOLO26s, 640 px, 60 epochs,
same settings as round 1).

## What changed in the training labels

Built by `scripts/datasets/build_detect_r2.py` from the round-1 set:

| | Round 1 | Round 2 |
|---|---|---|
| Plate boxes (all splits) | 24,280 | 19,782 |
| Same plate boxed twice (IoU > 0.7, mostly "Plate" + "Platter") | 2,449 pairs | merged into one box each |
| Trays (bakery displays, cafeteria and baking trays) | 2,423, taught as "plate" | removed; tray photos kept as non-plates |
| Plates the photos never boxed, found by round 1 (conf >= 0.5) and confirmed by eye | none | 426 added (train 284, val 75, test 67) |
| Photos left out (a box no label explains and not confirmed either way) | none | train 954, val 50, test 35 |

Checked by eye: 1,040 of the 2,160 unexplained round-1 boxes (every val and test box,
and train boxes >= 0.7): 597 plates, 232 not plates (cups, pans, pots, baskets, baking
trays, lamps), 211 unsure. Even at confidence 0.9 and above only 80 % were plates.

## Held-out test photos (568 photos, 1,080 plates, cleaned labels)

`plate_detector_eval_r1_on_r2.md`, `plate_detector_eval_r2.md` (CPU). A box counts when
IoU >= 0.5 with a labelled plate.

| Confidence | Round 1 precision / recall | Round 2 precision / recall |
|---|---|---|
| 0.2 | 63.5 % / 80.7 % | 71.9 % / 78.6 % |
| 0.25 | 67.4 % / 79.2 % | 74.7 % / 77.0 % |
| 0.3 | 71.0 % / 77.6 % | 77.7 % / 75.3 % |
| 0.35 | 73.6 % / 75.5 % | 80.0 % / 72.8 % |
| 0.4 (pipeline setting) | 76.4 % / 73.1 % | 82.1 % / 71.5 % |
| 0.5 | 82.6 % / 69.9 % | 85.1 % / 68.3 % |
| 0.6 | 85.6 % / 63.3 % | 87.9 % / 62.8 % |

At equal recall round 2 is 3.5-4.5 points more precise (for example 73 % recall: round 1
76.4 %, round 2 80.0 %). The comparison leans towards round 1: the 67 plates added to the
test labels were found by round 1, so no test plate is one that only round 1 misses.

Round 2's most confident "false" boxes, checked by eye: about half (23 of the top 48) are
real plates or bowls the labels still lack; the rest are cups, glasses, muffins, a clock,
plant pots and tubs. Its misses are mostly pizzas and sushi on platters, plates seen from
the side, and plates under 32 px.

## Stock clips (7 clips, one check every 0.5 s, CPU)

`plates_clips.md` (round 1) and `plates_clips_r2.md` (round 2); pictures in
`data/processed/plates_eval/` and `plates_eval_r2/` (git-ignored), viewed side by side.

| Clip | Round 2 against round 1 |
|---|---|
| 12933 | Better: the salad plate seen edge-on is found and read "has food" for 8 checks (round 1 almost never found it). |
| 51239 | Better: the empty side dish is found and read "empty" from the 3rd check (round 1 found it at the 18th). |
| 43998 | Worse: the near empty plate is lost for about 3 s mid-clip, so it reads "empty" only at the end; the iced-coffee glass is taken for a plate at the end. |
| 42144 | Mixed: a far plate is found that round 1 missed, but the guest's plate with a bread bowl reads "empty" through most of the clip (a false "empty"; round 1 also read it "empty" in its first checks, then "has food"). |
| 4385 | Slightly worse: one of the two T3 meal plates (about 30 px) is seen only while hidden, so it gets no reading. |
| 44007, 26084 | The same. Neither model finds the pizza on its slate board (44007) or rejects the bananas (26084). |

Clips last 6-26 s, so one lost or found track moves these results a lot.

## Verdict

Round 2 is better on the labelled photos (higher precision at the same recall) but not
clearly better on footage: 2 clips better, 2 worse, 1 mixed, 2 the same. Neither round
reaches the 85 % recall target. The remaining gap is mainly between photos and a fixed
CCTV view (side views, small plates, platters), which more photo labels do not close.
