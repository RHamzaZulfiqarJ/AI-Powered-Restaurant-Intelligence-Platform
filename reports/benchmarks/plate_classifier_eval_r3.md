# Plate classifier on the clean test set

2026-12-16T17:20:40+00:00; weights `C:\Pinnacloid\datasets\plates\runs\classify_r3\weights\best.pt`; clean test set {'has_food': 321, 'empty': 110} (labels checked by eye); each crop sharp and as its far-camera copy (24-64 px).

| View | P(empty) threshold | Accuracy | Empty precision | Empty recall | False empty | Missed empty |
|---|---|---|---|---|---|---|
| far | 0.5 | 89.1% | 72.7% | 91.8% | 38 | 9 |
| far | 0.7 | 91.4% | 78.7% | 90.9% | 27 | 10 |
| far | 0.8 | 93.0% | 84.5% | 89.1% | 18 | 12 |
| far | 0.9 | 92.3% | 89.7% | 79.1% | 10 | 23 |
| sharp | 0.5 | 96.1% | 89.7% | 95.5% | 12 | 5 |
| sharp | 0.7 | 96.3% | 92.0% | 93.6% | 9 | 7 |
| sharp | 0.8 | 96.5% | 93.6% | 92.7% | 7 | 8 |
| sharp | 0.9 | 95.8% | 94.2% | 89.1% | 6 | 12 |
