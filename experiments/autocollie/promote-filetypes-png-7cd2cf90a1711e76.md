# Promote REJECTED — `7cd2cf90a1711e76` on `filetypes/png`

Generated 2026-11-26T19:12:52Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-11-26T14-37-18_20261126T141721-promote-7cd2cf90a1711e76_azoth-validate.log; tail: 	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-png-7cd2cf90a1711e76/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-png-7cd2cf90a1711e76/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-png-7cd2cf90a1711e76/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-png-7cd2cf90a1711e76/score_table.npz \
	--partition dev \
	 \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-11-26 14:04:46,283 INFO azoth_calibrate_ensemble: partition 'dev': 2424719 of 19401137 rows (12.5%) kept for fit/eval; score_table covers all 19401137
2026-11-26 14:12:45,602 INFO azoth_calibrate_ensemble: per-route extraction workers=16 (total requested=24, parallelism=1, ceiling=16)
2026-11-26 14:12:49,207 INFO azoth_calibrate_ensemble: scoring filegroups/archives
2026-11-26 14:12:51,236 INFO collimator.data: corpus pass (max_id=11010446859): 1891868 rows served from the pass cache
2026-11-26 14:12:51,753 INFO collimator.model: ONNX input projection: 49103 -> 9301 columns across 3 members
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1734, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1617, in main
    route_scores.extend(_run_score_jobs(score_jobs, row_ids, args.parallelism, args.log_level))
                        ~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1365, in _run_score_jobs
    results.append(_score_route_worker(dict(job, row_index=index)))
                   ~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/src/collimator/profiling.py", line 64, in wrapped
    return fn(*args, **kwargs)
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1315, in _score_route_worker
    return _score_route(
        job["db_path"],
    ...<8 lines>...
        cache_context=job.get("cache_context"),
    )
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 383, in _score_route
    return _score_route_impl(db_path, route, **options)
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 531, in _score_route_impl
    before_fingerprints = _capture_row_fingerprints(db_path, rows)
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 400, in _capture_row_fingerprints
    versions = conn.execute(
        'SELECT id, xmin::text FROM samples WHERE id = ANY(%s) '
        'AND cleave_result IS NOT NULL', (list(positions),))
  File "/home/t/src/collimator/.venv/lib/python3.14/site-packages/psycopg/connection.py", line 304, in execute
    raise ex.with_traceback(None)
psycopg.errors.UndefinedColumn: column "cleave_result" does not exist
LINE 1: ...d, xmin::text FROM samples WHERE id = ANY($1) AND cleave_res...
                                                             ^
make[1]: *** [Makefile:1265: azoth-calibrate] Error 1
make[1]: Leaving directory '/home/t/src/collimator')

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9940 -> 0.9978; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `7cd2cf90a1711e76` | `de806b6d888e92d1` | `74737892d33d95a5` |
| PR AUC | 0.9940 | 0.9978 | 0.9936 |
| ROC AUC | 0.9994 | 0.9997 | 0.9998 |
| F1 | 0.9600 | 0.9766 | 0.9470 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-11-26T14-37-18_20261126T141721-promote-7cd2cf90a1711e76_azoth-validate.log; tail: 	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-png-7cd2cf90a1711e76/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-png-7cd2cf90a1711e76/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-png-7cd2cf90a1711e76/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-png-7cd2cf90a1711e76/score_table.npz \
	--partition dev \
	 \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-11-26 14:04:46,283 INFO azoth_calibrate_ensemble: partition 'dev': 2424719 of 19401137 rows (12.5%) kept for fit/eval; score_table covers all 19401137
2026-11-26 14:12:45,602 INFO azoth_calibrate_ensemble: per-route extraction workers=16 (total requested=24, parallelism=1, ceiling=16)
2026-11-26 14:12:49,207 INFO azoth_calibrate_ensemble: scoring filegroups/archives
2026-11-26 14:12:51,236 INFO collimator.data: corpus pass (max_id=11010446859): 1891868 rows served from the pass cache
2026-11-26 14:12:51,753 INFO collimator.model: ONNX input projection: 49103 -> 9301 columns across 3 members
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1734, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1617, in main
    route_scores.extend(_run_score_jobs(score_jobs, row_ids, args.parallelism, args.log_level))
                        ~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1365, in _run_score_jobs
    results.append(_score_route_worker(dict(job, row_index=index)))
                   ~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/t/src/collimator/src/collimator/profiling.py", line 64, in wrapped
    return fn(*args, **kwargs)
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1315, in _score_route_worker
    return _score_route(
        job["db_path"],
    ...<8 lines>...
        cache_context=job.get("cache_context"),
    )
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 383, in _score_route
    return _score_route_impl(db_path, route, **options)
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 531, in _score_route_impl
    before_fingerprints = _capture_row_fingerprints(db_path, rows)
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 400, in _capture_row_fingerprints
    versions = conn.execute(
        'SELECT id, xmin::text FROM samples WHERE id = ANY(%s) '
        'AND cleave_result IS NOT NULL', (list(positions),))
  File "/home/t/src/collimator/.venv/lib/python3.14/site-packages/psycopg/connection.py", line 304, in execute
    raise ex.with_traceback(None)
psycopg.errors.UndefinedColumn: column "cleave_result" does not exist
LINE 1: ...d, xmin::text FROM samples WHERE id = ANY($1) AND cleave_res...
                                                             ^
make[1]: *** [Makefile:1265: azoth-calibrate] Error 1
make[1]: Leaving directory '/home/t/src/collimator')
