# Face anonymisation check

- 30 sampled frames per clip; checker: YuNet 2023mar at full resolution, thresholds 0.6 and 0.3
- Values = faces the checker still finds (sum over frames). 'original' = baseline.

| Clip | Configuration | People detected | Faces @0.6 | Faces @0.3 | Anonymise ms/frame |
|---|---|---|---|---|---|
| mixkit_4385-1080 | original (no blur) | 173 | 107 | 189 | 0.0 |
| mixkit_4385-1080 | pose | 173 | 2 | 24 | 10.5 |
| mixkit_4385-1080 | pose+cand>=0.05 | 173 | 2 | 23 | 6.2 |
| mixkit_4385-1080 | pose+face | 173 | 2 | 20 | 268.2 |
| mixkit_4385-1080 | pose+cand>=0.05+face (configured) | 173 | 2 | 16 | 266.4 |
| mixkit_4385-1080 | original @ 1280 wide | 173 | 109 | 198 | 0.0 |
| mixkit_4385-1080 | configured, blurred then shrunk @ 1280 wide | 173 | 5 | 25 | 285.3 |
| mixkit_4385-1080 | configured, shrunk then blurred @ 1280 wide | 173 | 2 | 23 | 136.9 |
