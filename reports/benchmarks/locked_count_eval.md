# Locked count evaluation (Module 2.8)

## Scenarios with known party size (20 seeds, 3 FPS, configured timers)

Noise = (guest missed, false seated blip, dropped frame) per frame: light (0.1, 0.01, 0.02), moderate (0.3, 0.03, 0.05), heavy (0.5, 0.05, 0.1). *Settled* excludes the settling time after each true change.

| Scenario | Noise | Accuracy | Settled accuracy (mean / worst run) | Longest wrong stretch, settled (s, worst run) | Count changes / hour |
|---|---|---|---|---|---|
| couple, third guest joins, one leaves early | light | 0.815 | 1.0 / 1.0 | 0.3 | 5.6 |
| couple, third guest joins, one leaves early | moderate | 0.798 | 0.982 / 0.94 | 124.0 | 5.6 |
| couple, third guest joins, one leaves early | heavy | 0.494 | 0.547 / 0.337 | 864.0 | 3.0 |
| family of four, waiters hide two guests 30 s every 2 min | light | 0.858 | 1.0 / 1.0 | 0.3 | 3.2 |
| family of four, waiters hide two guests 30 s every 2 min | moderate | 0.834 | 0.972 / 0.608 | 754.7 | 3.4 |
| family of four, waiters hide two guests 30 s every 2 min | heavy | 0.099 | 0.113 / 0.031 | 1774.0 | 3.3 |
| one long occlusion (90 s, two of three guests) | light | 0.817 | 1.0 / 1.0 | 0.3 | 4.1 |
| one long occlusion (90 s, two of three guests) | moderate | 0.817 | 1.0 / 1.0 | 0.3 | 4.1 |
| one long occlusion (90 s, two of three guests) | heavy | 0.339 | 0.413 / 0.074 | 1264.0 | 4.0 |
| visitor stops by for 20 s | light | 0.809 | 1.0 / 1.0 | 0.3 | 4.3 |
| visitor stops by for 20 s | moderate | 0.809 | 1.0 / 1.0 | 0.3 | 4.3 |
| visitor stops by for 20 s | heavy | 0.763 | 0.944 / 0.695 | 411.3 | 4.7 |

## Stock clips (timers x 0.1): locked count vs derived human truth

| Clip | Table observations (after warm-up) | Exact | MAE | Bias |
|---|---|---|---|---|
| mixkit_12933-720 | 7 | 0.857 | 0.286 | -0.286 |
| mixkit_4385-1080 | 55 | 0.582 | 0.927 | -0.236 |
