# Promote REJECTED — `c8f2e893f1a9f6a3` on `filetypes/python_sdist`

Generated 2026-12-05T07:03:43Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T06-54-11_20261205T063520-promote-c8f2e893f1a9f6a3_azoth-validate.log; tail: 	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3 \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3/score_table.npz \
	--partition dev \
	--rescore-route "filetypes/python_sdist" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-12-05 01:55:03,310 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: excluding 13 captured rows whose labels, types, or split changed
2026-12-05 01:55:03,568 INFO collimator.model: ONNX input projection: 268873 -> 1330 columns across 1 members
2026-12-05 01:55:03,627 INFO azoth_calibrate_ensemble: rescoring filetypes/python_sdist on 5554 captured rows; reusing predictions for 124 companion models
2026-12-05 01:55:03,627 INFO collimator.features: DB-backed feature extraction: 5554 rows, 2 workers, batch_size=1024
2026-12-05 01:55:03,629 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=61 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-05 01:55:03,629 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-05 01:55:43,629 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=34281..3587935671; age=39.5s pending=2 completed_behind_head=0 admission=2; cgroup=81.00 GiB memory_full_avg10=0.5% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
2026-12-05 01:57:18,489 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: captured rows changed during extraction; refreshing the route cohort and retrying (1/2)
2026-12-05 01:58:22,986 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: excluding 13 captured rows whose labels, types, or split changed
2026-12-05 01:58:23,179 INFO collimator.model: ONNX input projection: 268873 -> 1330 columns across 1 members
2026-12-05 01:58:23,253 INFO azoth_calibrate_ensemble: rescoring filetypes/python_sdist on 5554 captured rows; reusing predictions for 124 companion models
2026-12-05 01:58:23,253 INFO collimator.features: DB-backed feature extraction: 5554 rows, 2 workers, batch_size=1024
2026-12-05 01:58:23,254 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=61 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-05 01:58:23,254 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-05 01:59:03,254 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=34281..3587935671; age=39.4s pending=2 completed_behind_head=0 admission=2; cgroup=79.53 GiB memory_full_avg10=0.5% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
2026-12-05 02:00:33,410 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: captured rows changed during extraction; refreshing the route cohort and retrying (2/2)
2026-12-05 02:01:32,385 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: excluding 13 captured rows whose labels, types, or split changed
2026-12-05 02:01:32,534 INFO collimator.model: ONNX input projection: 268873 -> 1330 columns across 1 members
2026-12-05 02:01:32,606 INFO azoth_calibrate_ensemble: rescoring filetypes/python_sdist on 5554 captured rows; reusing predictions for 124 companion models
2026-12-05 02:01:32,607 INFO collimator.features: DB-backed feature extraction: 5554 rows, 2 workers, batch_size=1024
2026-12-05 02:01:32,608 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=61 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-05 02:01:32,608 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-05 02:02:12,608 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=34281..3587935671; age=39.5s pending=2 completed_behind_head=0 admission=2; cgroup=79.17 GiB memory_full_avg10=0.5% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 2028, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1896, in main
    _rescore_captured_route(args, routes, workers)
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1615, in _rescore_captured_route
    raise ValueError(f"{target}: scoring rows changed during extraction; retry validation")
ValueError: filetypes/python_sdist: scoring rows changed during extraction; retry validation
make[1]: *** [Makefile:1268: azoth-calibrate] Error 1
make[1]: Leaving directory '/home/t/src/collimator')

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9938 -> 0.9940; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `c8f2e893f1a9f6a3` | `439742c09c842453` | `c7b006367efb77d3` |
| PR AUC | 0.9938 | 0.9940 | 0.9938 |
| ROC AUC | 0.9975 | 0.9975 | 0.9975 |
| F1 | 0.9636 | 0.9608 | 0.9636 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-12-05T06-54-11_20261205T063520-promote-c8f2e893f1a9f6a3_azoth-validate.log; tail: 	--workers 2 \
	--azoth-root /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3 \
	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-python_sdist-c8f2e893f1a9f6a3/score_table.npz \
	--partition dev \
	--rescore-route "filetypes/python_sdist" --baseline-bundle "/home/t/src/collimator/out/autocollie/staged-validation/7f435c9b423d2f2f-wtmdcdc4" \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-12-05 01:55:03,310 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: excluding 13 captured rows whose labels, types, or split changed
2026-12-05 01:55:03,568 INFO collimator.model: ONNX input projection: 268873 -> 1330 columns across 1 members
2026-12-05 01:55:03,627 INFO azoth_calibrate_ensemble: rescoring filetypes/python_sdist on 5554 captured rows; reusing predictions for 124 companion models
2026-12-05 01:55:03,627 INFO collimator.features: DB-backed feature extraction: 5554 rows, 2 workers, batch_size=1024
2026-12-05 01:55:03,629 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=61 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-05 01:55:03,629 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-05 01:55:43,629 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=34281..3587935671; age=39.5s pending=2 completed_behind_head=0 admission=2; cgroup=81.00 GiB memory_full_avg10=0.5% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
2026-12-05 01:57:18,489 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: captured rows changed during extraction; refreshing the route cohort and retrying (1/2)
2026-12-05 01:58:22,986 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: excluding 13 captured rows whose labels, types, or split changed
2026-12-05 01:58:23,179 INFO collimator.model: ONNX input projection: 268873 -> 1330 columns across 1 members
2026-12-05 01:58:23,253 INFO azoth_calibrate_ensemble: rescoring filetypes/python_sdist on 5554 captured rows; reusing predictions for 124 companion models
2026-12-05 01:58:23,253 INFO collimator.features: DB-backed feature extraction: 5554 rows, 2 workers, batch_size=1024
2026-12-05 01:58:23,254 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=61 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-05 01:58:23,254 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-05 01:59:03,254 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=34281..3587935671; age=39.4s pending=2 completed_behind_head=0 admission=2; cgroup=79.53 GiB memory_full_avg10=0.5% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
2026-12-05 02:00:33,410 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: captured rows changed during extraction; refreshing the route cohort and retrying (2/2)
2026-12-05 02:01:32,385 WARNING azoth_calibrate_ensemble: filetypes/python_sdist: excluding 13 captured rows whose labels, types, or split changed
2026-12-05 02:01:32,534 INFO collimator.model: ONNX input projection: 268873 -> 1330 columns across 1 members
2026-12-05 02:01:32,606 INFO azoth_calibrate_ensemble: rescoring filetypes/python_sdist on 5554 captured rows; reusing predictions for 124 companion models
2026-12-05 02:01:32,607 INFO collimator.features: DB-backed feature extraction: 5554 rows, 2 workers, batch_size=1024
2026-12-05 02:01:32,608 INFO collimator.features: mem-aware workers: 2 workers fit (headroom=61 GB after reserve=48 GB, per_worker=2.0 GB)
2026-12-05 02:01:32,608 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-05 02:02:12,608 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=34281..3587935671; age=39.5s pending=2 completed_behind_head=0 admission=2; cgroup=79.17 GiB memory_full_avg10=0.5% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 2028, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1896, in main
    _rescore_captured_route(args, routes, workers)
    ~~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1615, in _rescore_captured_route
    raise ValueError(f"{target}: scoring rows changed during extraction; retry validation")
ValueError: filetypes/python_sdist: scoring rows changed during extraction; retry validation
make[1]: *** [Makefile:1268: azoth-calibrate] Error 1
make[1]: Leaving directory '/home/t/src/collimator')
