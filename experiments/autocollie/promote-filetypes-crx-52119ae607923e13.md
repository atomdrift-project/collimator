# Promote REJECTED — `52119ae607923e13` on `filetypes/crx`

Generated 2026-12-05T04:13:12Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-13-00_20261205T041034-promote-52119ae607923e13_azoth-validate.log; tail: .venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13 --summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/general/threshold_scores.npz --partition dev \
	 --check-inputs-only
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper \
	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13 \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/score_table.npz \
	--partition dev \
	--rescore-route "filetypes/crx" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 2002, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1876, in main
    _rescore_captured_route(args, routes, workers)
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1577, in _rescore_captured_route
    raise ValueError(f"{target}: captured row {rid} changed or disappeared; refresh the baseline")
ValueError: filetypes/crx: captured row 1333365279 changed or disappeared; refresh the baseline
make[2]: *** [Makefile:1268: azoth-calibrate] Error 1)

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9464 -> 0.9475; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `52119ae607923e13` | `0b7c3c1391435997` | `0e7c8c3a69939d75` |
| PR AUC | 0.9464 | 0.9475 | 0.9464 |
| ROC AUC | 0.9913 | 0.9913 | 0.9913 |
| F1 | 0.8396 | 0.8441 | 0.8396 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-13-00_20261205T041034-promote-52119ae607923e13_azoth-validate.log; tail: .venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13 --summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/general/threshold_scores.npz --partition dev \
	 --check-inputs-only
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper \
	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13 \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-crx-52119ae607923e13/score_table.npz \
	--partition dev \
	--rescore-route "filetypes/crx" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 2002, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1876, in main
    _rescore_captured_route(args, routes, workers)
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1577, in _rescore_captured_route
    raise ValueError(f"{target}: captured row {rid} changed or disappeared; refresh the baseline")
ValueError: filetypes/crx: captured row 1333365279 changed or disappeared; refresh the baseline
make[2]: *** [Makefile:1268: azoth-calibrate] Error 1)
