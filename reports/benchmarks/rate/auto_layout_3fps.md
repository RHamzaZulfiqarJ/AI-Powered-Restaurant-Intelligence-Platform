# Automatic table layout vs hand-drawn layouts (stock clips)

2026-12-11T19:38:21+00:00; clips looped x3; timers x0.1; a table matches at tabletop IoU >= 0.5; processing rate: 3 FPS (nearest frame stride)

| Clip | Hand tables | Auto tables | Matched | Extra | Capacity hand / auto | First layout | Changes | State agree | Party agree | Seated agree |
|---|---|---|---|---|---|---|---|---|---|---|
| mixkit_4385-1080 | 5 | 5 | 4 | A5 | 15 / 13 | 1.3 s | 6 | 89.1 % | 83.7 % | 81.8 % |
| mixkit_12933-720 | 1 | 1 | 1 | - | 2 / 6 | 1.3 s | 5 | 100.0 % | 100.0 % | 96.7 % |

| Clip | Hand table | Auto table | Tabletop IoU | Capacity hand / auto | State agree | Party agree |
|---|---|---|---|---|---|---|
| mixkit_4385-1080 | T1 | A3 | 0.93 | 2 / 2 | 100.0 % | 100.0 % |
| mixkit_4385-1080 | T2 | A4 | 0.79 | 2 / 2 | 99.2 % | 100.0 % |
| mixkit_4385-1080 | T3 | A2 | 0.66 | 2 / 2 | 100.0 % | 72.5 % |
| mixkit_4385-1080 | T4 | A1 | 0.92 | 5 / 4 | 56.9 % | 62.3 % |
| mixkit_4385-1080 | BAR | (none) | 0.0 | 4 / - | - % | - % |
| mixkit_12933-720 | T1 | A1 | 0.88 | 2 / 6 | 100.0 % | 100.0 % |
