# Confirm PASS — 415d7870355f5783 on `filetypes/apk_android`

Cycle `20261125T114041-confirm-415d7870355f5783` — 2026-11-25T11:40:41Z

averaged 3-seed ensemble PR_AUC held: 0.9977 -> 0.9982; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `415d7870355f5783` | `792c837f4506d3f0` | `792c837f4506d3f0` | `792c837f4506d3f0` |
| PR AUC | 0.9977 | 0.9982 | 0.9980 | 0.9981 |
| ROC AUC | 0.9758 | 0.9809 | 0.9790 | 0.9800 |
| Recall@L50 | — | 0.7869 | 0.8008 | 0.7549 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=415d7870355f5783
```
