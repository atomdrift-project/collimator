# Promote REJECTED — `de152810753a553a` on `filetypes/python_bytecode`

Generated 2026-11-30T02:45:23Z

PR_AUC regressed at full-train: 0.8494 -> 0.5382

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.8494 -> 0.8605; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `de152810753a553a` | `f1840d715db6e2fc` | `542aa0528b75c338` |
| PR AUC | 0.8494 | 0.8605 | 0.5382 |
| ROC AUC | 0.9969 | 0.9973 | 0.5835 |
| F1 | 0.6633 | 0.7214 | 0.6327 |

## Disposition

This spec did not survive the promotion ladder.

PR_AUC regressed at full-train: 0.8494 -> 0.5382
