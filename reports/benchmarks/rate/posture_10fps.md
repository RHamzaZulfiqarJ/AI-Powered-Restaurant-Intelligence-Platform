# Posture evaluation (Module 2.4)

Labels: `public_mixkit_posture.json`: 230 people (0 not found in the current logs). Track methods replayed at 10 FPS; 0 labelled people not seen by the pipeline at the nearest processed frame (counted as Unknown). Motion used on: mixkit_12933-720. Truth `unknown` = the labeller could not tell.

| Group | Method | Labelled | Sitting acc. | Standing acc. | Unknown rate | Decided precision | Contradictions |
|---|---|---|---|---|---|---|---|
| all | frame | 230 | 0.222 | 0.311 | 0.757 | 0.982 | 1 |
| all | frame+motion | 230 | 0.222 | 0.311 | 0.757 | 0.982 | 1 |
| all | frame@3fps | 230 | 0.222 | 0.311 | 0.757 | 0.982 | 1 |
| all | track legs | 230 | 0.292 | 0.4 | 0.678 | 0.973 | 2 |
| all | track | 230 | 0.292 | 0.444 | 0.67 | 0.974 | 2 |
| legs hidden | frame | 170 | 0.0 | 0.0 | 1.0 | - | 0 |
| legs hidden | frame+motion | 170 | 0.0 | 0.0 | 1.0 | - | 0 |
| legs hidden | frame@3fps | 170 | 0.0 | 0.0 | 1.0 | - | 0 |
| legs hidden | track legs | 170 | 0.085 | 0.071 | 0.912 | 0.933 | 1 |
| legs hidden | track | 170 | 0.085 | 0.143 | 0.9 | 0.941 | 1 |
| clip mixkit_12933-720 | frame | 24 | 0.0 | 0.0 | 1.0 | - | 0 |
| clip mixkit_12933-720 | frame+motion | 24 | 0.0 | 0.0 | 1.0 | - | 0 |
| clip mixkit_12933-720 | frame@3fps | 24 | 0.0 | 0.0 | 1.0 | - | 0 |
| clip mixkit_12933-720 | track legs | 24 | 0.0 | 0.0 | 1.0 | - | 0 |
| clip mixkit_12933-720 | track | 24 | 0.0 | 1.0 | 0.917 | 1.0 | 0 |
| clip mixkit_4043-1080 | frame | 124 | 0.087 | 0.188 | 0.879 | 0.933 | 1 |
| clip mixkit_4043-1080 | frame+motion | 124 | 0.087 | 0.188 | 0.879 | 0.933 | 1 |
| clip mixkit_4043-1080 | frame@3fps | 124 | 0.087 | 0.188 | 0.879 | 0.933 | 1 |
| clip mixkit_4043-1080 | track legs | 124 | 0.098 | 0.25 | 0.847 | 0.895 | 2 |
| clip mixkit_4043-1080 | track | 124 | 0.098 | 0.25 | 0.847 | 0.895 | 2 |
| legs visible | frame | 60 | 0.953 | 0.824 | 0.067 | 0.982 | 1 |
| legs visible | frame+motion | 60 | 0.953 | 0.824 | 0.067 | 0.982 | 1 |
| legs visible | frame@3fps | 60 | 0.953 | 0.824 | 0.067 | 0.982 | 1 |
| legs visible | track legs | 60 | 0.977 | 0.941 | 0.017 | 0.983 | 1 |
| legs visible | track | 60 | 0.977 | 0.941 | 0.017 | 0.983 | 1 |
| clip mixkit_4385-1080 | frame | 82 | 0.465 | 0.727 | 0.5 | 1.0 | 0 |
| clip mixkit_4385-1080 | frame+motion | 82 | 0.465 | 0.727 | 0.5 | 1.0 | 0 |
| clip mixkit_4385-1080 | frame@3fps | 82 | 0.465 | 0.727 | 0.5 | 1.0 | 0 |
| clip mixkit_4385-1080 | track legs | 82 | 0.634 | 0.909 | 0.329 | 1.0 | 0 |
| clip mixkit_4385-1080 | track | 82 | 0.634 | 0.909 | 0.329 | 1.0 | 0 |

Confusion matrix (all, track): rows = truth, columns = predicted

| truth \ predicted | sitting | standing | unknown |
|---|---|---|---|
| sitting | 54 | 2 | 129 |
| standing | 0 | 20 | 25 |
| unknown | 0 | 0 | 0 |

Why frame+motion said Unknown: legs not visible 170, ambiguous bend 4
