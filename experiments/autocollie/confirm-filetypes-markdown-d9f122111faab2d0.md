# Confirm PASS — d9f122111faab2d0 on `filetypes/markdown`

Cycle `20261213T214610-confirm-d9f122111faab2d0` — 2026-12-13T21:46:10Z

averaged 3-seed ensemble PR_AUC held: 0.5712 -> 0.6070; individual seeds may be noisy

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `d9f122111faab2d0` | `a88d35e6172a851a` | `a88d35e6172a851a` | `a88d35e6172a851a` |
| PR AUC | 0.5712 | 0.5828 | 0.5941 | 0.6123 |
| ROC AUC | 0.9922 | 0.9936 | 0.9939 | 0.9945 |
| Recall@L50 | — | 0.2273 | 0.3864 | 0.3636 |
| verdict | — | PASS | PASS | PASS |

## Next step

The held-out signal reproduced under all 3 confirm seeds. To proceed to full-corpus training and policy comparison:

```
make autocollie-promote KEY=d9f122111faab2d0
```
