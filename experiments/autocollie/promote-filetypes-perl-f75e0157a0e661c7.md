# Promote REJECTED — `f75e0157a0e661c7` on `filetypes/perl`

Generated 2026-12-02T23:42:39Z

confirm did not hold: confirmation measured L25 recall regressed: 0.83333 -> 0.77778

## Gates

- **Confirm** (different seed, original profile): **FAIL** — confirmation measured L25 recall regressed: 0.83333 -> 0.77778
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `f75e0157a0e661c7` | `89fce905fc345e77` | `—` |
| PR AUC | 0.8929 | 0.9022 | — |
| ROC AUC | 0.9812 | 0.9945 | — |
| F1 | 0.8421 | 0.8952 | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: confirmation measured L25 recall regressed: 0.83333 -> 0.77778
