# Promote REJECTED — `d4daf83659f60df5` on `filetypes/go_module`

Generated 2026-12-04T19:12:18Z

confirm did not hold: experiment failed: timed out after 1h30m0s (timeout(1) exit 124)
--- experiment log tail ---
...(truncated)...
res: trigram prevalence benign-shortlist-0: 98/98 batches processed, 373.7s elapsed
13:19:49 INFO  collimator.features: trigram shortlist: round 2, 8192 candidates, 13/500 accepted so far
13:19:49 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50000 benign rows, 0/98 batches resumed
13:19:49 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
13:20:27 INFO  collimator.features: trigram prevalence benign-shortlist-1: 5/98 batches processed, 38.8s elapsed
13:21:01 INFO  collimator.features: trigram prevalence benign-shortlist-1: 12/98 batches processed, 71.9s elapsed
13:21:36 INFO  collimator.features: trigram prevalence benign-shortlist-1: 20/98 batches processed, 107.0s elapsed
13:22:09 INFO  collimator.features: trigram prevalence benign-shortlist-1: 26/98 batches processed, 139.9s elapsed
13:22:42 INFO  collimator.features: trigram prevalence benign-shortlist-1: 32/98 batches processed, 173.2s elapsed
13:23:16 INFO  collimator.features: trigram prevalence benign-shortlist-1: 38/98 batches processed, 207.7s elapsed
13:23:58 INFO  collimator.features: trigram prevalence benign-shortlist-1: 44/98 batches processed, 249.3s elapsed
13:24:38 INFO  collimator.features: trigram prevalence benign-shortlist-1: 48/98 batches processed, 289.7s elapsed
13:25:16 INFO  collimator.features: trigram prevalence benign-shortlist-1: 52/98 batches processed, 327.4s elapsed
13:25:48 INFO  collimator.features: trigram prevalence benign-shortlist-1: 61/98 batches processed, 359.5s elapsed
13:26:21 INFO  collimator.features: trigram prevalence benign-shortlist-1: 69/98 batches processed, 392.4s elapsed
13:26:52 INFO  collimator.features: trigram prevalence benign-shortlist-1: 77/98 batches processed, 423.4s elapsed
13:27:23 INFO  collimator.features: trigram prevalence benign-shortlist-1: 84/98 batches processed, 454.4s elapsed
13:27:59 INFO  collimator.features: trigram prevalence benign-shortlist-1: 89/98 batches processed, 489.9s elapsed
13:28:30 INFO  collimator.features: trigram prevalence benign-shortlist-1: 94/98 batches processed, 521.6s elapsed
13:29:06 INFO  collimator.features: trigram prevalence benign-shortlist-1: 98/98 batches processed, 557.1s elapsed
13:29:06 INFO  collimator.features: trigram selection complete: 12288 shortlist candidates tested, 500 selected, 2 rounds, exhaustive fallback=False
13:29:06 INFO  collimator.features: extended metrics: 288 keys from 5000 scanned rows (always-keep below threshold: ast_depth_capped)
13:29:06 INFO  collimator.features: crit-category n-grams: 36 unigrams, 167 bigrams, 500 trigrams from 5000 scanned rows
13:29:07 INFO  collimator.features: ATT&CK/MBC n-grams: 500/500 atk bi/tri, 500/500 mbc bi/tri from 5000 scanned rows
13:29:07 INFO  collimator.features: feature vocabulary: 23316 columns (no fixed name filter)
13:29:07 INFO  collimator.features: vocab: 867 paths, 148 filetypes, 2480 elements, 5000 bigrams, 0 ghosts, 288 ext_metrics -> 23316 features
13:29:07 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
13:52:50 INFO  collimator.features: ruleword: 643467 distinct words, 10000 selected (document frequency >= 5, cap 10000)
13:52:53 INFO  collimator.features: contextword: 8190458 distinct words, 10000 selected (document frequency >= 5, cap 10000)
13:52:53 INFO  collimator.features: saved feature spec: 43316 features to out/cache/experiment/azoth/vocabulary_cb71802200661fee944228e4f1d25e3950737b107f2f5c2260b65cc2b256f7b2/feature_spec.tmp
13:52:53 INFO  collimator.experiment: pass 2: extracting all features (worker-local DB fetching)
13:52:53 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=83 GB after reserve=48 GB, per_worker=2.0 GB)
13:52:53 INFO  collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
make[2]: *** [Makefile:2212: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-12-04T17-42-18_20261204T174218-confirm-d4daf83659f60df5_try_full_rule_keywords_false_replay_confirm_seedsearch_3.log

## Gates

- **Confirm** (different seed, original profile): **FAIL** — experiment failed: timed out after 1h30m0s (timeout(1) exit 124)
--- experiment log tail ---
...(truncated)...
res: trigram prevalence benign-shortlist-0: 98/98 batches processed, 373.7s elapsed
13:19:49 INFO  collimator.features: trigram shortlist: round 2, 8192 candidates, 13/500 accepted so far
13:19:49 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50000 benign rows, 0/98 batches resumed
13:19:49 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
13:20:27 INFO  collimator.features: trigram prevalence benign-shortlist-1: 5/98 batches processed, 38.8s elapsed
13:21:01 INFO  collimator.features: trigram prevalence benign-shortlist-1: 12/98 batches processed, 71.9s elapsed
13:21:36 INFO  collimator.features: trigram prevalence benign-shortlist-1: 20/98 batches processed, 107.0s elapsed
13:22:09 INFO  collimator.features: trigram prevalence benign-shortlist-1: 26/98 batches processed, 139.9s elapsed
13:22:42 INFO  collimator.features: trigram prevalence benign-shortlist-1: 32/98 batches processed, 173.2s elapsed
13:23:16 INFO  collimator.features: trigram prevalence benign-shortlist-1: 38/98 batches processed, 207.7s elapsed
13:23:58 INFO  collimator.features: trigram prevalence benign-shortlist-1: 44/98 batches processed, 249.3s elapsed
13:24:38 INFO  collimator.features: trigram prevalence benign-shortlist-1: 48/98 batches processed, 289.7s elapsed
13:25:16 INFO  collimator.features: trigram prevalence benign-shortlist-1: 52/98 batches processed, 327.4s elapsed
13:25:48 INFO  collimator.features: trigram prevalence benign-shortlist-1: 61/98 batches processed, 359.5s elapsed
13:26:21 INFO  collimator.features: trigram prevalence benign-shortlist-1: 69/98 batches processed, 392.4s elapsed
13:26:52 INFO  collimator.features: trigram prevalence benign-shortlist-1: 77/98 batches processed, 423.4s elapsed
13:27:23 INFO  collimator.features: trigram prevalence benign-shortlist-1: 84/98 batches processed, 454.4s elapsed
13:27:59 INFO  collimator.features: trigram prevalence benign-shortlist-1: 89/98 batches processed, 489.9s elapsed
13:28:30 INFO  collimator.features: trigram prevalence benign-shortlist-1: 94/98 batches processed, 521.6s elapsed
13:29:06 INFO  collimator.features: trigram prevalence benign-shortlist-1: 98/98 batches processed, 557.1s elapsed
13:29:06 INFO  collimator.features: trigram selection complete: 12288 shortlist candidates tested, 500 selected, 2 rounds, exhaustive fallback=False
13:29:06 INFO  collimator.features: extended metrics: 288 keys from 5000 scanned rows (always-keep below threshold: ast_depth_capped)
13:29:06 INFO  collimator.features: crit-category n-grams: 36 unigrams, 167 bigrams, 500 trigrams from 5000 scanned rows
13:29:07 INFO  collimator.features: ATT&CK/MBC n-grams: 500/500 atk bi/tri, 500/500 mbc bi/tri from 5000 scanned rows
13:29:07 INFO  collimator.features: feature vocabulary: 23316 columns (no fixed name filter)
13:29:07 INFO  collimator.features: vocab: 867 paths, 148 filetypes, 2480 elements, 5000 bigrams, 0 ghosts, 288 ext_metrics -> 23316 features
13:29:07 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
13:52:50 INFO  collimator.features: ruleword: 643467 distinct words, 10000 selected (document frequency >= 5, cap 10000)
13:52:53 INFO  collimator.features: contextword: 8190458 distinct words, 10000 selected (document frequency >= 5, cap 10000)
13:52:53 INFO  collimator.features: saved feature spec: 43316 features to out/cache/experiment/azoth/vocabulary_cb71802200661fee944228e4f1d25e3950737b107f2f5c2260b65cc2b256f7b2/feature_spec.tmp
13:52:53 INFO  collimator.experiment: pass 2: extracting all features (worker-local DB fetching)
13:52:53 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=83 GB after reserve=48 GB, per_worker=2.0 GB)
13:52:53 INFO  collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
make[2]: *** [Makefile:2212: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-12-04T17-42-18_20261204T174218-confirm-d4daf83659f60df5_try_full_rule_keywords_false_replay_confirm_seedsearch_3.log
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `d4daf83659f60df5` | `` | `—` |
| PR AUC | 0.9690 | — | — |
| ROC AUC | 0.9977 | — | — |
| F1 | 0.8657 | — | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: experiment failed: timed out after 1h30m0s (timeout(1) exit 124)
--- experiment log tail ---
...(truncated)...
res: trigram prevalence benign-shortlist-0: 98/98 batches processed, 373.7s elapsed
13:19:49 INFO  collimator.features: trigram shortlist: round 2, 8192 candidates, 13/500 accepted so far
13:19:49 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50000 benign rows, 0/98 batches resumed
13:19:49 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
13:20:27 INFO  collimator.features: trigram prevalence benign-shortlist-1: 5/98 batches processed, 38.8s elapsed
13:21:01 INFO  collimator.features: trigram prevalence benign-shortlist-1: 12/98 batches processed, 71.9s elapsed
13:21:36 INFO  collimator.features: trigram prevalence benign-shortlist-1: 20/98 batches processed, 107.0s elapsed
13:22:09 INFO  collimator.features: trigram prevalence benign-shortlist-1: 26/98 batches processed, 139.9s elapsed
13:22:42 INFO  collimator.features: trigram prevalence benign-shortlist-1: 32/98 batches processed, 173.2s elapsed
13:23:16 INFO  collimator.features: trigram prevalence benign-shortlist-1: 38/98 batches processed, 207.7s elapsed
13:23:58 INFO  collimator.features: trigram prevalence benign-shortlist-1: 44/98 batches processed, 249.3s elapsed
13:24:38 INFO  collimator.features: trigram prevalence benign-shortlist-1: 48/98 batches processed, 289.7s elapsed
13:25:16 INFO  collimator.features: trigram prevalence benign-shortlist-1: 52/98 batches processed, 327.4s elapsed
13:25:48 INFO  collimator.features: trigram prevalence benign-shortlist-1: 61/98 batches processed, 359.5s elapsed
13:26:21 INFO  collimator.features: trigram prevalence benign-shortlist-1: 69/98 batches processed, 392.4s elapsed
13:26:52 INFO  collimator.features: trigram prevalence benign-shortlist-1: 77/98 batches processed, 423.4s elapsed
13:27:23 INFO  collimator.features: trigram prevalence benign-shortlist-1: 84/98 batches processed, 454.4s elapsed
13:27:59 INFO  collimator.features: trigram prevalence benign-shortlist-1: 89/98 batches processed, 489.9s elapsed
13:28:30 INFO  collimator.features: trigram prevalence benign-shortlist-1: 94/98 batches processed, 521.6s elapsed
13:29:06 INFO  collimator.features: trigram prevalence benign-shortlist-1: 98/98 batches processed, 557.1s elapsed
13:29:06 INFO  collimator.features: trigram selection complete: 12288 shortlist candidates tested, 500 selected, 2 rounds, exhaustive fallback=False
13:29:06 INFO  collimator.features: extended metrics: 288 keys from 5000 scanned rows (always-keep below threshold: ast_depth_capped)
13:29:06 INFO  collimator.features: crit-category n-grams: 36 unigrams, 167 bigrams, 500 trigrams from 5000 scanned rows
13:29:07 INFO  collimator.features: ATT&CK/MBC n-grams: 500/500 atk bi/tri, 500/500 mbc bi/tri from 5000 scanned rows
13:29:07 INFO  collimator.features: feature vocabulary: 23316 columns (no fixed name filter)
13:29:07 INFO  collimator.features: vocab: 867 paths, 148 filetypes, 2480 elements, 5000 bigrams, 0 ghosts, 288 ext_metrics -> 23316 features
13:29:07 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
13:52:50 INFO  collimator.features: ruleword: 643467 distinct words, 10000 selected (document frequency >= 5, cap 10000)
13:52:53 INFO  collimator.features: contextword: 8190458 distinct words, 10000 selected (document frequency >= 5, cap 10000)
13:52:53 INFO  collimator.features: saved feature spec: 43316 features to out/cache/experiment/azoth/vocabulary_cb71802200661fee944228e4f1d25e3950737b107f2f5c2260b65cc2b256f7b2/feature_spec.tmp
13:52:53 INFO  collimator.experiment: pass 2: extracting all features (worker-local DB fetching)
13:52:53 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=83 GB after reserve=48 GB, per_worker=2.0 GB)
13:52:53 INFO  collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
make[2]: *** [Makefile:2212: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-12-04T17-42-18_20261204T174218-confirm-d4daf83659f60df5_try_full_rule_keywords_false_replay_confirm_seedsearch_3.log
