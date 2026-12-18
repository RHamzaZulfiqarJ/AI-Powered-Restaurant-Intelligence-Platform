# Plate classifier on the clean test set

2026-12-16T16:08:25+00:00; weights `C:\Pinnacloid\datasets\plates\runs\classify_r1\weights\best.pt`; clean test set {'has_food': 321, 'empty': 110} (labels checked by eye); each crop sharp and as its far-camera copy (24-64 px).

| View | P(empty) threshold | Accuracy | Empty precision | Empty recall | False empty | Missed empty |
|---|---|---|---|---|---|---|
| far | 0.5 | 86.5% | 71.3% | 79.1% | 35 | 23 |
| far | 0.7 | 84.2% | 76.2% | 55.5% | 19 | 49 |
| far | 0.8 | 83.8% | 83.3% | 45.5% | 10 | 60 |
| far | 0.9 | 80.0% | 85.3% | 26.4% | 5 | 81 |
| sharp | 0.5 | 96.5% | 92.8% | 93.6% | 8 | 7 |
| sharp | 0.7 | 95.4% | 95.9% | 85.5% | 4 | 16 |
| sharp | 0.8 | 94.2% | 95.7% | 80.9% | 4 | 21 |
| sharp | 0.9 | 92.1% | 97.5% | 70.9% | 2 | 32 |
