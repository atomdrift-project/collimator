# Promote REJECTED — `5e2bf26d9b508dea` on `filegroups/bytecode`

Generated 2026-11-23T10:07:50Z

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-11-23T10-07-48_20261123T095110-promote-5e2bf26d9b508dea_azoth-validate.log; tail: make[1]: Entering directory '/home/t/src/collimator'
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-5e2bf26d9b508dea --summary /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-5e2bf26d9b508dea/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-5e2bf26d9b508dea/general/threshold_scores.npz --partition dev \
	 \
	 --check-inputs-only
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1734, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1505, in main
    routes = list(_load_routes(args.summary))
                  ~~~~~~~~~~~~^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1118, in _load_routes
    if item.get("error") or item.get("kind") not in {"filegroup", "filetype"}:
       ^^^^^^^^
AttributeError: 'NoneType' object has no attribute 'get'
make[1]: *** [Makefile:1262: azoth-calibrate] Error 1
make[1]: Leaving directory '/home/t/src/collimator')

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9999 -> 1.0000; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `5e2bf26d9b508dea` | `b4dbce587d0b9197` | `af4b4a7820b29fc8` |
| PR AUC | 0.9999 | 1.0000 | 0.9991 |
| ROC AUC | 1.0000 | 1.0000 | 1.0000 |
| F1 | 0.9947 | 0.9989 | 0.9930 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: exit status 2 (log /home/t/src/collimator/out/autocollie/runs/2026-11-23T10-07-48_20261123T095110-promote-5e2bf26d9b508dea_azoth-validate.log; tail: make[1]: Entering directory '/home/t/src/collimator'
.venv/bin/python scripts/azoth_calibrate_ensemble.py \
	--db postgres://hopper@localhost:5432/hopper --azoth-root /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-5e2bf26d9b508dea --summary /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-5e2bf26d9b508dea/specialists.json \
	--general-scores /home/t/src/collimator/out/models/azoth-candidate-filegroups-bytecode-5e2bf26d9b508dea/general/threshold_scores.npz --partition dev \
	 \
	 --check-inputs-only
Traceback (most recent call last):
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1734, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1505, in main
    routes = list(_load_routes(args.summary))
                  ~~~~~~~~~~~~^^^^^^^^^^^^^^
  File "/home/t/src/collimator/scripts/azoth_calibrate_ensemble.py", line 1118, in _load_routes
    if item.get("error") or item.get("kind") not in {"filegroup", "filetype"}:
       ^^^^^^^^
AttributeError: 'NoneType' object has no attribute 'get'
make[1]: *** [Makefile:1262: azoth-calibrate] Error 1
make[1]: Leaving directory '/home/t/src/collimator')
