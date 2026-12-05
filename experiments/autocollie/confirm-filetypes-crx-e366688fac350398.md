# Confirm PASS — e366688fac350398 on `filetypes/crx`

Cycle `20261204T191615-confirm-e366688fac350398` — 2026-12-04T19:16:15Z

averaged 3-seed ensemble PR_AUC held: 0.9438 -> 0.9469; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `e366688fac350398` | `e46c6dcf632380f0` | `e46c6dcf632380f0` | `e46c6dcf632380f0` |
| PR AUC | 0.9438 | 0.9459 | 0.9444 | 0.9473 |
| ROC AUC | 0.9909 | 0.9903 | 0.9908 | 0.9917 |
| Recall@L50 | — | 0.3232 | 0.3422 | 0.3156 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=e366688fac350398
```
