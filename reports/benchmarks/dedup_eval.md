# Duplicate removal evaluation (Module 2.2)

Config (evaluated as enabled): containment >= 0.8, IoU >= 0.7, keypoints conf >= 0.5, >= 3 shared, max distance 0.15.

| Clip | People | Overlapping pairs | Duplicate | Distinct | Undecided | Would remove | Box TP/FP/FN before -> after | Count within band (raw) before -> after |
|---|---|---|---|---|---|---|---|---|
| mixkit_4385-1080 | 2019 | 10 | 5 | 5 | 0 | 5 | 82/0/12 -> 82/0/12 | 7/8 -> 7/8 |
| mixkit_12933-720 | 697 | 4 | 0 | 3 | 1 | 0 | no labels | 6/6 -> 6/6 |
| mixkit_4043-1080 | 5553 | 166 | 17 | 107 | 42 | 17 | no labels | no labels |

Review sheets (git-ignored, faces pixelated): `C:\Pinnacloid\AI-Powered Restaurant Intelligence Platform\data\processed\dedup_review`
