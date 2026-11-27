# Confirm PASS — e031b99c3e234cf8 on `filetypes/jar`

Cycle `20261126T192251-confirm-e031b99c3e234cf8` — 2026-11-26T19:22:51Z

averaged 3-seed ensemble PR_AUC held: 0.9926 -> 0.9939; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `e031b99c3e234cf8` | `8b2f7b89bd90bfd0` | `8b2f7b89bd90bfd0` | `8b2f7b89bd90bfd0` |
| PR AUC | 0.9926 | 0.9916 | 0.9944 | 0.9945 |
| ROC AUC | 0.9989 | 0.9987 | 0.9991 | 0.9992 |
| Recall@L50 | — | 0.5545 | 0.7046 | 0.7442 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=e031b99c3e234cf8
```
