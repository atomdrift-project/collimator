# Promote REJECTED — `19c31bfc03c910b0` on `filetypes/csharp`

Generated 2026-11-25T05:34:00Z

confirm did not hold: confirmation measured L25 recall regressed: 0.67341 -> 0.65318

## Gates

- **Confirm** (different seed, original profile): **FAIL** — confirmation measured L25 recall regressed: 0.67341 -> 0.65318
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `19c31bfc03c910b0` | `a149f6521adf5805` | `—` |
| PR AUC | 0.9780 | 0.9794 | — |
| ROC AUC | 0.9992 | 0.9993 | — |
| F1 | 0.9231 | 0.9199 | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: confirmation measured L25 recall regressed: 0.67341 -> 0.65318
