# Table detection: COCO 'dining table' vs open-vocabulary

2026-12-08T17:22:55+00:00; yolo26s@960 vs yoloe-26s-seg@960[9 prompts] (prompts: table, dining table, desk, office desk, coffee table, counter, bar counter, workbench, picnic table; conf 0.15); GPU peak MB {'coco_only': 122.3, 'coco_and_open_vocab': 214.7}

| Source | Detector | Tables found | Matched / hand | Extra | Best IoU per hand table | Raw per frame | ms p50 |
|---|---|---|---|---|---|---|---|
| stock 4385 (restaurant, raised) | coco | 4 | 3 / 5 | 1 | [0.93, 0.79, 0.22, 0.56, 0.0] | 7.8 | 17.1 |
| stock 4385 (restaurant, raised) | open_vocab | 3 | 1 / 5 | 2 | [0.69, 0.08, 0.15, 0.41, 0.22] | 6.07 | 23.7 |
| stock 4385 (restaurant, raised) | both | 3 | 1 / 5 | 2 | [0.94, 0.08, 0.16, 0.4, 0.22] | - | - |
| stock 12933 (close-up) | coco | 1 | 1 / 1 | 0 | [0.94] | 2.8 | 17.3 |
| stock 12933 (close-up) | open_vocab | 1 | 1 / 1 | 0 | [0.66] | 1.5 | 22.9 |
| stock 12933 (close-up) | both | 1 | 1 / 1 | 0 | [0.69] | - | - |
| camera ipcam | coco | 0 | - | - | [] | 0.0 | 15.9 |
| camera ipcam | open_vocab | 0 | - | - | [] | 0.0 | 20.9 |
| camera ipcam | both | 0 | - | - | [] | - | - |
