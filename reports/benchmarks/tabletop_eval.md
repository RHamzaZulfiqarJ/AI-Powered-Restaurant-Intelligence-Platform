# Tabletop evaluation (Module 2.9)

## Stock clip mixkit_4385-1080 (timers x 0.1), decision per second

Per table: `has_items` per second (I = items, . = clear, ? = covered) and state.

- **T1** `II.............`  (0:emp 1:emp 2:emp 3:emp 4:emp 5:emp 6:emp 7:emp 8:emp 9:emp 10:emp 11:emp 12:emp 13:emp 14:emp)
- **T2** `????I?II.....II`  (0:emp 1:emp 2:emp 3:emp 4:emp 5:occ 6:occ 7:occ 8:occ 9:occ 10:awa 11:awa 12:awa 13:awa 14:awa)
- **T3** `?IIIIIIIIIII?II`  (0:emp 1:emp 2:emp 3:emp 4:emp 5:emp 6:occ 7:occ 8:occ 9:occ 10:occ 11:occ 12:occ 13:occ 14:occ)
- **T4** `II...IIIII.????`  (0:emp 1:emp 2:emp 3:emp 4:emp 5:emp 6:emp 7:emp 8:emp 9:emp 10:emp 11:emp 12:emp 13:emp 14:emp)
- **BAR** `...............`  (0:emp 1:emp 2:emp 3:emp 4:emp 5:emp 6:emp 7:emp 8:emp 9:emp 10:emp 11:emp 12:emp 13:emp 14:occ)

Transitions: T2@5.0s empty->occupied (guests seated); T3@5.3s empty->occupied (guests seated); T2@10.0s occupied->away (nobody seated); BAR@13.7s empty->occupied (guests seated); T4@14.3s empty->occupied (guests seated)

## Cleaning delay on synthetic test streams

20 sessions per row: 2 guests for 20 min leave 2 items; staff clear the table a known time after the Away grace. Item detection noise per check: item missed, false item; guests cover the tabletop in 70 % of checks while seated.

| Item missed | False item | True cleaning delay (s) | Needs Cleaning detected | Delay error mean (s) | Delay error worst (s) |
|---|---|---|---|---|---|
| 0.0 | 0.0 | 60 | 1.00 | 10.0 | 10.0 |
| 0.0 | 0.0 | 300 | 1.00 | 10.0 | 10.0 |
| 0.0 | 0.0 | 900 | 1.00 | 10.0 | 10.0 |
| 0.3 | 0.02 | 60 | 1.00 | 9.5 | 15.0 |
| 0.3 | 0.02 | 300 | 1.00 | 8.2 | 15.0 |
| 0.3 | 0.02 | 900 | 1.00 | 9.0 | 10.0 |
| 0.5 | 0.05 | 60 | 1.00 | 6.8 | 15.0 |
| 0.5 | 0.05 | 300 | 1.00 | 7.0 | 35.0 |
| 0.5 | 0.05 | 900 | 1.00 | -14.2 | -410.0 |
