# Evaluation - public_mixkit

Generated 2026-12-04T14:29:48+00:00.

## People counts

Labels `data\ground_truth\public_mixkit_counts.csv` (sha256 `7ddbafa3c3dc`). Correct = inside the certain..certain+uncertain band.

| Clip | Scored | Raw within band | Raw MAE | Smoothed within band | Smoothed MAE |
|---|---|---|---|---|---|
| mixkit_12933-720 | 6 | 6/6 | 0.0 | 6/6 | 0.0 |
| mixkit_29050-720 | no detection log | | | | |
| mixkit_4195-720 | no detection log | | | | |
| mixkit_4385-1080 | 8 | 7/8 | 0.125 | 6/8 | 0.25 |

## Person detection (box level)

Labels `data\ground_truth\public_mixkit_boxes.json` (sha256 `6562555f3306`); IoU >= 0.5; detections with confidence >= 0.25.

| Clip | Frames | Prefilled | TP | FP | FN | Precision | Recall | F1 | Mean IoU |
|---|---|---|---|---|---|---|---|---|---|
| mixkit_4385-1080 | 15 | 15 | 82 | 0 | 12 | 1.0 | 0.8723 | 0.9318 | 0.995 |
| **Total** | | | 82 | 0 | 12 | **1.0** | **0.8723** | **0.9318** | 0.995 |

## Provenance

| Detection log | sha256 |
|---|---|
| mixkit_12933-720 | `99c3c441b456` |
| mixkit_4385-1080 | `44a422b4f30e` |
