# Confirm FAIL — 19c31bfc03c910b0 on `filetypes/csharp`

Cycle `20261125T052548-confirm-19c31bfc03c910b0` — 2026-11-25T05:25:48Z

confirmation measured L25 recall regressed: 0.67341 -> 0.65318

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `19c31bfc03c910b0` | `a149f6521adf5805` | `a149f6521adf5805` | `a149f6521adf5805` |
| PR AUC | 0.9780 | 0.9778 | 0.9673 | 0.9809 |
| ROC AUC | 0.9992 | 0.9992 | 0.9989 | 0.9993 |
| Recall@L50 | — | 0.4942 | 0.3208 | 0.6965 |
| verdict | — | PASS | FAIL | PASS |

## Disposition

This spec did not survive multi-seed reseeding (2/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
