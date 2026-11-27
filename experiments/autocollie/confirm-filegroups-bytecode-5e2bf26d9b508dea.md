# Confirm PASS — 5e2bf26d9b508dea on `filegroups/bytecode`

Cycle `20261123T093252-confirm-5e2bf26d9b508dea` — 2026-11-23T09:32:52Z

averaged 3-seed ensemble PR_AUC held: 0.9999 -> 1.0000; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `5e2bf26d9b508dea` | `b4dbce587d0b9197` | `b4dbce587d0b9197` | `b4dbce587d0b9197` |
| PR AUC | 0.9999 | 1.0000 | 1.0000 | 1.0000 |
| ROC AUC | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| Recall@L50 | — | 0.9614 | 0.9608 | 0.9793 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=5e2bf26d9b508dea
```
