# Model speed benchmark

```json
{
  "generated_at": "2026-12-02T18:26:27+00:00",
  "device": "NVIDIA RTX A2000 8GB Laptop GPU",
  "torch": "2.14.1+cu130",
  "cpu_affinity": "0-15",
  "ultralytics": "8.4.225",
  "platform": "Windows-11-10.0.26200-SP0",
  "frames": 50,
  "clips": [
    "mixkit_4385-1080.mp4",
    "mixkit_4043-1080.mp4"
  ],
  "method": "end-to-end wall clock per predict() incl. pre/post-processing, CUDA synchronised, after 5 warm-up frames; batch size 1"
}
```

| Model | Frame | Mean ms | p50 ms | p95 ms | FPS | Pre ms | Inf ms | Post ms | Peak GPU MB | CPU % |
|---|---|---|---|---|---|---|---|---|---|---|
| yolo26s-pose@960 | 1920x1080 | 19.55 | 18.98 | 22.92 | 51.2 | 2.79 | 13.72 | 2.07 | 126.8 | 4.1 |
| yolo26s-pose@960/e2e | 1920x1080 | 19.52 | 18.08 | 25.48 | 51.2 | 2.6 | 15.08 | 0.91 | 126.8 | 3.6 |
| yolo26s-pose@960/e2e/fp16 | 1920x1080 | 18.77 | 16.98 | 30.24 | 53.3 | 2.58 | 14.54 | 0.74 | 79.0 | 3.7 |
| yolo26s-pose@960/fp16 | 1920x1080 | 19.57 | 18.91 | 26.44 | 51.1 | 2.48 | 14.24 | 1.96 | 79.0 | 3.8 |
| yolo26m-pose@960 | 1920x1080 | 34.12 | 33.8 | 37.33 | 29.3 | 2.89 | 27.35 | 2.7 | 216.3 | 3.9 |
| yolo26m-pose@960/e2e | 1920x1080 | 32.99 | 32.78 | 34.18 | 30.3 | 3.04 | 27.35 | 1.24 | 216.3 | 4.0 |
| yolo26m-pose@960/e2e/fp16 | 1920x1080 | 22.66 | 20.93 | 28.72 | 44.1 | 2.85 | 17.61 | 1.05 | 124.3 | 3.9 |
| yolo26m-pose@960/fp16 | 1920x1080 | 22.28 | 22.08 | 25.94 | 44.9 | 2.56 | 16.58 | 2.16 | 124.3 | 4.0 |
