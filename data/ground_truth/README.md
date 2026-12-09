# Ground-truth labels

## `public_mixkit_counts.csv` (provisional, public stand-in footage)

| Column | Meaning |
|---|---|
| `clip` | Video file stem in `data/raw/public_mixkit/` |
| `frame_index` | 0-based frame index (from `evaluate_models.py` / `sample_frames`, evenly spaced) |
| `people_certain` | People clearly visible (any recognisable body part incl. partially visible seated people) |
| `people_uncertain` | Additional ambiguous people: motion-blur "ghosts" (time-lapse), arms/hands only, pedestrians outside windows |
| `seated_certain` | Subset of certain people who are seated |
| `labeler` | Who labelled and when |

**Scoring rule:** a predicted count is correct when `people_certain ≤ predicted ≤ people_certain + people_uncertain`.

**Limitations (important):**
- Count-level labels only (no boxes), labelled by visual inspection of 800×450 previews by Claude (AI assistant), not by a human annotator. Expect ±1 errors on busy frames.
- Clip `mixkit_4043-1080` (crowded bar, 15–25 people, heavy blur) is intentionally **not** labelled: counts could not be determined reliably. It is used for relative model agreement and speed only.
- Public stock footage (Mixkit Free License), not CCTV. Two clips are time-lapses with motion blur. Results must be re-validated on the restaurant's real camera footage (D-03).

Source clips (not committed): Mixkit IDs 4385, 4043, 12933, 4195, 29050 — `https://assets.mixkit.co/videos/<id>/<id>-<720|1080>.mp4`.

---

## Ground-truth formats (Module 1.7)

| File pattern | Content | Scores | Tool |
|---|---|---|---|
| `<name>_counts.csv` | Columns above (+ `notes`), one row per labelled frame | Counting (1.5): within band, MAE | `label_clip.py counts` |
| `<name>_boxes.json` | Per frame: `people` boxes `[x1,y1,x2,y2]` (pixels), `ignore` regions, `labeler`, `prefilled` | Detection (1.4): precision, recall, F1 at IoU 0.5 | `label_clip.py boxes` |
| `<name>_table_states.csv` | `clip,time_s,table_id,state,seated_count,labeler`; state ∈ `empty, occupied, away, needs_cleaning, unknown, needs_verification` | Table occupancy (Phase 2): accuracy, false occupied/empty, seated MAE, transition delay | `label_clip.py tables` |
| `<name>_posture.json` | Per detected person: `clip`, `frame_index`, `box` (as in the detection log), `posture` ∈ `sitting, standing, unknown`, optional `view` (`front, side, back`) and `leaning` | Posture (2.4): sitting/standing accuracy, Unknown rate, decided precision, contradictions | `label_posture.py` |
| `<name>_roles.json` | Per detected person (same keys as posture): `role` ∈ `customer, staff, other, unknown` | Staff filtering (2.5): staff-near-table false-occupied rate, customers excluded | `label_posture.py --task role` |

All files are validated on load (unknown states, negative counts, inverted boxes and duplicate rows are errors) and written atomically. Scoring: `scripts/evaluate/run_evaluation.py` (reports in `reports/benchmarks/evaluation/`, with SHA-256 of every input).

### Labelling guidelines

- **Person box:** the visible extent of one person, including partially visible seated people (from the visible top of the head to the lowest visible body part). One box per person, even if occluded.
- **Ignore region** (Ctrl+drag): areas where individual people cannot be boxed reliably or should not count — people seen through windows/glass, reflections, dense crowds at the far end. Detections there are neither rewarded nor penalised.
- **Prefilled frames** (`--prefill`): start from model detections to save time, but **every box must be checked**: delete false boxes, add missed people (especially occluded and seated ones), fix loose boxes. Prefilling biases labels towards the model; the evaluation report shows how many frames were prefilled.
- **Table states** (every 10 s): `occupied` = guests seated; `away` = session in progress but nobody seated (belongings on table, guests at the counter/restroom); `needs_cleaning` = guests gone, table not cleared; `empty` = clear and free; `unknown` = cannot be judged from the image.
- **Posture** (`label_posture.py`): label what a person *is doing*, judged from everything visible, not only the legs. A guest at a table whose legs are hidden is still `sitting` if that is clear from the scene. `unknown` only when you genuinely cannot tell (e.g. head and shoulders only, at the frame edge). Do not look at the model's output first; the tool does not show it.
- **Roles** (`label_posture.py --task role`): `customer` = a guest, also while walking to or from their table or standing at the bar to order; `staff` = anyone working (waiters, bartenders, cleaners), wherever they are; `other` = neither (passers-by outside, delivery, someone only at the door); `unknown` = cannot tell. Judge from the whole scene and the clip, not only the crop.
- Record your name in `--labeler`. Do not label footage you are not allowed to process; labels contain no images.
