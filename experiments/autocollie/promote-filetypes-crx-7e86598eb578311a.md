# Promote REJECTED — `7e86598eb578311a` on `filetypes/crx`

Generated 2026-12-05T04:38:58Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-38-23_20261205T042833-promote-7e86598eb578311a_azoth-validate.log; tail: .venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a --summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/general/threshold_scores.npz --partition dev \
	 --check-inputs-only
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper \
	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/score_table.npz \
	--partition dev \
	--rescore-route "filetypes/crx" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-12-04 23:38:38,198 WARNING azoth_calibrate_ensemble: filetypes/crx: excluding 5 captured rows whose labels, types, or split changed
2026-12-04 23:38:38,418 INFO collimator.model: ONNX input projection: 20229 -> 2592 columns across 2 members
2026-12-04 23:38:38,432 INFO azoth_calibrate_ensemble: rescoring filetypes/crx on 5271 captured rows; reusing predictions for 124 companion models
2026-12-04 23:38:38,432 INFO collimator.features: DB-backed feature extraction: 5271 rows, 2 workers, batch_size=1024
2026-12-04 23:38:38,434 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=55 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-04 23:38:38,434 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 2020, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1894, in main
    _rescore_captured_route(args, routes, workers)
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1615, in _rescore_captured_route
    raise ValueError(f"{target}: scoring rows changed during extraction; retry validation")
ValueError: filetypes/crx: scoring rows changed during extraction; retry validation
make[2]: *** [Makefile:1268: azoth-calibrate] Error 1)

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9474 -> 0.9477; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `7e86598eb578311a` | `d1bc301eeddd4e79` | `9a6d983a29bd5be3` |
| PR AUC | 0.9474 | 0.9477 | 0.9474 |
| ROC AUC | 0.9915 | 0.9917 | 0.9915 |
| F1 | 0.8699 | 0.8497 | 0.8699 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-38-23_20261205T042833-promote-7e86598eb578311a_azoth-validate.log; tail: .venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a --summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/general/threshold_scores.npz --partition dev \
	 --check-inputs-only
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper \
	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-7e86598eb578311a/score_table.npz \
	--partition dev \
	--rescore-route "filetypes/crx" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-12-04 23:38:38,198 WARNING azoth_calibrate_ensemble: filetypes/crx: excluding 5 captured rows whose labels, types, or split changed
2026-12-04 23:38:38,418 INFO collimator.model: ONNX input projection: 20229 -> 2592 columns across 2 members
2026-12-04 23:38:38,432 INFO azoth_calibrate_ensemble: rescoring filetypes/crx on 5271 captured rows; reusing predictions for 124 companion models
2026-12-04 23:38:38,432 INFO collimator.features: DB-backed feature extraction: 5271 rows, 2 workers, batch_size=1024
2026-12-04 23:38:38,434 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=55 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-04 23:38:38,434 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 2020, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1894, in main
    _rescore_captured_route(args, routes, workers)
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1615, in _rescore_captured_route
    raise ValueError(f"{target}: scoring rows changed during extraction; retry validation")
ValueError: filetypes/crx: scoring rows changed during extraction; retry validation
make[2]: *** [Makefile:1268: azoth-calibrate] Error 1)
