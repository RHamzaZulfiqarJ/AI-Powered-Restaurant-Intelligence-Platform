# Table state machine evaluation (Module 2.7)

## Scenario replays (20 noise seeds each, 3 FPS, plan default timers)

Noise = (seated people missed, false one-frame seated blip, dropped frame) per frame: light (0.1, 0.01, 0.02), moderate (0.3, 0.03, 0.05), heavy (0.5, 0.05, 0.1). Compared with the clean run of the same scenario.

| Scenario | Noise | Expected transitions (clean) | Missed (mean) | False (mean) | False / hour | Mean delay (s) |
|---|---|---|---|---|---|---|
| meal with restroom and smoke breaks | light | empty->occupied, occupied->away, away->occupied, occupied->away, away->needs_cleaning, needs_cleaning->empty | 0.0 | 0.0 | 0.0 | 0.2 |
| meal with restroom and smoke breaks | moderate | same | 0.1 | 0.15 | 0.15 | 0.2 |
| meal with restroom and smoke breaks | heavy | same | 0.55 | 1.45 | 1.43 | 0.7 |
| quick coffee | light | empty->occupied, occupied->away, away->empty | 0.0 | 0.0 | 0.0 | 0.1 |
| quick coffee | moderate | same | 0.0 | 0.0 | 0.0 | 0.4 |
| quick coffee | heavy | same | 0.15 | 0.45 | 1.56 | 1.0 |
| waiter visits an empty table | light |  | 0.0 | 0.0 | 0.0 | None |
| waiter visits an empty table | moderate | same | 0.0 | 0.0 | 0.0 | None |
| waiter visits an empty table | heavy | same | 0.0 | 0.0 | 0.0 | None |
| camera outage during a meal | light | empty->occupied, occupied->unknown, unknown->occupied, occupied->away, away->empty | 0.0 | 0.0 | 0.0 | 0.3 |
| camera outage during a meal | moderate | same | 0.0 | 0.0 | 0.0 | 0.2 |
| camera outage during a meal | heavy | same | 0.2 | 0.5 | 1.01 | 0.4 |
| crowd at a 4-seat table | light | empty->occupied, occupied->needs_verification, needs_verification->occupied | 0.0 | 0.0 | 0.0 | -0.1 |
| crowd at a 4-seat table | moderate | same | 2.0 | 0.0 | 0.0 | -0.4 |
| crowd at a 4-seat table | heavy | same | 2.0 | 0.0 | 0.0 | -1.2 |

## Stock clips (timers x 0.1): pipeline vs derived human truth

| Clip | Truth transitions | Pipeline transitions | Matched | Missed | False | Mean delay (s) |
|---|---|---|---|---|---|---|
| mixkit_12933-720 | 1 | 1 | 1 | 0 | 0 | 3.0 |
| mixkit_4385-1080 | 4 | 5 | 4 | 0 | 1 | 2.17 |

`mixkit_12933-720` truth: T1@2.0s empty->occupied

`mixkit_12933-720` pipeline: T1@5.0s empty->occupied

`mixkit_4385-1080` truth: T2@2.0s empty->occupied; T3@2.0s empty->occupied; T2@11.0s occupied->away; T4@11.0s empty->occupied

`mixkit_4385-1080` pipeline: T2@5.0s empty->occupied; T3@5.3s empty->occupied; T2@10.0s occupied->away; BAR@13.7s empty->occupied; T4@14.3s empty->occupied
