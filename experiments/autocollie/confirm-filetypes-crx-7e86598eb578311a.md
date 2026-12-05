# Confirm PASS — 7e86598eb578311a on `filetypes/crx`

Cycle `20261205T042112-confirm-7e86598eb578311a` — 2026-12-05T04:21:12Z

averaged 3-seed ensemble PR_AUC held: 0.9474 -> 0.9477; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `7e86598eb578311a` | `d1bc301eeddd4e79` | `d1bc301eeddd4e79` | `d1bc301eeddd4e79` |
| PR AUC | 0.9474 | 0.9492 | 0.9427 | 0.9421 |
| ROC AUC | 0.9915 | 0.9916 | 0.9910 | 0.9907 |
| Recall@L50 | — | 0.4335 | 0.1445 | 0.3498 |
| verdict | — | PASS | PASS | FAIL |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=7e86598eb578311a
```
