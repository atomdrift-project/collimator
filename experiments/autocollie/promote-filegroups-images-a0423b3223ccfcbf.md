# Promote REJECTED — `a0423b3223ccfcbf` on `filegroups/images`

Generated 2026-12-05T02:56:48Z

azoth-validate failed: signal: terminated (log /home/t/src/collimator/out/autocollie/runs/2026-12-04T19-21-36_20261204T191852-promote-a0423b3223ccfcbf_azoth-validate.log; tail: 2026-12-04 21:43:57,610 INFO collimator.data: corpus pass (max_id=11605744008 file_types=1 scores=none): 87 rows; dropped 0 member stub reports, 63 bad archive filler, 0 unreadable reports, 0 outside score bounds; 0.1s
2026-12-04 21:43:57,619 INFO collimator.model: ONNX input projection: 6707 -> 52 columns across 1 members
2026-12-04 21:43:57,635 INFO collimator.features: DB-backed feature extraction: 87 rows, 2 workers, batch_size=1024
2026-12-04 21:43:57,636 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-04 21:43:59,620 INFO collimator.matrix_store: disk-backed matrix ready: 87 rows, 38818 nnz, 0.00 GiB; scratch=/home/t/src/collimator/out/cache/matrix-scratch/matrix-4bu4gakq
2026-12-04 21:43:59,620 INFO azoth_calibrate_ensemble: filetypes/chm: saved route feature matrix cache out/cache/azoth-route-features/filetypes_chm-11605744008-92a5a2f9b3674ec3-ae636d695a43739f.matrix.npz
2026-12-04 21:43:59,634 INFO azoth_calibrate_ensemble: filetypes/chm: refreshed 87 rows in 2.1s (fetch 0.1s, filter 0.0s, load 0.0s, extract 2.0s, matrix 0.0s, predict 0.0s, write 0.0s; feature_cache_read 0.0s, feature_cache_write 0.0s; features=6707 nnz=38818)
2026-12-04 21:43:59,635 INFO azoth_calibrate_ensemble: scoring filegroups/data_recovery
2026-12-04 21:43:59,643 INFO azoth_calibrate_ensemble: filegroups/data_recovery: score identity changed in /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-a0423b3223ccfcbf/filegroups/data_recovery/calibration_scores.npz
2026-12-04 21:44:12,179 INFO collimator.data: corpus pass (max_id=11605744008 file_types=2 scores=none): 53006 rows; dropped 17 member stub reports, 13098 bad archive filler, 0 unreadable reports, 0 outside score bounds; 12.5s
2026-12-04 21:44:12,232 INFO collimator.model: ONNX input projection: 79933 -> 527 columns across 3 members
2026-12-04 21:44:13,045 INFO collimator.features: DB-backed feature extraction: 53006 rows, 2 workers, batch_size=1024
2026-12-04 21:44:13,046 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-04 21:44:32,751 INFO collimator.matrix_store: disk-backed matrix ready: 53006 rows, 4663755 nnz, 0.05 GiB; scratch=/home/t/src/collimator/out/cache/matrix-scratch/matrix-rimx3zmw
2026-12-04 21:44:33,595 INFO azoth_calibrate_ensemble: filegroups/data_recovery: refreshed 53006 rows in 34.0s (fetch 12.5s, filter 0.0s, load 0.1s, extract 20.5s, matrix 0.0s, predict 0.3s, write 0.1s; feature_cache_read 0.0s, feature_cache_write 0.0s; features=79933 nnz=4663755)
2026-12-04 21:44:33,606 INFO azoth_calibrate_ensemble: scoring filegroups/apk_android_retained_hnm_recovery
2026-12-04 21:44:33,609 INFO azoth_calibrate_ensemble: filegroups/apk_android_retained_hnm_recovery: score identity changed in /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-a0423b3223ccfcbf/filegroups/apk_android_retained_hnm_recovery/calibration_scores.npz
2026-12-04 21:44:33,660 INFO collimator.data: corpus pass (max_id=11605744008 file_types=2 scores=none): 1626 rows; dropped 2 member stub reports, 81 bad archive filler, 0 unreadable reports, 0 outside score bounds; 0.0s
2026-12-04 21:44:33,670 INFO collimator.model: ONNX input projection: 14220 -> 279 columns across 3 members
2026-12-04 21:44:33,717 INFO collimator.features: DB-backed feature extraction: 1626 rows, 2 workers, batch_size=1024
2026-12-04 21:44:33,719 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-04 21:44:47,556 INFO collimator.matrix_store: disk-backed matrix ready: 1626 rows, 1806509 nnz, 0.02 GiB; scratch=/home/t/src/collimator/out/cache/matrix-scratch/matrix-uvt6us38
2026-12-04 21:44:47,564 INFO azoth_calibrate_ensemble: filegroups/apk_android_retained_hnm_recovery: saved route feature matrix cache out/cache/azoth-route-features/filegroups_apk_android_retained_hnm_recovery-11605744008-0d6e6b50ea69a136-7b3e7f21135771d2.matrix.npz
2026-12-04 21:44:47,618 INFO azoth_calibrate_ensemble: filegroups/apk_android_retained_hnm_recovery: refreshed 1626 rows in 14.0s (fetch 0.1s, filter 0.0s, load 0.0s, extract 13.9s, matrix 0.0s, predict 0.0s, write 0.0s; feature_cache_read 0.0s, feature_cache_write 0.0s; features=14220 nnz=1806509)
2026-12-04 21:44:47,621 INFO azoth_calibrate_ensemble: scoring filegroups/archive_oct31
2026-12-04 21:44:47,629 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: score identity changed in /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-a0423b3223ccfcbf/filegroups/archive_oct31/calibration_scores.npz
2026-12-04 21:45:18,599 INFO collimator.data: corpus pass (max_id=11605744008 file_types=1 scores=none): 188450 rows; dropped 103 member stub reports, 213 bad archive filler, 0 unreadable reports, 0 outside score bounds; 31.0s
2026-12-04 21:45:18,713 INFO collimator.model: ONNX input projection: 43530 -> 7049 columns across 3 members
2026-12-04 21:45:26,126 INFO collimator.features: DB-backed feature extraction: 188450 rows, 2 workers, batch_size=1024
2026-12-04 21:45:26,128 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-04 21:45:57,433 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 3072/188450 rows (1.6%), 2797789 nnz, 0.03 GiB written, 79.5 rows/s; last_row_id=1662143502
2026-12-04 21:46:32,548 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 6144/188450 rows (3.3%), 4722003 nnz, 0.05 GiB written, 83.3 rows/s; last_row_id=2102027462
2026-12-04 21:46:56,128 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=2102543123..2313075647; age=36.8s pending=2 completed_behind_head=0 admission=2; cgroup=5.05 GiB memory_full_avg10=0.0% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
2026-12-04 21:47:23,979 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 9216/188450 rows (4.9%), 6673069 nnz, 0.07 GiB written, 73.6 rows/s; last_row_id=2582201625
2026-12-04 21:48:06,848 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 15360/188450 rows (8.2%), 9668365 nnz, 0.11 GiB written, 91.4 rows/s; last_row_id=2743242227
2026-12-04 21:48:38,460 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 18432/188450 rows (9.8%), 11059061 nnz, 0.12 GiB written, 92.3 rows/s; last_row_id=2772441733
2026-12-04 21:49:12,915 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 22528/188450 rows (12.0%), 13044368 nnz, 0.15 GiB written, 96.2 rows/s; last_row_id=2832202404
2026-12-04 21:49:53,840 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 28672/188450 rows (15.2%), 16418882 nnz, 0.18 GiB written, 104.2 rows/s; last_row_id=3272568767
2026-12-04 21:50:34,617 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 32768/188450 rows (17.4%), 18547768 nnz, 0.21 GiB written, 103.7 rows/s; last_row_id=3581814644
2026-12-04 21:51:19,473 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 36864/188450 rows (19.6%), 20781406 nnz, 0.23 GiB written, 102.2 rows/s; last_row_id=3760910588
2026-12-04 21:51:52,740 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 40960/188450 rows (21.7%), 22950883 nnz, 0.26 GiB written, 104.0 rows/s; last_row_id=3833778563
2026-12-04 21:52:23,172 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 46080/188450 rows (24.5%), 25377011 nnz, 0.28 GiB written, 108.6 rows/s; last_row_id=3880127912
2026-12-04 21:52:59,613 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 51200/188450 rows (27.2%), 27730114 nnz, 0.31 GiB written, 111.1 rows/s; last_row_id=3904625553
2026-12-04 21:53:39,344 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 55296/188450 rows (29.3%), 31564710 nnz, 0.35 GiB written, 110.5 rows/s; last_row_id=3931965184
2026-12-04 21:54:13,880 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 59392/188450 rows (31.5%), 34063311 nnz, 0.38 GiB written, 111.0 rows/s; last_row_id=3989513389
2026-12-04 21:54:48,131 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 64512/188450 rows (34.2%), 36515573 nnz, 0.41 GiB written, 113.3 rows/s; last_row_id=4072612887
2026-12-04 21:55:26,751 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 69632/188450 rows (36.9%), 39030294 nnz, 0.44 GiB written, 114.5 rows/s; last_row_id=4129948308
2026-12-04 21:56:03,336 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 73728/188450 rows (39.1%), 41037255 nnz, 0.46 GiB written, 114.4 rows/s; last_row_id=4151617498
2026-12-04 21:56:33,386 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 77824/188450 rows (41.3%), 43059066 nnz, 0.48 GiB written, 115.4 rows/s; last_row_id=4186998871
make[2]: *** [Makefile:1265: azoth-calibrate] Terminated)

## Gates

- **Confirm** (different seed, original profile): **PASS** — averaged 3-seed ensemble PR_AUC held: 0.9925 -> 0.9969; individual seeds may be noisy
- **Full-train** (inflated profile, original seed): **REJECTED** — see metrics below

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `a0423b3223ccfcbf` | `85140b23e0e41871` | `c3bda83c9a0519db` |
| PR AUC | 0.9925 | 0.9969 | 0.9887 |
| ROC AUC | 0.9991 | 0.9996 | 0.9995 |
| F1 | 0.9096 | 0.9752 | 0.9461 |

## Disposition

This spec did not survive the promotion ladder.

azoth-validate failed: signal: terminated (log /home/t/src/collimator/out/autocollie/runs/2026-12-04T19-21-36_20261204T191852-promote-a0423b3223ccfcbf_azoth-validate.log; tail: 2026-12-04 21:43:57,610 INFO collimator.data: corpus pass (max_id=11605744008 file_types=1 scores=none): 87 rows; dropped 0 member stub reports, 63 bad archive filler, 0 unreadable reports, 0 outside score bounds; 0.1s
2026-12-04 21:43:57,619 INFO collimator.model: ONNX input projection: 6707 -> 52 columns across 1 members
2026-12-04 21:43:57,635 INFO collimator.features: DB-backed feature extraction: 87 rows, 2 workers, batch_size=1024
2026-12-04 21:43:57,636 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-04 21:43:59,620 INFO collimator.matrix_store: disk-backed matrix ready: 87 rows, 38818 nnz, 0.00 GiB; scratch=/home/t/src/collimator/out/cache/matrix-scratch/matrix-4bu4gakq
2026-12-04 21:43:59,620 INFO azoth_calibrate_ensemble: filetypes/chm: saved route feature matrix cache out/cache/azoth-route-features/filetypes_chm-11605744008-92a5a2f9b3674ec3-ae636d695a43739f.matrix.npz
2026-12-04 21:43:59,634 INFO azoth_calibrate_ensemble: filetypes/chm: refreshed 87 rows in 2.1s (fetch 0.1s, filter 0.0s, load 0.0s, extract 2.0s, matrix 0.0s, predict 0.0s, write 0.0s; feature_cache_read 0.0s, feature_cache_write 0.0s; features=6707 nnz=38818)
2026-12-04 21:43:59,635 INFO azoth_calibrate_ensemble: scoring filegroups/data_recovery
2026-12-04 21:43:59,643 INFO azoth_calibrate_ensemble: filegroups/data_recovery: score identity changed in /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-a0423b3223ccfcbf/filegroups/data_recovery/calibration_scores.npz
2026-12-04 21:44:12,179 INFO collimator.data: corpus pass (max_id=11605744008 file_types=2 scores=none): 53006 rows; dropped 17 member stub reports, 13098 bad archive filler, 0 unreadable reports, 0 outside score bounds; 12.5s
2026-12-04 21:44:12,232 INFO collimator.model: ONNX input projection: 79933 -> 527 columns across 3 members
2026-12-04 21:44:13,045 INFO collimator.features: DB-backed feature extraction: 53006 rows, 2 workers, batch_size=1024
2026-12-04 21:44:13,046 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-04 21:44:32,751 INFO collimator.matrix_store: disk-backed matrix ready: 53006 rows, 4663755 nnz, 0.05 GiB; scratch=/home/t/src/collimator/out/cache/matrix-scratch/matrix-rimx3zmw
2026-12-04 21:44:33,595 INFO azoth_calibrate_ensemble: filegroups/data_recovery: refreshed 53006 rows in 34.0s (fetch 12.5s, filter 0.0s, load 0.1s, extract 20.5s, matrix 0.0s, predict 0.3s, write 0.1s; feature_cache_read 0.0s, feature_cache_write 0.0s; features=79933 nnz=4663755)
2026-12-04 21:44:33,606 INFO azoth_calibrate_ensemble: scoring filegroups/apk_android_retained_hnm_recovery
2026-12-04 21:44:33,609 INFO azoth_calibrate_ensemble: filegroups/apk_android_retained_hnm_recovery: score identity changed in /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-a0423b3223ccfcbf/filegroups/apk_android_retained_hnm_recovery/calibration_scores.npz
2026-12-04 21:44:33,660 INFO collimator.data: corpus pass (max_id=11605744008 file_types=2 scores=none): 1626 rows; dropped 2 member stub reports, 81 bad archive filler, 0 unreadable reports, 0 outside score bounds; 0.0s
2026-12-04 21:44:33,670 INFO collimator.model: ONNX input projection: 14220 -> 279 columns across 3 members
2026-12-04 21:44:33,717 INFO collimator.features: DB-backed feature extraction: 1626 rows, 2 workers, batch_size=1024
2026-12-04 21:44:33,719 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-04 21:44:47,556 INFO collimator.matrix_store: disk-backed matrix ready: 1626 rows, 1806509 nnz, 0.02 GiB; scratch=/home/t/src/collimator/out/cache/matrix-scratch/matrix-uvt6us38
2026-12-04 21:44:47,564 INFO azoth_calibrate_ensemble: filegroups/apk_android_retained_hnm_recovery: saved route feature matrix cache out/cache/azoth-route-features/filegroups_apk_android_retained_hnm_recovery-11605744008-0d6e6b50ea69a136-7b3e7f21135771d2.matrix.npz
2026-12-04 21:44:47,618 INFO azoth_calibrate_ensemble: filegroups/apk_android_retained_hnm_recovery: refreshed 1626 rows in 14.0s (fetch 0.1s, filter 0.0s, load 0.0s, extract 13.9s, matrix 0.0s, predict 0.0s, write 0.0s; feature_cache_read 0.0s, feature_cache_write 0.0s; features=14220 nnz=1806509)
2026-12-04 21:44:47,621 INFO azoth_calibrate_ensemble: scoring filegroups/archive_oct31
2026-12-04 21:44:47,629 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: score identity changed in /home/t/src/collimator/out/models/azoth-candidate-filegroups-images-a0423b3223ccfcbf/filegroups/archive_oct31/calibration_scores.npz
2026-12-04 21:45:18,599 INFO collimator.data: corpus pass (max_id=11605744008 file_types=1 scores=none): 188450 rows; dropped 103 member stub reports, 213 bad archive filler, 0 unreadable reports, 0 outside score bounds; 31.0s
2026-12-04 21:45:18,713 INFO collimator.model: ONNX input projection: 43530 -> 7049 columns across 3 members
2026-12-04 21:45:26,126 INFO collimator.features: DB-backed feature extraction: 188450 rows, 2 workers, batch_size=1024
2026-12-04 21:45:26,128 INFO collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
2026-12-04 21:45:57,433 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 3072/188450 rows (1.6%), 2797789 nnz, 0.03 GiB written, 79.5 rows/s; last_row_id=1662143502
2026-12-04 21:46:32,548 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 6144/188450 rows (3.3%), 4722003 nnz, 0.05 GiB written, 83.3 rows/s; last_row_id=2102027462
2026-12-04 21:46:56,128 WARNING collimator.features: ordered extraction waiting: rows=1024 ids=2102543123..2313075647; age=36.8s pending=2 completed_behind_head=0 admission=2; cgroup=5.05 GiB memory_full_avg10=0.0% events={'low': 0, 'high': 0, 'max': 0, 'oom': 0, 'oom_kill': 0, 'oom_group_kill': 0}
2026-12-04 21:47:23,979 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 9216/188450 rows (4.9%), 6673069 nnz, 0.07 GiB written, 73.6 rows/s; last_row_id=2582201625
2026-12-04 21:48:06,848 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 15360/188450 rows (8.2%), 9668365 nnz, 0.11 GiB written, 91.4 rows/s; last_row_id=2743242227
2026-12-04 21:48:38,460 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 18432/188450 rows (9.8%), 11059061 nnz, 0.12 GiB written, 92.3 rows/s; last_row_id=2772441733
2026-12-04 21:49:12,915 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 22528/188450 rows (12.0%), 13044368 nnz, 0.15 GiB written, 96.2 rows/s; last_row_id=2832202404
2026-12-04 21:49:53,840 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 28672/188450 rows (15.2%), 16418882 nnz, 0.18 GiB written, 104.2 rows/s; last_row_id=3272568767
2026-12-04 21:50:34,617 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 32768/188450 rows (17.4%), 18547768 nnz, 0.21 GiB written, 103.7 rows/s; last_row_id=3581814644
2026-12-04 21:51:19,473 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 36864/188450 rows (19.6%), 20781406 nnz, 0.23 GiB written, 102.2 rows/s; last_row_id=3760910588
2026-12-04 21:51:52,740 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 40960/188450 rows (21.7%), 22950883 nnz, 0.26 GiB written, 104.0 rows/s; last_row_id=3833778563
2026-12-04 21:52:23,172 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 46080/188450 rows (24.5%), 25377011 nnz, 0.28 GiB written, 108.6 rows/s; last_row_id=3880127912
2026-12-04 21:52:59,613 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 51200/188450 rows (27.2%), 27730114 nnz, 0.31 GiB written, 111.1 rows/s; last_row_id=3904625553
2026-12-04 21:53:39,344 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 55296/188450 rows (29.3%), 31564710 nnz, 0.35 GiB written, 110.5 rows/s; last_row_id=3931965184
2026-12-04 21:54:13,880 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 59392/188450 rows (31.5%), 34063311 nnz, 0.38 GiB written, 111.0 rows/s; last_row_id=3989513389
2026-12-04 21:54:48,131 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 64512/188450 rows (34.2%), 36515573 nnz, 0.41 GiB written, 113.3 rows/s; last_row_id=4072612887
2026-12-04 21:55:26,751 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 69632/188450 rows (36.9%), 39030294 nnz, 0.44 GiB written, 114.5 rows/s; last_row_id=4129948308
2026-12-04 21:56:03,336 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 73728/188450 rows (39.1%), 41037255 nnz, 0.46 GiB written, 114.4 rows/s; last_row_id=4151617498
2026-12-04 21:56:33,386 INFO azoth_calibrate_ensemble: filegroups/archive_oct31: extraction progress 77824/188450 rows (41.3%), 43059066 nnz, 0.48 GiB written, 115.4 rows/s; last_row_id=4186998871
make[2]: *** [Makefile:1265: azoth-calibrate] Terminated)
