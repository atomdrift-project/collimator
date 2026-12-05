# Promote REJECTED — `b94b7e3c16d684c0` on `filetypes/python_sdist`

Generated 2026-12-05T05:24:26Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T05-21-25_20261205T050041-promote-b94b7e3c16d684c0_azoth-validate.log; tail: .venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0 --summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/general/threshold_scores.npz --partition dev \
	 --check-inputs-only
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper \
	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0 \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/score_table.npz \
	--partition dev \
	--rescore-route "filetypes/python_sdist" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-12-05 00:22:04,850 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: excluding 13 captured rows whose labels, types, or split changed
2026-12-05 00:22:05,105 INFO collimator.model: ONNX input projection: 265959 -> 869 columns across 1 members
2026-12-05 00:22:05,184 INFO azoth_calibrate_ensemble: rescoring filetypes/python_sdist on 5554 captured rows; reusing predictions for 124 companion models
2026-12-05 00:22:05,184 INFO collimator.features: DB-backed feature extraction: 5554 rows, 2 workers, batch_size=1024
2026-12-05 00:22:05,186 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=61 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-05 00:22:05,186 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-05 00:22:45,186 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=34281..3587935671; age=39.5s pending=2 completed_behind_head=0 admission=2; cgroup=87.96 GiB memory_full_avg10=0.7% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 2020, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1894, in main
    _rescore_captured_route(args, routes, workers)
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1615, in _rescore_captured_route
    raise ValueError(f"{target}: scoring rows changed during extraction; retry validation")
ValueError: filetypes/python_sdist: scoring rows changed during extraction; retry validation
make[2]: *** [Makefile:1268: azoth-calibrate] Error 1)

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9918 -> 0.9943; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `b94b7e3c16d684c0` | `20560642165bc081` | `ecb91ea1da94e901` |
| PR AUC | 0.9918 | 0.9943 | 0.9918 |
| ROC AUC | 0.9969 | 0.9977 | 0.9969 |
| F1 | 0.9404 | 0.9618 | 0.9404 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T05-21-25_20261205T050041-promote-b94b7e3c16d684c0_azoth-validate.log; tail: .venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0 --summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/general/threshold_scores.npz --partition dev \
	 --check-inputs-only
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper \
	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0 \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-b94b7e3c16d684c0/score_table.npz \
	--partition dev \
	--rescore-route "filetypes/python_sdist" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-12-05 00:22:04,850 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: excluding 13 captured rows whose labels, types, or split changed
2026-12-05 00:22:05,105 INFO collimator.model: ONNX input projection: 265959 -> 869 columns across 1 members
2026-12-05 00:22:05,184 INFO azoth_calibrate_ensemble: rescoring filetypes/python_sdist on 5554 captured rows; reusing predictions for 124 companion models
2026-12-05 00:22:05,184 INFO collimator.features: DB-backed feature extraction: 5554 rows, 2 workers, batch_size=1024
2026-12-05 00:22:05,186 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=61 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-05 00:22:05,186 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-05 00:22:45,186 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=34281..3587935671; age=39.5s pending=2 completed_behind_head=0 admission=2; cgroup=87.96 GiB memory_full_avg10=0.7% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 2020, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1894, in main
    _rescore_captured_route(args, routes, workers)
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1615, in _rescore_captured_route
    raise ValueError(f"{target}: scoring rows changed during extraction; retry validation")
ValueError: filetypes/python_sdist: scoring rows changed during extraction; retry validation
make[2]: *** [Makefile:1268: azoth-calibrate] Error 1)
