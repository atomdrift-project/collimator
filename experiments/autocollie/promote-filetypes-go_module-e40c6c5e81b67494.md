# Promote REJECTED — `e40c6c5e81b67494` on `filetypes/go_module`

Generated 2026-12-05T09:18:23Z

confirm did not hold: confirmation measured L25 recall regressed: 0.62230 -> 0.57554

## Gates

- **Confirm** (different seed, original profile): **FAIL** — confirmation measured L25 recall regressed: 0.62230 -> 0.57554
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `e40c6c5e81b67494` | `4f5732f895156104` | `—` |
| PR AUC | 0.9711 | 0.9716 | — |
| ROC AUC | 0.9965 | 0.9975 | — |
| F1 | 0.8818 | 0.9241 | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: confirmation measured L25 recall regressed: 0.62230 -> 0.57554
