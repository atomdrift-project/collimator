# Confirm PASS — d6c66aab785f297d on `filetypes/pe`

Cycle `20261214T015747-confirm-d6c66aab785f297d` — 2026-12-14T01:57:47Z

averaged 3-seed ensemble PR_AUC held: 0.9993 -> 0.9993; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `d6c66aab785f297d` | `40221f3022cf7bdb` | `40221f3022cf7bdb` | `40221f3022cf7bdb` |
| PR AUC | 0.9993 | 0.9993 | 0.9993 | 0.9993 |
| ROC AUC | 0.9993 | 0.9993 | 0.9993 | 0.9993 |
| Recall@L50 | — | 0.7096 | 0.7486 | 0.7045 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=d6c66aab785f297d
```
