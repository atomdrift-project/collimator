# Confirm PASS — 52119ae607923e13 on `filetypes/crx`

Cycle `20261205T040813-confirm-52119ae607923e13` — 2026-12-05T04:08:13Z

averaged 3-seed ensemble PR_AUC held: 0.9464 -> 0.9475; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `52119ae607923e13` | `0b7c3c1391435997` | `0b7c3c1391435997` | `0b7c3c1391435997` |
| PR AUC | 0.9464 | 0.9468 | 0.9437 | 0.9484 |
| ROC AUC | 0.9913 | 0.9901 | 0.9912 | 0.9916 |
| Recall@L50 | — | 0.3878 | 0.3080 | 0.3422 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=52119ae607923e13
```
