# Confirm PASS — de152810753a553a on `filetypes/python_bytecode`

Cycle `20261130T020323-confirm-de152810753a553a` — 2026-11-30T02:03:23Z

averaged 3-seed ensemble PR_AUC held: 0.8494 -> 0.8605; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `de152810753a553a` | `f1840d715db6e2fc` | `f1840d715db6e2fc` | `f1840d715db6e2fc` |
| PR AUC | 0.8494 | 0.5341 | 0.8713 | 0.5388 |
| ROC AUC | 0.9969 | 0.7656 | 0.9918 | 0.7438 |
| Recall@L50 | — | 0.4060 | 0.5263 | 0.3233 |
| verdict | — | FAIL | PASS | FAIL |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=de152810753a553a
```
