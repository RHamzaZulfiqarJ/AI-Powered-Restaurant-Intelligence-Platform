# Posture evaluation (Module 2.4)

Labels: `public_mixkit_posture.json`: 230 people (0 not found in the current logs). Track methods replayed at 15 FPS; 10 labelled people not seen by the pipeline at the nearest processed frame (counted as Unknown). Motion used on: mixkit_12933-720. Truth `unknown` = the labeller could not tell.

| Group | Method | Labelled | Sitting acc. | Standing acc. | Unknown rate | Decided precision | Contradictions |
|---|---|---|---|---|---|---|---|
| all | frame | 230 | 0.222 | 0.311 | 0.757 | 0.982 | 1 |
| all | frame+motion | 230 | 0.222 | 0.311 | 0.757 | 0.982 | 1 |
| all | frame@3fps | 230 | 0.216 | 0.333 | 0.748 | 0.948 | 3 |
| all | track legs | 230 | 0.297 | 0.356 | 0.674 | 0.947 | 4 |
| all | track | 230 | 0.297 | 0.4 | 0.665 | 0.948 | 4 |
| legs hidden | frame | 170 | 0.0 | 0.0 | 1.0 | - | 0 |
| legs hidden | frame+motion | 170 | 0.0 | 0.0 | 1.0 | - | 0 |
| legs hidden | frame@3fps | 170 | 0.0 | 0.036 | 0.988 | 0.5 | 1 |
| legs hidden | track legs | 170 | 0.099 | 0.036 | 0.9 | 0.882 | 2 |
| legs hidden | track | 170 | 0.099 | 0.107 | 0.888 | 0.895 | 2 |
| clip mixkit_12933-720 | frame | 24 | 0.0 | 0.0 | 1.0 | - | 0 |
| clip mixkit_12933-720 | frame+motion | 24 | 0.0 | 0.0 | 1.0 | - | 0 |
| clip mixkit_12933-720 | frame@3fps | 24 | 0.0 | 0.0 | 1.0 | - | 0 |
| clip mixkit_12933-720 | track legs | 24 | 0.0 | 0.0 | 1.0 | - | 0 |
| clip mixkit_12933-720 | track | 24 | 0.0 | 1.0 | 0.917 | 1.0 | 0 |
| clip mixkit_4043-1080 | frame | 124 | 0.087 | 0.188 | 0.879 | 0.933 | 1 |
| clip mixkit_4043-1080 | frame+motion | 124 | 0.087 | 0.188 | 0.879 | 0.933 | 1 |
| clip mixkit_4043-1080 | frame@3fps | 124 | 0.076 | 0.219 | 0.863 | 0.824 | 3 |
| clip mixkit_4043-1080 | track legs | 124 | 0.109 | 0.188 | 0.839 | 0.8 | 4 |
| clip mixkit_4043-1080 | track | 124 | 0.109 | 0.188 | 0.839 | 0.8 | 4 |
| legs visible | frame | 60 | 0.953 | 0.824 | 0.067 | 0.982 | 1 |
| legs visible | frame+motion | 60 | 0.953 | 0.824 | 0.067 | 0.982 | 1 |
| legs visible | frame@3fps | 60 | 0.93 | 0.824 | 0.067 | 0.964 | 2 |
| legs visible | track legs | 60 | 0.953 | 0.882 | 0.033 | 0.966 | 2 |
| legs visible | track | 60 | 0.953 | 0.882 | 0.033 | 0.966 | 2 |
| clip mixkit_4385-1080 | frame | 82 | 0.465 | 0.727 | 0.5 | 1.0 | 0 |
| clip mixkit_4385-1080 | frame+motion | 82 | 0.465 | 0.727 | 0.5 | 1.0 | 0 |
| clip mixkit_4385-1080 | frame@3fps | 82 | 0.465 | 0.727 | 0.5 | 1.0 | 0 |
| clip mixkit_4385-1080 | track legs | 82 | 0.634 | 0.909 | 0.329 | 1.0 | 0 |
| clip mixkit_4385-1080 | track | 82 | 0.634 | 0.909 | 0.329 | 1.0 | 0 |

Confusion matrix (all, track): rows = truth, columns = predicted

| truth \ predicted | sitting | standing | unknown |
|---|---|---|---|
| sitting | 55 | 4 | 126 |
| standing | 0 | 18 | 27 |
| unknown | 0 | 0 | 0 |

Why frame+motion said Unknown: legs not visible 170, ambiguous bend 4
