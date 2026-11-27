# Confirm PASS — f9d868563eb3d963 on `filetypes/jar`

Cycle `20261125T181414-confirm-f9d868563eb3d963` — 2026-11-25T18:14:14Z

averaged 3-seed ensemble PR_AUC held: 0.9784 -> 0.9839; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `f9d868563eb3d963` | `7a6bc2088e678e00` | `7a6bc2088e678e00` | `7a6bc2088e678e00` |
| PR AUC | 0.9784 | 0.9862 | 0.9847 | 0.9800 |
| ROC AUC | 0.9959 | 0.9975 | 0.9972 | 0.9961 |
| Recall@L50 | — | 0.6799 | 0.7195 | 0.7459 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=f9d868563eb3d963
```
