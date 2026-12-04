# Face anonymisation check

- 30 sampled frames per clip; checker: YuNet 2023mar at full resolution, thresholds 0.6 and 0.3
- Values = faces the checker still finds (sum over frames). 'original' = baseline.

| Clip | Configuration | People detected | Faces @0.6 | Faces @0.3 | Anonymise ms/frame |
|---|---|---|---|---|---|
| mixkit_4385-1080 | original (no blur) | 173 | 107 | 189 | 0.0 |
| mixkit_4385-1080 | pose | 173 | 2 | 24 | 7.1 |
| mixkit_4385-1080 | pose+cand>=0.05 | 173 | 2 | 23 | 6.2 |
| mixkit_4385-1080 | pose+face | 173 | 2 | 20 | 166.3 |
| mixkit_4385-1080 | pose+cand>=0.05+face (configured) | 173 | 2 | 16 | 161.5 |
| mixkit_12933-720 | original (no blur) | 66 | 57 | 63 | 0.0 |
| mixkit_12933-720 | pose | 66 | 0 | 1 | 2.6 |
| mixkit_12933-720 | pose+cand>=0.05 | 66 | 0 | 1 | 3.6 |
| mixkit_12933-720 | pose+face | 66 | 0 | 1 | 119.5 |
| mixkit_12933-720 | pose+cand>=0.05+face (configured) | 66 | 0 | 1 | 124.1 |
| mixkit_4043-1080 | original (no blur) | 361 | 294 | 595 | 0.0 |
| mixkit_4043-1080 | pose | 361 | 24 | 168 | 9.5 |
| mixkit_4043-1080 | pose+cand>=0.05 | 361 | 15 | 150 | 6.1 |
| mixkit_4043-1080 | pose+face | 361 | 6 | 132 | 159.0 |
| mixkit_4043-1080 | pose+cand>=0.05+face (configured) | 361 | 4 | 128 | 161.1 |
