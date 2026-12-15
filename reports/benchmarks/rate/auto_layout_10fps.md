# Automatic table layout vs hand-drawn layouts (stock clips)

2026-12-11T19:43:57+00:00; clips looped x3; timers x0.1; a table matches at tabletop IoU >= 0.5; processing rate: 10 FPS (nearest frame stride)

| Clip | Hand tables | Auto tables | Matched | Extra | Capacity hand / auto | First layout | Changes | State agree | Party agree | Seated agree |
|---|---|---|---|---|---|---|---|---|---|---|
| mixkit_4385-1080 | 5 | 5 | 4 | A5 | 15 / 15 | 1.3 s | 11 | 88.7 % | 83.4 % | 90.8 % |
| mixkit_12933-720 | 1 | 1 | 1 | - | 2 / 6 | 1.6 s | 7 | 100.0 % | 100.0 % | 95.4 % |

| Clip | Hand table | Auto table | Tabletop IoU | Capacity hand / auto | State agree | Party agree |
|---|---|---|---|---|---|---|
| mixkit_4385-1080 | T1 | A3 | 0.88 | 2 / 2 | 100.0 % | 100.0 % |
| mixkit_4385-1080 | T2 | A4 | 0.79 | 2 / 3 | 81.9 % | 77.5 % |
| mixkit_4385-1080 | T3 | A2 | 0.7 | 2 / 2 | 89.5 % | 53.8 % |
| mixkit_4385-1080 | T4 | A1 | 0.92 | 5 / 5 | 83.5 % | 99.8 % |
| mixkit_4385-1080 | BAR | (none) | 0.0 | 4 / - | - % | - % |
| mixkit_12933-720 | T1 | A1 | 0.89 | 2 / 6 | 100.0 % | 100.0 % |
