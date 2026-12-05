# Confirm PASS — b94b7e3c16d684c0 on `filetypes/python_sdist`

Cycle `20261205T043822-confirm-b94b7e3c16d684c0` — 2026-12-05T04:38:22Z

averaged 3-seed ensemble PR_AUC held: 0.9918 -> 0.9943; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `b94b7e3c16d684c0` | `20560642165bc081` | `20560642165bc081` | `20560642165bc081` |
| PR AUC | 0.9918 | 0.9939 | 0.9939 | 0.9935 |
| ROC AUC | 0.9969 | 0.9977 | 0.9970 | 0.9973 |
| Recall@L50 | — | 0.7485 | 0.8625 | 0.8566 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=b94b7e3c16d684c0
```
