# Confirm PASS — 4d6fa6c85b62fd9f on `filetypes/batch`

Cycle `20261126T233210-confirm-4d6fa6c85b62fd9f` — 2026-11-26T23:32:10Z

averaged 3-seed ensemble PR_AUC held: 1.0000 -> 1.0000; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `4d6fa6c85b62fd9f` | `3a9cabbaa5b9eaf2` | `3a9cabbaa5b9eaf2` | `3a9cabbaa5b9eaf2` |
| PR AUC | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| ROC AUC | 0.9999 | 0.9998 | 0.9998 | 0.9998 |
| Recall@L50 | — | 0.9801 | 0.9780 | 0.9785 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=4d6fa6c85b62fd9f
```
