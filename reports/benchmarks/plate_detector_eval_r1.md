# Plate detector on the held-out test photos

2026-12-17T17:07:12+00:00; weights `C:\Pinnacloid\datasets\plates\runs\detect_r1\weights\best.pt`; split `test`, 603 photos; a box counts when IoU >= 0.5 with a labelled plate.

| Confidence | Plates | Boxes | Precision | Recall |
|---|---|---|---|---|
| 0.25 | 1399 | 1435 | 66.1% | 67.8% |
| 0.4 | 1399 | 1168 | 73.4% | 61.3% |
| 0.5 | 1399 | 1035 | 77.2% | 57.1% |
| 0.6 | 1399 | 886 | 81.6% | 51.7% |

By size (longest side at 640 px), confidence 0.4:

| Size | Plates | Recall | Boxes | Precision |
|---|---|---|---|---|
| < 32 px | 86 | 11.6% | 19 | 57.9% |
| 32-63 px | 153 | 42.5% | 100 | 57.0% |
| 64-127 px | 251 | 57.0% | 245 | 59.6% |
| 128-255 px | 329 | 66.3% | 310 | 72.6% |
| >= 256 px | 580 | 72.6% | 494 | 84.6% |

## Check by eye (2026-12-17)

The test labels are incomplete, so the table above understates the detector.

- **"False" boxes at 0.4 (311):** of the 48 most confident, 41 are real plates or bowls the
  dataset never boxed; of 48 drawn at random, about 34. Counting those as correct, precision
  is about **92 %**.
- **Missed plates at 0.4 (542):** 123 are a second label on an already-boxed plate (the same
  plate boxed as two types), 91 fill more than half the photo (product close-ups), 68 have a
  box that overlaps but not enough (IoU 0.2-0.5). Of 48 mid-size misses drawn at random, only
  about 17 are dining plates or bowls a table camera would care about; the rest are bakery
  display trays, boxes, cups, glasses and odd labels. Recall on dining plates is therefore
  roughly **80 %**, below the 85 % target; mostly soup bowls, cake stands and plates seen
  edge-on.
- **Stock clips (table crops, 4 frames each, faces pixelated):** 4385 T2/T3/T4 and 12933
  find the plates with meals, and the classifier labels them sensibly. False boxes appear on
  small table objects (a dark item on a saucer in 12933, called "empty" with high
  confidence; a folded napkin on 4385 T4), mostly below confidence 0.4.
