# Confirm PASS — e6cb64d1e4d853e4 on `filegroups/bytecode`

Cycle `20261126T092008-confirm-e6cb64d1e4d853e4` — 2026-11-26T09:20:08Z

averaged 3-seed ensemble PR_AUC held: 0.9996 -> 1.0000; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `e6cb64d1e4d853e4` | `ffd13a08943daede` | `ffd13a08943daede` | `ffd13a08943daede` |
| PR AUC | 0.9996 | 1.0000 | 1.0000 | 1.0000 |
| ROC AUC | 0.9999 | 1.0000 | 1.0000 | 1.0000 |
| Recall@L50 | — | 0.9553 | 0.9575 | 0.9603 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=e6cb64d1e4d853e4
```
