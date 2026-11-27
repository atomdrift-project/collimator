# Promote REJECTED — `e6cb64d1e4d853e4` on `filegroups/bytecode`

Generated 2026-11-26T13:45:10Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-11-26T10-05-03_20261126T094159-promote-e6cb64d1e4d853e4_azoth-validate.log; tail: 	--summary /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-e6cb64d1e4d853e4/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-e6cb64d1e4d853e4/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-e6cb64d1e4d853e4/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-e6cb64d1e4d853e4/score_table.npz \
	--partition dev \
	 \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-11-26 08:36:50,856 INFO azoth_calibrate_ensemble: partition 'dev': 2424719 of 19401137 rows (12.5%) kept for fit/eval; score_table covers all 19401137
2026-11-26 08:45:04,265 INFO azoth_calibrate_ensemble: per-route extraction workers=16 (total requested=24, parallelism=1, ceiling=16)
2026-11-26 08:45:07,544 INFO azoth_calibrate_ensemble: scoring filegroups/archives
2026-11-26 08:45:09,590 INFO collimator.data: corpus pass (max_id=11010446859): 1891868 rows served from the pass cache
2026-11-26 08:45:10,134 INFO collimator.model: ONNX input projection: 49103 -> 9301 columns across 3 members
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

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9996 -> 1.0000; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `e6cb64d1e4d853e4` | `ffd13a08943daede` | `5051e05c286762ec` |
| PR AUC | 0.9996 | 1.0000 | 0.9972 |
| ROC AUC | 0.9999 | 1.0000 | 0.9999 |
| F1 | 0.9936 | 0.9992 | 0.9905 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-11-26T10-05-03_20261126T094159-promote-e6cb64d1e4d853e4_azoth-validate.log; tail: 	--summary /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-e6cb64d1e4d853e4/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-e6cb64d1e4d853e4/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-e6cb64d1e4d853e4/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-e6cb64d1e4d853e4/score_table.npz \
	--partition dev \
	 \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-11-26 08:36:50,856 INFO azoth_calibrate_ensemble: partition 'dev': 2424719 of 19401137 rows (12.5%) kept for fit/eval; score_table covers all 19401137
2026-11-26 08:45:04,265 INFO azoth_calibrate_ensemble: per-route extraction workers=16 (total requested=24, parallelism=1, ceiling=16)
2026-11-26 08:45:07,544 INFO azoth_calibrate_ensemble: scoring filegroups/archives
2026-11-26 08:45:09,590 INFO collimator.data: corpus pass (max_id=11010446859): 1891868 rows served from the pass cache
2026-11-26 08:45:10,134 INFO collimator.model: ONNX input projection: 49103 -> 9301 columns across 3 members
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
