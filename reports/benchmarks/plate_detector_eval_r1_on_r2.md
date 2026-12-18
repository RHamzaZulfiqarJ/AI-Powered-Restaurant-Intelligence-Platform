# Plate detector on the held-out test photos

2026-12-18T18:24:25+00:00; weights `models\plates\plate_detector_r1.pt`; split `test`, 568 photos; a box counts when IoU >= 0.5 with a labelled plate.

| Confidence | Plates | Boxes | Precision | Recall |
|---|---|---|---|---|
| 0.15 | 1080 | 1487 | 59.6% | 82.0% |
| 0.2 | 1080 | 1373 | 63.5% | 80.7% |
| 0.25 | 1080 | 1268 | 67.4% | 79.2% |
| 0.3 | 1080 | 1181 | 71.0% | 77.6% |
| 0.35 | 1080 | 1107 | 73.6% | 75.5% |
| 0.4 | 1080 | 1034 | 76.4% | 73.1% |
| 0.45 | 1080 | 973 | 79.7% | 71.8% |
| 0.5 | 1080 | 914 | 82.6% | 69.9% |
| 0.6 | 1080 | 799 | 85.6% | 63.3% |

By size (longest side at 640 px), confidence 0.4:

| Size | Plates | Recall | Boxes | Precision |
|---|---|---|---|---|
| < 32 px | 80 | 12.5% | 15 | 73.3% |
| 32-63 px | 112 | 50.9% | 79 | 62.0% |
| 64-127 px | 195 | 66.7% | 204 | 65.2% |
| 128-255 px | 251 | 78.1% | 270 | 74.4% |
| >= 256 px | 442 | 89.8% | 466 | 85.0% |
