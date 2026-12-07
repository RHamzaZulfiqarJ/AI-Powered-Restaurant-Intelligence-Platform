# Restart test on the stock clip (Module 2.10)

Clip `mixkit_4385-1080`, timers x 0.1. Restart at 7.3 s from a snapshot file, after an outage of 60 s.

Sessions in progress at the restart (T2, T3) resumed with the same id and start; sessions started later are shifted by the gap: **True**

| Table | Session (continuous) | Session (restarted) | Durations, continuous (s) | Durations, restarted (s) |
|---|---|---|---|---|
| BAR | {'session': 1, 'start_s': 11.666667} | {'session': 1, 'start_s': 71.666667} | {'empty': 11.7, 'occupied': 3.0} | {'empty': 11.3, 'occupied': 3.0, 'unobserved': 60.3} |
| T1 | - | - | {'empty': 14.7} | {'empty': 14.3, 'unobserved': 60.3} |
| T2 | {'session': 1, 'start_s': 3.0} | {'session': 1, 'start_s': 3.0} | {'away': 8.3, 'empty': 3.0, 'occupied': 3.3} | {'away': 7.3, 'empty': 3.0, 'occupied': 4.0, 'unobserved': 60.3} |
| T3 | {'session': 1, 'start_s': 3.333333} | {'session': 1, 'start_s': 3.333333} | {'empty': 3.3, 'occupied': 11.3} | {'empty': 3.3, 'occupied': 11.0, 'unobserved': 60.3} |
| T4 | {'session': 1, 'start_s': 12.333333} | {'session': 1, 'start_s': 72.333333} | {'empty': 12.3, 'occupied': 2.3} | {'empty': 12.0, 'occupied': 2.3, 'unobserved': 60.3} |
