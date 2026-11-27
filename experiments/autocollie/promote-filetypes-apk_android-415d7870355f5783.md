# Promote REJECTED — `415d7870355f5783` on `filetypes/apk_android`

Generated 2026-11-25T15:47:52Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-11-25T11-59-56_20261125T114714-promote-415d7870355f5783_azoth-validate.log; tail: 	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-apk_android-415d7870355f5783/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-apk_android-415d7870355f5783/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-apk_android-415d7870355f5783/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-apk_android-415d7870355f5783/score_table.npz \
	--partition dev \
	 \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-11-25 10:33:25,734 INFO azoth_calibrate_ensemble: partition 'dev': 2417659 of 19344213 rows (12.5%) kept for fit/eval; score_table covers all 19344213
2026-11-25 10:42:03,431 INFO azoth_calibrate_ensemble: per-route extraction workers=16 (total requested=24, parallelism=1, ceiling=16)
2026-11-25 10:42:06,567 INFO azoth_calibrate_ensemble: scoring filegroups/archives
2026-11-25 10:47:50,809 INFO collimator.data: corpus pass (max_id=10957419187 file_types=60 scores=none): 1855121 rows; dropped 10782 member stub reports, 9408 bad archive filler, 0 unreadable reports, 0 outside score bounds; 344.2s
2026-11-25 10:47:51,427 INFO collimator.model: ONNX input projection: 49103 -> 9301 columns across 3 members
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

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9977 -> 0.9982; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `415d7870355f5783` | `792c837f4506d3f0` | `d937dfd9fcab8204` |
| PR AUC | 0.9977 | 0.9982 | 0.9977 |
| ROC AUC | 0.9758 | 0.9807 | 0.9758 |
| F1 | 0.9799 | 0.9849 | 0.9799 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-11-25T11-59-56_20261125T114714-promote-415d7870355f5783_azoth-validate.log; tail: 	--summary /home/t/src/collimator/out/models/azoth-candidate-filetypes-apk_android-415d7870355f5783/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filetypes-apk_android-415d7870355f5783/general/threshold_scores.npz \
	--output /home/t/src/collimator/out/models/azoth-candidate-filetypes-apk_android-415d7870355f5783/config.json \
	--score-table /home/t/src/collimator/out/models/azoth-candidate-filetypes-apk_android-415d7870355f5783/score_table.npz \
	--partition dev \
	 \
	--parallelism 1 \
	 \
	 \
	 \
	 \
	--feature-cache-dir out/cache/azoth-route-features
2026-11-25 10:33:25,734 INFO azoth_calibrate_ensemble: partition 'dev': 2417659 of 19344213 rows (12.5%) kept for fit/eval; score_table covers all 19344213
2026-11-25 10:42:03,431 INFO azoth_calibrate_ensemble: per-route extraction workers=16 (total requested=24, parallelism=1, ceiling=16)
2026-11-25 10:42:06,567 INFO azoth_calibrate_ensemble: scoring filegroups/archives
2026-11-25 10:47:50,809 INFO collimator.data: corpus pass (max_id=10957419187 file_types=60 scores=none): 1855121 rows; dropped 10782 member stub reports, 9408 bad archive filler, 0 unreadable reports, 0 outside score bounds; 344.2s
2026-11-25 10:47:51,427 INFO collimator.model: ONNX input projection: 49103 -> 9301 columns across 3 members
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
