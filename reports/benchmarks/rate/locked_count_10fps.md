# Locked count evaluation (Module 2.8)

## Scenarios with known party size (20 seeds, 10 FPS, configured timers)

Noise = (guest missed, false seated blip, dropped frame) per frame: light (0.1, 0.01, 0.02), moderate (0.3, 0.03, 0.05), heavy (0.5, 0.05, 0.1). *Settled* excludes the settling time after each true change.

| Scenario | Noise | Accuracy | Settled accuracy (mean / worst run) | Longest wrong stretch, settled (s, worst run) | Count changes / hour |
|---|---|---|---|---|---|
| couple, third guest joins, one leaves early | light | 0.815 | 1.0 / 1.0 | 0.1 | 5.6 |
| couple, third guest joins, one leaves early | moderate | 0.815 | 1.0 / 1.0 | 0.1 | 5.6 |
| couple, third guest joins, one leaves early | heavy | 0.523 | 0.582 / 0.582 | 864.0 | 2.8 |
| family of four, waiters hide two guests 30 s every 2 min | light | 0.859 | 1.0 / 1.0 | 0.1 | 3.2 |
| family of four, waiters hide two guests 30 s every 2 min | moderate | 0.858 | 0.999 / 0.977 | 43.9 | 3.3 |
| family of four, waiters hide two guests 30 s every 2 min | heavy | 0.109 | 0.126 / 0.08 | 1774.0 | 3.2 |
| one long occlusion (90 s, two of three guests) | light | 0.817 | 1.0 / 1.0 | 0.1 | 4.1 |
| one long occlusion (90 s, two of three guests) | moderate | 0.817 | 1.0 / 1.0 | 0.1 | 4.1 |
| one long occlusion (90 s, two of three guests) | heavy | 0.308 | 0.376 / 0.109 | 1264.0 | 4.1 |
| visitor stops by for 20 s | light | 0.81 | 1.0 / 1.0 | 0.1 | 4.3 |
| visitor stops by for 20 s | moderate | 0.81 | 1.0 / 1.0 | 0.1 | 4.3 |
| visitor stops by for 20 s | heavy | 0.81 | 1.0 / 1.0 | 0.1 | 4.3 |

## Stock clips (timers x 0.1): locked count vs derived human truth

| Clip | Table observations (after warm-up) | Exact | MAE | Bias |
|---|---|---|---|---|
| mixkit_12933-720 | 7 | 0.857 | 0.286 | -0.286 |
| mixkit_4385-1080 | 55 | 0.582 | 0.891 | -0.309 |
