# Confirm PASS — a0423b3223ccfcbf on `filegroups/images`

Cycle `20261204T191335-confirm-a0423b3223ccfcbf` — 2026-12-04T19:13:35Z

averaged 3-seed ensemble PR_AUC held: 0.9925 -> 0.9969; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `a0423b3223ccfcbf` | `85140b23e0e41871` | `85140b23e0e41871` | `85140b23e0e41871` |
| PR AUC | 0.9925 | 0.9963 | 0.9966 | 0.9965 |
| ROC AUC | 0.9991 | 0.9995 | 0.9995 | 0.9995 |
| Recall@L50 | — | 0.8839 | 0.8703 | 0.8195 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=a0423b3223ccfcbf
```
