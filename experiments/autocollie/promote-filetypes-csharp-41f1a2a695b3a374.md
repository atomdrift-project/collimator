# Promote REJECTED — `41f1a2a695b3a374` on `filetypes/csharp`

Generated 2026-12-13T20:21:51Z

confirm did not hold: confirmation recall at FPR 750 regressed: 0.71470 -> 0.66859

## Gates

- **Confirm** (different seed, original profile): **FAIL** — confirmation recall at FPR 750 regressed: 0.71470 -> 0.66859
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `41f1a2a695b3a374` | `e81f56f8565bf2bc` | `—` |
| PR AUC | 0.9831 | 0.9806 | — |
| ROC AUC | 0.9997 | 0.9996 | — |
| F1 | 0.9254 | 0.9218 | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: confirmation recall at FPR 750 regressed: 0.71470 -> 0.66859
