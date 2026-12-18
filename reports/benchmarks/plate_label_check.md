# Plate labels: check by eye (Module 4.2, Step A)

2026-12-16. 48 random usable plates per dataset and label (`scripts/datasets/plate_samples.py --seed 7`),
from the automatic labels of `plate_census.md`. Each crop was judged by eye (Claude, AI) against the
user's definition: **has food** = a real portion on it; **empty** = nothing, or only scraps, sauce or
crumbs. *Unclear*: the crop alone cannot settle it (too dark or blurred, a drink in a cup on a saucer,
powder or liquid in a bowl).

| Dataset | Label (evidence) | Usable plates | Correct | Wrong | Unclear | Typical errors |
|---|---|---|---|---|---|---|
| Open Images | has food | 3,124 | 44 | 2 | 2 | empty steel bowl; decorative plate |
| Open Images | empty (verified) | 1,363 | 39 | 3 | 6 | vegetable art on a plate (same photo twice); soup cups on a plate; cups of coffee on saucers |
| Open Images | empty (food boxed elsewhere) | 2,064 | 39 | 4 | 5 | soup or vegetables in a bowl |
| Open Images | empty (nothing known) | 5,129 | 40 | 6 | 2 | salad, dip, crisps, garnish not boxed |
| LVIS | has food | 4,984 | 45 | 1 | 2 | (mostly bakery, shop and buffet trays) |
| LVIS | empty (food boxed elsewhere) | 2,150 | 33 | 11 | 4 | food in bowls and trays not boxed |
| LVIS | empty (nothing known) | 2,550 | 33 | 11 | 4 | noodles, fries, meat, salmon, herbs not boxed |

## Findings

1. **Has food is reliable in both datasets** (about 92–94 % correct).
2. **Empty is about 81–83 % correct in Open Images, at every evidence tier.** "Verified no food" is
   not cleaner than the other tiers. Its errors are drinks and decorative food, not missed portions.
3. **Empty is about 69 % correct in LVIS: not usable.** LVIS has no class for rice, noodles, pasta,
   fries or curry, and boxes each image only for some classes, so many plates of food carry no food box.
4. **Cups on saucers and drinks in bowls** produce most of the unclear cases. A drink box over a plate
   should make that plate *ambiguous* (left out), not *empty*.
5. **Domain:** most photos are close-ups, product shots, kitchens, shops and buffets, seldom a
   restaurant table seen from a ceiling camera. Plates are large in these photos; on the stock clips they
   are 30–60 px.

Sample sheets and images are kept outside the repository (third-party photos):
`C:/Pinnacloid/datasets/plates/sample_images`, sheets in the session scratchpad.

## Clean test set (Step B)

500 random crops of the classifier's test split (photos never used for training), judged blind by eye
(the sheets do not show the automatic label; `scripts/datasets/plate_review.py`).

| | Crops |
|---|---|
| Judged | 500 |
| Dropped as unclear (decorations, lamps, cups, blurred or cut-off crops) | 69 |
| **Clean test set** | **431: 321 has food, 110 empty** |

Automatic label against the check by eye (431 kept crops): **97.0 % correct**.

| Automatic \ by eye | empty | has food |
|---|---|---|
| empty | 106 | 9 |
| has food | 4 | 312 |

The automatic labels look better here, on the test split, than the first sample suggested (81–83 %
for empty), mainly because the drink rule now removes cups on saucers and because unclear crops are
dropped here rather than counted as wrong. Empty labels are still the weaker side (92 % vs 99 %).
The clean test set (`C:/Pinnacloid/datasets/plates/clean_test.csv`) is used for the final figures;
the far-camera copy of each crop shares its label.

## Label review after the first classifier (round 1 → round 2)

Classifier round 1 (`classify_r1`, best at epoch 2; stopped at epoch 12) disagreed with the automatic
label on **1,667 of 15,387** train and val crops (1,284 automatic "empty" that it called "has food",
all Open Images; 383 automatic "has food"). The 720 most confident disagreements (15 sheets) were
judged blind by eye:

| Sheets (model confidence) | Model right | Automatic label right | Dropped as unclear |
|---|---|---|---|
| 1–9 (P(label) ≤ 0.09) | 327 | 15 | 90 |
| 10–15 (P(label) 0.10–0.18) | 109 | 27 | 152 |

Where the model is confident it is nearly always right (unboxed food on plates labelled "empty").
As its confidence falls, more crops are unclear (decorative plates, cups, blurred or cut-off crops).
The remaining **947 less confident disagreements were not reviewed and are left out of training**:
neither label is trusted there, and leaving them out costs about 6 % of the training crops.

Cleaned set `yolo_cls_r2` (`scripts/datasets/apply_plate_review.py --extra-far`): 436 crops
relabelled, 242 dropped by the review, 947 unreviewed disagreements left out; train 6,979 has food /
6,339 empty, val 572 / 308; test unchanged. Each train crop has a second far-camera copy (`_lo2`),
because far views were the weak side of round 1 (86.5 % vs 96.5 % sharp on the clean test set,
`plate_classifier_eval_r1.md`).

## Classifier rounds on the clean test set (431 crops)

Full tables: `plate_classifier_eval_r1.md`, `_r2.md`, `_r3.md`.

| Round | Sharp: accuracy / empty precision / empty recall at P(empty) ≥ 0.7 | Sharp at ≥ 0.8 | Far (24-64 px) accuracy at ≥ 0.7 |
|---|---|---|---|
| r1 (automatic labels) | 95.4 % / 95.9 % / 85.5 % | 94.2 % / 95.7 % / 80.9 % | 84.2 % |
| r2 (cleaned labels, 2nd far copy, dropout 0.2) | 97.0 % / 93.7 % / 94.5 % | 96.5 % / 95.2 % / 90.9 % | 89.6 % |
| r3 (as r2, AdamW, lr0 0.0005; best at epoch 16) | 96.3 % / 92.0 % / 93.6 % | 96.5 % / 93.6 % / 92.7 % | 91.4 % (93.0 % at ≥ 0.8) |

Far-view accuracy by plate size (long side of the far copy), threshold 0.7:

| Size | ≤ 32 px | 33–40 | 41–48 | 49–56 | 57–64 |
|---|---|---|---|---|---|
| r1 | 79.8 % | 77.5 % | 82.8 % | 89.3 % | 90.3 % |
| r2 | 85.7 % | 87.3 % | 89.9 % | 91.7 % | 92.5 % |
| r3 | 90.5 % | 87.3 % | 91.9 % | 92.9 % | 93.5 % |

Both rounds reached their best validation accuracy at epoch 1–2 and then stopped improving.
Round 3 (gentler optimiser) kept improving until epoch 16.

**Plates wrongly called empty by r3** (P(empty) ≥ 0.8; 7 sharp, 18 far, 6 of them both): almost all
are food that covers the whole plate evenly, so the plate looks like a plain surface: soups (3),
whole cakes and tarts (5), a plate-wide sashimi fan, a rice cake; plus two bakery display boxes and one
decorative plate with orange slices that appears twice in the test split (the same photo in two
Open Images entries). Soups and plate-filling dishes are the known weak case for the pipeline.
