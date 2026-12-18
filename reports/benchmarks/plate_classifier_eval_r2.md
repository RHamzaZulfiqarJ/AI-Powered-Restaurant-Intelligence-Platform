# Plate classifier on the clean test set

2026-12-16T16:37:57+00:00; weights `C:\Pinnacloid\datasets\plates\runs\classify_r2\weights\best.pt`; clean test set {'has_food': 321, 'empty': 110} (labels checked by eye); each crop sharp and as its far-camera copy (24-64 px).

| View | P(empty) threshold | Accuracy | Empty precision | Empty recall | False empty | Missed empty |
|---|---|---|---|---|---|---|
| far | 0.5 | 88.6% | 71.9% | 90.9% | 39 | 10 |
| far | 0.7 | 89.6% | 79.3% | 80.0% | 23 | 22 |
| far | 0.8 | 88.9% | 83.7% | 70.0% | 15 | 33 |
| far | 0.9 | 87.7% | 90.1% | 58.2% | 7 | 46 |
| sharp | 0.5 | 95.6% | 88.9% | 94.5% | 13 | 6 |
| sharp | 0.7 | 97.0% | 93.7% | 94.5% | 7 | 6 |
| sharp | 0.8 | 96.5% | 95.2% | 90.9% | 5 | 10 |
| sharp | 0.9 | 94.9% | 100.0% | 80.0% | 0 | 22 |
