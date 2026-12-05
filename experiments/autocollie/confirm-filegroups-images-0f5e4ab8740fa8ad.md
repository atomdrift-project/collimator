# Confirm PASS — 0f5e4ab8740fa8ad on `filegroups/images`

Cycle `20261205T040619-confirm-0f5e4ab8740fa8ad` — 2026-12-05T04:06:19Z

averaged 3-seed ensemble PR_AUC held: 0.9922 -> 0.9967; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `0f5e4ab8740fa8ad` | `1ae23c0f95711bcd` | `1ae23c0f95711bcd` | `1ae23c0f95711bcd` |
| PR AUC | 0.9922 | 0.9961 | 0.9962 | 0.9958 |
| ROC AUC | 0.9991 | 0.9995 | 0.9995 | 0.9994 |
| Recall@L50 | — | 0.8085 | 0.7958 | 0.7737 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=0f5e4ab8740fa8ad
```
