# Seat association evaluation (Module 2.6)

Ground truth: derived from the posture and role labels (no table labels) (93 seated customers, 5 of them at no table). State `unknown` skipped. Per-table seated count at the nearest frame processed at the production rate. Warm-up: the seated dwell (or settling, if longer) from the start of each clip.

| Configuration | Group | Labels | MAE | Exact | Occupied agreement | Bias |
|---|---|---|---|---|---|---|
| configured | all | 86 | 0.465 | 0.767 | 0.814 | -0.419 |
| configured | after warm-up | 68 | 0.324 | 0.838 | 0.897 | -0.265 |
| configured | mixkit_12933-720 after warm-up | 8 | 0.0 | 1.0 | 1.0 | 0.0 |
| configured | mixkit_4385-1080 after warm-up | 60 | 0.367 | 0.817 | 0.883 | -0.3 |
| anchor=box | all | 86 | 0.465 | 0.767 | 0.814 | -0.419 |
| anchor=box | after warm-up | 68 | 0.324 | 0.838 | 0.897 | -0.265 |
| anchor=box | mixkit_12933-720 after warm-up | 8 | 0.0 | 1.0 | 1.0 | 0.0 |
| anchor=box | mixkit_4385-1080 after warm-up | 60 | 0.367 | 0.817 | 0.883 | -0.3 |
| dwell=0s | all | 86 | 0.337 | 0.826 | 0.86 | -0.291 |
| dwell=0s | after warm-up | 74 | 0.23 | 0.878 | 0.919 | -0.176 |
| dwell=0s | mixkit_12933-720 after warm-up | 9 | 0.0 | 1.0 | 1.0 | 0.0 |
| dwell=0s | mixkit_4385-1080 after warm-up | 65 | 0.262 | 0.862 | 0.908 | -0.2 |
| dwell=1s | all | 86 | 0.337 | 0.826 | 0.86 | -0.291 |
| dwell=1s | after warm-up | 74 | 0.23 | 0.878 | 0.919 | -0.176 |
| dwell=1s | mixkit_12933-720 after warm-up | 9 | 0.0 | 1.0 | 1.0 | 0.0 |
| dwell=1s | mixkit_4385-1080 after warm-up | 65 | 0.262 | 0.862 | 0.908 | -0.2 |
| dwell=2s | all | 86 | 0.337 | 0.826 | 0.86 | -0.291 |
| dwell=2s | after warm-up | 74 | 0.23 | 0.878 | 0.919 | -0.176 |
| dwell=2s | mixkit_12933-720 after warm-up | 9 | 0.0 | 1.0 | 1.0 | 0.0 |
| dwell=2s | mixkit_4385-1080 after warm-up | 65 | 0.262 | 0.862 | 0.908 | -0.2 |
| dwell=5s | all | 86 | 0.64 | 0.721 | 0.744 | -0.616 |
| dwell=5s | after warm-up | 56 | 0.482 | 0.821 | 0.857 | -0.446 |
| dwell=5s | mixkit_12933-720 after warm-up | 6 | 0.0 | 1.0 | 1.0 | 0.0 |
| dwell=5s | mixkit_4385-1080 after warm-up | 50 | 0.54 | 0.8 | 0.84 | -0.5 |
| tolerance=0.1 | all | 86 | 0.57 | 0.686 | 0.791 | -0.523 |
| tolerance=0.1 | after warm-up | 68 | 0.456 | 0.735 | 0.868 | -0.397 |
| tolerance=0.1 | mixkit_12933-720 after warm-up | 8 | 1.125 | 0.125 | 0.75 | -1.125 |
| tolerance=0.1 | mixkit_4385-1080 after warm-up | 60 | 0.367 | 0.817 | 0.883 | -0.3 |
| tolerance=0.5 | all | 86 | 0.465 | 0.767 | 0.814 | -0.419 |
| tolerance=0.5 | after warm-up | 68 | 0.324 | 0.838 | 0.897 | -0.265 |
| tolerance=0.5 | mixkit_12933-720 after warm-up | 8 | 0.0 | 1.0 | 1.0 | 0.0 |
| tolerance=0.5 | mixkit_4385-1080 after warm-up | 60 | 0.367 | 0.817 | 0.883 | -0.3 |
