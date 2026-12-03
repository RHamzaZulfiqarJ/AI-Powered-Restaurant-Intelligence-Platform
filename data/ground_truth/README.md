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
