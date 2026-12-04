# Face anonymisation check

- 30 sampled frames per clip; checker: YuNet 2023mar at full resolution, thresholds 0.6 and 0.3
- Values = faces the checker still finds (sum over frames). 'original' = baseline.

| Clip | Configuration | People detected | Faces @0.6 | Faces @0.3 | Anonymise ms/frame |
|---|---|---|---|---|---|
| mixkit_4385-1080 | original (no blur) | 173 | 107 | 189 | 0.0 |
| mixkit_4385-1080 | pose | 173 | 2 | 24 | 4.2 |
| mixkit_4385-1080 | pose+face@full | 173 | 2 | 20 | 119.3 |
| mixkit_4385-1080 | pose+face@1280 | 173 | 4 | 20 | 228.3 |
| mixkit_4385-1080 | pose+face@960 | 173 | 2 | 25 | 135.3 |
| mixkit_12933-720 | original (no blur) | 66 | 57 | 63 | 0.0 |
| mixkit_12933-720 | pose | 66 | 0 | 1 | 3.1 |
| mixkit_12933-720 | pose+face@full | 66 | 0 | 1 | 80.7 |
| mixkit_12933-720 | pose+face@1280 | 66 | 0 | 1 | 83.7 |
| mixkit_12933-720 | pose+face@960 | 66 | 0 | 1 | 72.1 |
| mixkit_4043-1080 | original (no blur) | 361 | 294 | 595 | 0.0 |
| mixkit_4043-1080 | pose | 361 | 24 | 168 | 8.2 |
| mixkit_4043-1080 | pose+face@full | 361 | 6 | 132 | 305.1 |
| mixkit_4043-1080 | pose+face@1280 | 361 | 8 | 137 | 118.7 |
| mixkit_4043-1080 | pose+face@960 | 361 | 17 | 144 | 91.1 |
