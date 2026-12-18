# Plate detector on the held-out test photos

2026-12-18T18:25:15+00:00; weights `C:\Pinnacloid\datasets\plates\runs\detect_r2\weights\best.pt`; split `test`, 568 photos; a box counts when IoU >= 0.5 with a labelled plate.

| Confidence | Plates | Boxes | Precision | Recall |
|---|---|---|---|---|
| 0.15 | 1080 | 1276 | 68.0% | 80.4% |
| 0.2 | 1080 | 1181 | 71.9% | 78.6% |
| 0.25 | 1080 | 1114 | 74.7% | 77.0% |
| 0.3 | 1080 | 1047 | 77.7% | 75.3% |
| 0.35 | 1080 | 983 | 80.0% | 72.8% |
| 0.4 | 1080 | 940 | 82.1% | 71.5% |
| 0.45 | 1080 | 901 | 83.5% | 69.6% |
| 0.5 | 1080 | 867 | 85.1% | 68.3% |
| 0.6 | 1080 | 771 | 87.9% | 62.8% |

By size (longest side at 640 px), confidence 0.4:

| Size | Plates | Recall | Boxes | Precision |
|---|---|---|---|---|
| < 32 px | 80 | 18.8% | 25 | 60.0% |
| 32-63 px | 112 | 54.5% | 82 | 67.1% |
| 64-127 px | 195 | 65.6% | 190 | 69.5% |
| 128-255 px | 251 | 73.3% | 231 | 80.5% |
| >= 256 px | 442 | 86.9% | 412 | 93.2% |
