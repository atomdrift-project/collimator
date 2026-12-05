# Promote REJECTED — `0f5e4ab8740fa8ad` on `filegroups/images`

Generated 2026-12-05T04:11:45Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-11-31_20261205T040942-promote-0f5e4ab8740fa8ad_azoth-validate.log; tail: .venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad --summary /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/general/threshold_scores.npz --partition dev \
	 --check-inputs-only
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper \
	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/score_table.npz \
	--partition dev \
	--rescore-route "filegroups/images" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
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
ValueError: filegroups/images: captured row 29762956 changed or disappeared; refresh the baseline
make[2]: *** [Makefile:1268: azoth-calibrate] Error 1)

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9922 -> 0.9967; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `0f5e4ab8740fa8ad` | `1ae23c0f95711bcd` | `8c85bc5ffc1ccc84` |
| PR AUC | 0.9922 | 0.9967 | 0.9889 |
| ROC AUC | 0.9991 | 0.9996 | 0.9995 |
| F1 | 0.9546 | 0.9735 | 0.9500 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-11-31_20261205T040942-promote-0f5e4ab8740fa8ad_azoth-validate.log; tail: .venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad --summary /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/general/threshold_scores.npz --partition dev \
	 --check-inputs-only
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper \
	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-0f5e4ab8740fa8ad/score_table.npz \
	--partition dev \
	--rescore-route "filegroups/images" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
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
ValueError: filegroups/images: captured row 29762956 changed or disappeared; refresh the baseline
make[2]: *** [Makefile:1268: azoth-calibrate] Error 1)
