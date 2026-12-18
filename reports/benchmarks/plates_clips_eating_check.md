# Plate check on clips of people eating: check by eye (Module 4.2, Step E)

2026-12-17. Detector r1 + classifier r3, `config/plates.json`, one check every 0.5 s of clip
(CPU run: `plates_clips_eating.md`). New public test clips, all under the **Mixkit Stock
Video Free License** (each clip page checked; four candidates marked "personal use only"
were deleted unused). Layouts drawn for them: `config/layouts/stock_<id>.json`.

| Clip | View | Length |
|---|---|---|
| 51239 | high angle over a booth table, two guests, ramen bowls, side dishes | 20 s |
| 44007 | top-down, fixed: pizza shared, two plates | 6 s |
| 43998 | eye level, outdoor restaurant, two guests, plates and bowls | 12 s |
| 42144 | eye level, festive dinner table, many plates | 15 s |
| 26084 | top-down, handheld and moving: sandwich, salad served onto an empty plate | 10 s |

## What the pictures show

- **51239**: both ramen bowls "has food" from the third check to the end, through arms and
  chopsticks passing over them; an empty side dish becomes "empty"; the soy dish "has food".
  The dark serving board with sushi is not taken for a plate (only the dish on it).
- **44007**: the plates are found throughout. The right plate is read "has food" while empty
  (2.5-3 s): its P(empty) was 0.60-0.68, below the 0.8 threshold (a dark plate with two dark
  marks); earlier, a hand over it read as food. Once a slice is put on it, "has food" is right.
- **43998**: the guest's plate with food "has food"; the near plate, empty, "empty"; a small
  bowl "has food". Plates seen from the side at eye level are found less often.
- **42144**: the bread bowl and the serving dish "has food"; plates at the frame edge and
  partly covered come and go.
- **26084**: the empty plate reads "empty", then **"has food" once salad is served onto it**
  (the first state change seen on footage, here empty to food); the sandwich plate "has
  food". A bunch of bananas at the edge is taken for an "empty" plate (false plate).

## Weak points found

1. **Hands over a plate read as food** (44007): a reading taken while a hand is over the
   plate should not count.
2. **Dark, decorated plates** can read "has food" when empty (44007, P(empty) 0.6-0.7).
3. **False plates**: bananas (26084), earlier paper placemats and menus (4385).
4. **Plates seen from the side** (eye-level cameras: 42144, 43998, 12933) are found less
   often than from above.

## Still not measurable

Free stock clips last 6-26 s: none shows a meal eaten to the end, so the change from "has
food" to "empty" at the end of a meal is still not seen on footage (the reverse, a plate
being served, is: 26084, 44007).

## After the hand rule (2026-12-18, all 7 clips, `plates_clips.md`)

While a wrist (pose keypoint) is over a plate, the plate keeps its state; a plate only ever
seen with a hand over it gets a state after 6 agreeing readings (`hand_confirm_checks`).
State per check from the plate's first sighting (u undecided, h has food, e empty); before =
`plates_clips_eating.json` (44007, 26084) and `plates_clips_run1.json` (12933):

| Clip, plate | Before | After |
|---|---|---|
| 44007, right plate (empty until a slice is put on it at check 7) | `uuhhhhhhhhhh` (wrong while empty) | `uuuuuuuhhhhh` (undecided while empty, then right) |
| 12933, mussels plate, first seen at check 9 (hands over it in every check) | `uuhhhhhhhhhhh` | `uuuuuuuuuhhhh` (right 3.5 s later) |
| 26084, empty plate, salad served onto it | `uueeeeeehhhhhhhhhhhhh` | `uuuueeeeeeeeeeehhhhhh` (right, 3.5 s later: hands over it while serving and eating) |

The cost: a change is seen later while hands are over the plate (in the service, at one
check every 2 s, up to about 15 s), which is short next to a meal. Not fixed: the bananas
in 26084 (detected as a plate with confidence 0.82-0.83, above several real plates, so no
rule removes them without losing real plates); the dark plate in 44007 reading 0.60-0.68
when empty (lowering the 0.8 threshold to catch it brings back false "empty" readings on
the clean test set).
