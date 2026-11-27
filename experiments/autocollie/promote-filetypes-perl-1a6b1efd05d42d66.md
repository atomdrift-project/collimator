# Promote REJECTED — `1a6b1efd05d42d66` on `filetypes/perl`

Generated 2026-11-25T04:22:23Z

confirm did not hold: confirmation measured L25 recall regressed: 0.81481 -> 0.79630

## Gates

- **Confirm** (different seed, original profile): **FAIL** — confirmation measured L25 recall regressed: 0.81481 -> 0.79630
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `1a6b1efd05d42d66` | `f6a0ba8c5924f840` | `—` |
| PR AUC | 0.8864 | 0.9005 | — |
| ROC AUC | 0.9882 | 0.9952 | — |
| F1 | 0.8738 | 0.8571 | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: confirmation measured L25 recall regressed: 0.81481 -> 0.79630
