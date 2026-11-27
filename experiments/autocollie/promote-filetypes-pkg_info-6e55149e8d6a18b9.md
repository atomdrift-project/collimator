# Promote REJECTED — `6e55149e8d6a18b9` on `filetypes/pkg_info`

Generated 2026-11-26T19:22:50Z

confirm did not hold: confirmation measured L25 recall regressed: 0.92021 -> 0.88298

## Gates

- **Confirm** (different seed, original profile): **FAIL** — confirmation measured L25 recall regressed: 0.92021 -> 0.88298
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `6e55149e8d6a18b9` | `e5c6b09ea9c5c9fd` | `—` |
| PR AUC | 0.9903 | 0.9909 | — |
| ROC AUC | 0.9993 | 0.9994 | — |
| F1 | 0.9840 | 0.9764 | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: confirmation measured L25 recall regressed: 0.92021 -> 0.88298
