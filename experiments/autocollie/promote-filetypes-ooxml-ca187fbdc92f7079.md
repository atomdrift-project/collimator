# Promote REJECTED — `ca187fbdc92f7079` on `filetypes/ooxml`

Generated 2026-12-02T23:59:18Z

confirm did not hold: confirmation measured L25 recall regressed: 0.97798 -> 0.97739

## Gates

- **Confirm** (different seed, original profile): **FAIL** — confirmation measured L25 recall regressed: 0.97798 -> 0.97739
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `ca187fbdc92f7079` | `bdd675a9c44469ff` | `—` |
| PR AUC | 0.9998 | 0.9999 | — |
| ROC AUC | 0.9983 | 0.9994 | — |
| F1 | 0.9953 | 0.9966 | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: confirmation measured L25 recall regressed: 0.97798 -> 0.97739
