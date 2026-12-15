# Seat association evaluation (Module 2.6)

Ground truth: derived from the posture and role labels (no table labels) (93 seated customers, 5 of them at no table). State `unknown` skipped. Per-table seated count at the nearest frame processed at 15 FPS. Warm-up: the seated dwell (or settling, if longer) from the start of each clip.

| Configuration | Group | Labels | MAE | Exact | Occupied agreement | Bias |
|---|---|---|---|---|---|---|
| configured | all | 86 | 0.488 | 0.756 | 0.849 | -0.488 |
| configured | after warm-up | 68 | 0.353 | 0.824 | 0.941 | -0.353 |
| configured | mixkit_12933-720 after warm-up | 8 | 0.0 | 1.0 | 1.0 | 0.0 |
| configured | mixkit_4385-1080 after warm-up | 60 | 0.4 | 0.8 | 0.933 | -0.4 |
| anchor=box | all | 86 | 0.488 | 0.756 | 0.849 | -0.488 |
| anchor=box | after warm-up | 68 | 0.353 | 0.824 | 0.941 | -0.353 |
| anchor=box | mixkit_12933-720 after warm-up | 8 | 0.0 | 1.0 | 1.0 | 0.0 |
| anchor=box | mixkit_4385-1080 after warm-up | 60 | 0.4 | 0.8 | 0.933 | -0.4 |
| dwell=0s | all | 86 | 0.395 | 0.802 | 0.884 | -0.395 |
| dwell=0s | after warm-up | 74 | 0.297 | 0.851 | 0.946 | -0.297 |
| dwell=0s | mixkit_12933-720 after warm-up | 9 | 0.0 | 1.0 | 1.0 | 0.0 |
| dwell=0s | mixkit_4385-1080 after warm-up | 65 | 0.338 | 0.831 | 0.938 | -0.338 |
| dwell=1s | all | 86 | 0.395 | 0.802 | 0.884 | -0.395 |
| dwell=1s | after warm-up | 74 | 0.297 | 0.851 | 0.946 | -0.297 |
| dwell=1s | mixkit_12933-720 after warm-up | 9 | 0.0 | 1.0 | 1.0 | 0.0 |
| dwell=1s | mixkit_4385-1080 after warm-up | 65 | 0.338 | 0.831 | 0.938 | -0.338 |
| dwell=2s | all | 86 | 0.395 | 0.802 | 0.884 | -0.395 |
| dwell=2s | after warm-up | 74 | 0.297 | 0.851 | 0.946 | -0.297 |
| dwell=2s | mixkit_12933-720 after warm-up | 9 | 0.0 | 1.0 | 1.0 | 0.0 |
| dwell=2s | mixkit_4385-1080 after warm-up | 65 | 0.338 | 0.831 | 0.938 | -0.338 |
| dwell=5s | all | 86 | 0.663 | 0.686 | 0.756 | -0.663 |
| dwell=5s | after warm-up | 56 | 0.518 | 0.768 | 0.875 | -0.518 |
| dwell=5s | mixkit_12933-720 after warm-up | 6 | 0.0 | 1.0 | 1.0 | 0.0 |
| dwell=5s | mixkit_4385-1080 after warm-up | 50 | 0.58 | 0.74 | 0.86 | -0.58 |
| tolerance=0.1 | all | 86 | 0.593 | 0.674 | 0.826 | -0.593 |
| tolerance=0.1 | after warm-up | 68 | 0.485 | 0.721 | 0.912 | -0.485 |
| tolerance=0.1 | mixkit_12933-720 after warm-up | 8 | 1.125 | 0.125 | 0.75 | -1.125 |
| tolerance=0.1 | mixkit_4385-1080 after warm-up | 60 | 0.4 | 0.8 | 0.933 | -0.4 |
| tolerance=0.5 | all | 86 | 0.488 | 0.756 | 0.849 | -0.488 |
| tolerance=0.5 | after warm-up | 68 | 0.353 | 0.824 | 0.941 | -0.353 |
| tolerance=0.5 | mixkit_12933-720 after warm-up | 8 | 0.0 | 1.0 | 1.0 | 0.0 |
| tolerance=0.5 | mixkit_4385-1080 after warm-up | 60 | 0.4 | 0.8 | 0.933 | -0.4 |
