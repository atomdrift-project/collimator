# Confirm PASS — ffb88e02386b8baf on `filetypes/c`

Cycle `20261203T021936-confirm-ffb88e02386b8baf` — 2026-12-03T02:19:36Z

averaged 3-seed ensemble PR_AUC held: 0.9984 -> 0.9995; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `ffb88e02386b8baf` | `e46e9e3b06e21803` | `e46e9e3b06e21803` | `e46e9e3b06e21803` |
| PR AUC | 0.9984 | 0.9992 | 0.9993 | 0.9990 |
| ROC AUC | 0.9997 | 0.9998 | 0.9998 | 0.9997 |
| Recall@L50 | — | 0.8907 | 0.9080 | 0.9169 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=ffb88e02386b8baf
```
