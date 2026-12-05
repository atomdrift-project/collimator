# Confirm PASS — c8f2e893f1a9f6a3 on `filetypes/python_sdist`

Cycle `20261205T061324-confirm-c8f2e893f1a9f6a3` — 2026-12-05T06:13:24Z

averaged 3-seed ensemble PR_AUC held: 0.9938 -> 0.9940; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `c8f2e893f1a9f6a3` | `439742c09c842453` | `439742c09c842453` | `439742c09c842453` |
| PR AUC | 0.9938 | 0.9933 | 0.9941 | 0.9941 |
| ROC AUC | 0.9975 | 0.9974 | 0.9973 | 0.9975 |
| Recall@L50 | — | 0.7426 | 0.8232 | 0.8546 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=c8f2e893f1a9f6a3
```
