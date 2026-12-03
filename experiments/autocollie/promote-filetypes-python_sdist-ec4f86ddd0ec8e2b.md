# Promote REJECTED — `ec4f86ddd0ec8e2b` on `filetypes/python_sdist`

Generated 2026-11-30T02:01:42Z

confirm did not hold: experiment failed: interrupted: context canceled
--- experiment log tail ---
20:49:46 INFO  collimator.features: extraction worker budget: initial -> 45/45; preserving row order (0 running, 2.00 GiB per worker)
20:50:16 INFO  collimator.features: extraction worker budget: 45 -> 36/45; preserving row order (5 running, 1.81 GiB per worker)
20:50:46 INFO  collimator.features: extraction worker budget: 36 -> 37/45; preserving row order (13 running, 1.80 GiB per worker)
20:51:04 INFO  collimator.features: saved feature spec: 183033 features to out/cache/experiment/azoth/matrix_437d77112b533a05_spec.json
20:51:04 INFO  collimator.experiment: cached matrices: out/cache/experiment/azoth/matrix_437d77112b533a05.npz (15385 train, 2631 test, 183033 features)
20:51:04 INFO  collimator.experiment: seed-search attempt 1/3 (seed=43)
20:51:04 INFO  collimator.train: training: 15385 samples (2677 malware, 12708 benign), 183033 features, sparse nnz=38070155 density=1.4% mem=291MB
20:51:04 INFO  collimator.train: holdout: 1847 samples (321 malware, 1526 benign)
20:51:04 INFO  collimator.train: feature statistics: 13538 rows, bounded blocks of 50000 rows
20:51:04 INFO  collimator.train: feature statistics complete: 0.1s elapsed
20:51:04 INFO  collimator.train: cross-validation disabled
20:51:04 INFO  collimator.train: training final model on 13538 samples
20:51:04 INFO  collimator.model: device=cpu (sparse: 1.355% density)
21:01:24 INFO  collimator.train: final model: 170 retained trees (budget 250) on cpu
21:01:25 INFO  collimator.train: evaluation: AUC=0.9961 F1=0.9723 threshold=0.344 (raw model scores)

======================================================
TRAINING RESULTS
======================================================
Dataset:  15385 (2677 malware, 12708 benign, 4.7:1)
Features: 183033
Model:    azoth  170/250 trees  depth=12  lr=0.05  leaves=96  min_child_samples=100  β=2.0  seed=43
──────────────────── Holdout ─────────────────────────
  n=924 (161 malware, 763 benign)  threshold=0.344
  ROC AUC  0.9961   Avg Prec  0.9947   Brier  0.0050   ECE  0.0070
  F1  0.9723   Precision  0.9634   Recall  0.9814
  TP   158 / 161  (98.14%)    FN     3 / 161  (1.86%)
  TN   757 / 763  (99.21%)    FP     6 / 763  (0.79%)
======================================================

=======================EXTERNAL TEST========================
  Threshold: 0.344
  Precision: 0.9726
  Recall:    0.8951
  F1:        0.9323
  ROC AUC:   0.9917
  Avg Prec:  0.9775
  Brier:     0.0222
  Measured L25: recall=0.8369, FP=1/1 allowed among 2116 benigns
  Recall@FP/100M: L25(deploy)=0.7709 50=0.7709 100=0.7709 300=0.7728 500=0.7728 (n_benign=2116, min_resolvable=47259.0/100M)
21:01:25 INFO  collimator.experiment: seed-search attempt 1/3 done: F1=0.9323 AUC=0.9917 recall@L50/100M=0.7709 (621.1s)
21:01:25 INFO  collimator.experiment: seed-search attempt 2/3 (seed=44)
21:01:25 INFO  collimator.train: training: 15385 samples (2677 malware, 12708 benign), 183033 features, sparse nnz=38070155 density=1.4% mem=291MB
21:01:25 INFO  collimator.train: holdout: 1847 samples (321 malware, 1526 benign)
21:01:25 INFO  collimator.train: feature statistics: 13538 rows, bounded blocks of 50000 rows
21:01:25 INFO  collimator.train: feature statistics complete: 0.1s elapsed
21:01:25 INFO  collimator.train: cross-validation disabled
21:01:25 INFO  collimator.train: training final model on 13538 samples
21:01:25 INFO  collimator.model: device=cpu (sparse: 1.352% density)
make[1]: *** [Makefile:2203: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-11-30T01-29-39_20261130T012939-confirm-ec4f86ddd0ec8e2b_try_trait_path_depth_confirm_seedsearch_3.log

## Gates

- **Confirm** (different seed, original profile): **FAIL** — experiment failed: interrupted: context canceled
--- experiment log tail ---
20:49:46 INFO  collimator.features: extraction worker budget: initial -> 45/45; preserving row order (0 running, 2.00 GiB per worker)
20:50:16 INFO  collimator.features: extraction worker budget: 45 -> 36/45; preserving row order (5 running, 1.81 GiB per worker)
20:50:46 INFO  collimator.features: extraction worker budget: 36 -> 37/45; preserving row order (13 running, 1.80 GiB per worker)
20:51:04 INFO  collimator.features: saved feature spec: 183033 features to out/cache/experiment/azoth/matrix_437d77112b533a05_spec.json
20:51:04 INFO  collimator.experiment: cached matrices: out/cache/experiment/azoth/matrix_437d77112b533a05.npz (15385 train, 2631 test, 183033 features)
20:51:04 INFO  collimator.experiment: seed-search attempt 1/3 (seed=43)
20:51:04 INFO  collimator.train: training: 15385 samples (2677 malware, 12708 benign), 183033 features, sparse nnz=38070155 density=1.4% mem=291MB
20:51:04 INFO  collimator.train: holdout: 1847 samples (321 malware, 1526 benign)
20:51:04 INFO  collimator.train: feature statistics: 13538 rows, bounded blocks of 50000 rows
20:51:04 INFO  collimator.train: feature statistics complete: 0.1s elapsed
20:51:04 INFO  collimator.train: cross-validation disabled
20:51:04 INFO  collimator.train: training final model on 13538 samples
20:51:04 INFO  collimator.model: device=cpu (sparse: 1.355% density)
21:01:24 INFO  collimator.train: final model: 170 retained trees (budget 250) on cpu
21:01:25 INFO  collimator.train: evaluation: AUC=0.9961 F1=0.9723 threshold=0.344 (raw model scores)

======================================================
TRAINING RESULTS
======================================================
Dataset:  15385 (2677 malware, 12708 benign, 4.7:1)
Features: 183033
Model:    azoth  170/250 trees  depth=12  lr=0.05  leaves=96  min_child_samples=100  β=2.0  seed=43
──────────────────── Holdout ─────────────────────────
  n=924 (161 malware, 763 benign)  threshold=0.344
  ROC AUC  0.9961   Avg Prec  0.9947   Brier  0.0050   ECE  0.0070
  F1  0.9723   Precision  0.9634   Recall  0.9814
  TP   158 / 161  (98.14%)    FN     3 / 161  (1.86%)
  TN   757 / 763  (99.21%)    FP     6 / 763  (0.79%)
======================================================

=======================EXTERNAL TEST========================
  Threshold: 0.344
  Precision: 0.9726
  Recall:    0.8951
  F1:        0.9323
  ROC AUC:   0.9917
  Avg Prec:  0.9775
  Brier:     0.0222
  Measured L25: recall=0.8369, FP=1/1 allowed among 2116 benigns
  Recall@FP/100M: L25(deploy)=0.7709 50=0.7709 100=0.7709 300=0.7728 500=0.7728 (n_benign=2116, min_resolvable=47259.0/100M)
21:01:25 INFO  collimator.experiment: seed-search attempt 1/3 done: F1=0.9323 AUC=0.9917 recall@L50/100M=0.7709 (621.1s)
21:01:25 INFO  collimator.experiment: seed-search attempt 2/3 (seed=44)
21:01:25 INFO  collimator.train: training: 15385 samples (2677 malware, 12708 benign), 183033 features, sparse nnz=38070155 density=1.4% mem=291MB
21:01:25 INFO  collimator.train: holdout: 1847 samples (321 malware, 1526 benign)
21:01:25 INFO  collimator.train: feature statistics: 13538 rows, bounded blocks of 50000 rows
21:01:25 INFO  collimator.train: feature statistics complete: 0.1s elapsed
21:01:25 INFO  collimator.train: cross-validation disabled
21:01:25 INFO  collimator.train: training final model on 13538 samples
21:01:25 INFO  collimator.model: device=cpu (sparse: 1.352% density)
make[1]: *** [Makefile:2203: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-11-30T01-29-39_20261130T012939-confirm-ec4f86ddd0ec8e2b_try_trait_path_depth_confirm_seedsearch_3.log
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `ec4f86ddd0ec8e2b` | `` | `—` |
| PR AUC | 0.9831 | — | — |
| ROC AUC | 0.9942 | — | — |
| F1 | 0.9257 | — | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: experiment failed: interrupted: context canceled
--- experiment log tail ---
20:49:46 INFO  collimator.features: extraction worker budget: initial -> 45/45; preserving row order (0 running, 2.00 GiB per worker)
20:50:16 INFO  collimator.features: extraction worker budget: 45 -> 36/45; preserving row order (5 running, 1.81 GiB per worker)
20:50:46 INFO  collimator.features: extraction worker budget: 36 -> 37/45; preserving row order (13 running, 1.80 GiB per worker)
20:51:04 INFO  collimator.features: saved feature spec: 183033 features to out/cache/experiment/azoth/matrix_437d77112b533a05_spec.json
20:51:04 INFO  collimator.experiment: cached matrices: out/cache/experiment/azoth/matrix_437d77112b533a05.npz (15385 train, 2631 test, 183033 features)
20:51:04 INFO  collimator.experiment: seed-search attempt 1/3 (seed=43)
20:51:04 INFO  collimator.train: training: 15385 samples (2677 malware, 12708 benign), 183033 features, sparse nnz=38070155 density=1.4% mem=291MB
20:51:04 INFO  collimator.train: holdout: 1847 samples (321 malware, 1526 benign)
20:51:04 INFO  collimator.train: feature statistics: 13538 rows, bounded blocks of 50000 rows
20:51:04 INFO  collimator.train: feature statistics complete: 0.1s elapsed
20:51:04 INFO  collimator.train: cross-validation disabled
20:51:04 INFO  collimator.train: training final model on 13538 samples
20:51:04 INFO  collimator.model: device=cpu (sparse: 1.355% density)
21:01:24 INFO  collimator.train: final model: 170 retained trees (budget 250) on cpu
21:01:25 INFO  collimator.train: evaluation: AUC=0.9961 F1=0.9723 threshold=0.344 (raw model scores)

======================================================
TRAINING RESULTS
======================================================
Dataset:  15385 (2677 malware, 12708 benign, 4.7:1)
Features: 183033
Model:    azoth  170/250 trees  depth=12  lr=0.05  leaves=96  min_child_samples=100  β=2.0  seed=43
──────────────────── Holdout ─────────────────────────
  n=924 (161 malware, 763 benign)  threshold=0.344
  ROC AUC  0.9961   Avg Prec  0.9947   Brier  0.0050   ECE  0.0070
  F1  0.9723   Precision  0.9634   Recall  0.9814
  TP   158 / 161  (98.14%)    FN     3 / 161  (1.86%)
  TN   757 / 763  (99.21%)    FP     6 / 763  (0.79%)
======================================================

=======================EXTERNAL TEST========================
  Threshold: 0.344
  Precision: 0.9726
  Recall:    0.8951
  F1:        0.9323
  ROC AUC:   0.9917
  Avg Prec:  0.9775
  Brier:     0.0222
  Measured L25: recall=0.8369, FP=1/1 allowed among 2116 benigns
  Recall@FP/100M: L25(deploy)=0.7709 50=0.7709 100=0.7709 300=0.7728 500=0.7728 (n_benign=2116, min_resolvable=47259.0/100M)
21:01:25 INFO  collimator.experiment: seed-search attempt 1/3 done: F1=0.9323 AUC=0.9917 recall@L50/100M=0.7709 (621.1s)
21:01:25 INFO  collimator.experiment: seed-search attempt 2/3 (seed=44)
21:01:25 INFO  collimator.train: training: 15385 samples (2677 malware, 12708 benign), 183033 features, sparse nnz=38070155 density=1.4% mem=291MB
21:01:25 INFO  collimator.train: holdout: 1847 samples (321 malware, 1526 benign)
21:01:25 INFO  collimator.train: feature statistics: 13538 rows, bounded blocks of 50000 rows
21:01:25 INFO  collimator.train: feature statistics complete: 0.1s elapsed
21:01:25 INFO  collimator.train: cross-validation disabled
21:01:25 INFO  collimator.train: training final model on 13538 samples
21:01:25 INFO  collimator.model: device=cpu (sparse: 1.352% density)
make[1]: *** [Makefile:2203: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-11-30T01-29-39_20261130T012939-confirm-ec4f86ddd0ec8e2b_try_trait_path_depth_confirm_seedsearch_3.log
