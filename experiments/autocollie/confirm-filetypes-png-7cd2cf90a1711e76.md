# Confirm PASS — 7cd2cf90a1711e76 on `filetypes/png`

Cycle `20261126T140238-confirm-7cd2cf90a1711e76` — 2026-11-26T14:02:38Z

averaged 3-seed ensemble PR_AUC held: 0.9940 -> 0.9978; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `7cd2cf90a1711e76` | `de806b6d888e92d1` | `de806b6d888e92d1` | `de806b6d888e92d1` |
| PR AUC | 0.9940 | 0.9975 | 0.9976 | 0.9974 |
| ROC AUC | 0.9994 | 0.9997 | 0.9997 | 0.9997 |
| Recall@L50 | — | 0.7716 | 0.8135 | 0.7555 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=7cd2cf90a1711e76
```
