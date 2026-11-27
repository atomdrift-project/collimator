# Confirm PASS — c3051e0ee42f1b51 on `filetypes/pyproject.toml`

Cycle `20261126T050126-confirm-c3051e0ee42f1b51` — 2026-11-26T05:01:26Z

averaged 3-seed ensemble PR_AUC held: 0.9659 -> 0.9646; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `c3051e0ee42f1b51` | `973a229e280a3f0a` | `973a229e280a3f0a` | `973a229e280a3f0a` |
| PR AUC | 0.9659 | 0.9646 | 0.9632 | 0.9635 |
| ROC AUC | 0.9928 | 0.9913 | 0.9892 | 0.9895 |
| Recall@L50 | — | 0.9474 | 0.9474 | 0.9474 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=c3051e0ee42f1b51
```
