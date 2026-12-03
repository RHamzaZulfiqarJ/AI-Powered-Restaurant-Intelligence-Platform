# Model accuracy / agreement

```json
{
  "generated_at": "2026-12-02T18:27:16+00:00",
  "reference_model": "yolo26x@1280",
  "reference_count_accuracy": 0.9,
  "reference_count_mae": 0.1,
  "frames_total": 28,
  "frames_labelled": 20,
  "clips": [
    "mixkit_12933-720",
    "mixkit_29050-720",
    "mixkit_4043-1080",
    "mixkit_4195-720",
    "mixkit_4385-1080"
  ],
  "conf_threshold": 0.25,
  "notes": "Reference agreement is NOT accuracy: reference is a model, not ground truth."
}
```

| Model | Count acc | Count MAE | False ppl (empty) | Ref P | Ref R | Ref F1 | Dup pairs | Hip+knee visible |
|---|---|---|---|---|---|---|---|---|
| yolo26s-pose@960 | 0.95 | 0.05 | 0 | 0.962 | 0.761 | 0.85 | 0 | 0.2327 |
| yolo26s-pose@960/e2e | 0.9 | 0.1 | 0 | 0.937 | 0.736 | 0.825 | 4 | 0.2152 |
| yolo26s-pose@960/fp16 | 0.95 | 0.05 | 0 | 0.962 | 0.761 | 0.85 | 0 | 0.2327 |
| yolo26m-pose@960 | 1.0 | 0.0 | 0 | 0.962 | 0.756 | 0.847 | 0 | 0.2025 |
| yolo26m-pose@960/e2e | 0.95 | 0.05 | 0 | 0.936 | 0.726 | 0.818 | 4 | 0.1987 |
| yolo26m-pose@960/fp16 | 0.95 | 0.05 | 0 | 0.962 | 0.761 | 0.85 | 0 | 0.2075 |
