# Promote REJECTED — `4b39a9c4966981f9` on `filetypes/go_module`

Generated 2026-12-05T06:24:20Z

confirm did not hold: experiment failed: timed out after 1h30m0s (timeout(1) exit 124)
--- experiment log tail ---
...(truncated)...
12 shards through 16 writers in 343s, appended in 0s
00:28:37 INFO  collimator.features: trigram shortlist: round 2, 8192 candidates, 13/500 accepted so far
00:28:38 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50000 benign rows, 0/98 batches resumed
00:28:38 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=60 GB after reserve=48 GB, per_worker=2.0 GB)
00:28:38 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
00:29:09 INFO  collimator.features: trigram prevalence benign-shortlist-1: 8/98 batches processed, 30.9s elapsed
00:29:39 INFO  collimator.features: trigram prevalence benign-shortlist-1: 18/98 batches processed, 61.7s elapsed
00:30:11 INFO  collimator.features: trigram prevalence benign-shortlist-1: 27/98 batches processed, 93.5s elapsed
00:30:45 INFO  collimator.features: trigram prevalence benign-shortlist-1: 34/98 batches processed, 126.9s elapsed
00:31:20 INFO  collimator.features: trigram prevalence benign-shortlist-1: 42/98 batches processed, 162.1s elapsed
00:31:52 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50/98 batches processed, 194.7s elapsed
00:32:25 INFO  collimator.features: trigram prevalence benign-shortlist-1: 61/98 batches processed, 227.0s elapsed
00:32:58 INFO  collimator.features: trigram prevalence benign-shortlist-1: 72/98 batches processed, 260.7s elapsed
00:33:29 INFO  collimator.features: trigram prevalence benign-shortlist-1: 81/98 batches processed, 291.7s elapsed
00:34:03 INFO  collimator.features: trigram prevalence benign-shortlist-1: 90/98 batches processed, 325.8s elapsed
00:34:34 INFO  collimator.features: trigram prevalence benign-shortlist-1: 98/98 batches processed, 356.2s elapsed
00:34:34 INFO  collimator.vocabulary: vocab ranged merge: 12 shards through 16 writers in 356s, appended in 0s
00:34:34 INFO  collimator.features: trigram selection complete: 12288 shortlist candidates tested, 500 selected, 2 rounds, exhaustive fallback=False
00:34:34 INFO  collimator.features: extended metrics: 288 keys from 5000 scanned rows (always-keep below threshold: ast_depth_capped)
00:34:34 INFO  collimator.features: crit-category n-grams: 36 unigrams, 154 bigrams, 500 trigrams from 5000 scanned rows
00:34:35 INFO  collimator.features: ATT&CK/MBC n-grams: 500/500 atk bi/tri, 500/500 mbc bi/tri from 5000 scanned rows
00:34:35 INFO  collimator.features: feature vocabulary: 23311 columns (no fixed name filter)
00:34:35 INFO  collimator.features: vocab: 866 paths, 148 filetypes, 2490 elements, 5000 bigrams, 0 ghosts, 288 ext_metrics -> 23311 features
00:34:35 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=56 GB after reserve=48 GB, per_worker=2.0 GB)
00:34:35 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
00:52:37 INFO  collimator.features: ruleword: 644530 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:37 INFO  collimator.features: fullword: 649738 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:40 INFO  collimator.features: contextword: 8219084 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:40 INFO  collimator.features: saved feature spec: 53311 features to out/cache/experiment/azoth/vocabulary_e56f14b9cb9911a42ad7d366646b03fcd93ea3ec4d25e2330123eec491ffc0fe/feature_spec.tmp
00:52:41 INFO  collimator.experiment: pass 2: extracting all features (worker-local DB fetching)
00:52:41 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=59 GB after reserve=48 GB, per_worker=2.0 GB)
00:52:41 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=59 GB after reserve=48 GB, per_worker=2.0 GB)
00:52:41 INFO  collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
make[2]: *** [Makefile:2220: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-54-20_20261205T045420-confirm-4b39a9c4966981f9_try_full_rule_keywords_true_replay_confirm_seedsearch_3.log

## Gates

- **Confirm** (different seed, original profile): **FAIL** — experiment failed: timed out after 1h30m0s (timeout(1) exit 124)
--- experiment log tail ---
...(truncated)...
12 shards through 16 writers in 343s, appended in 0s
00:28:37 INFO  collimator.features: trigram shortlist: round 2, 8192 candidates, 13/500 accepted so far
00:28:38 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50000 benign rows, 0/98 batches resumed
00:28:38 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=60 GB after reserve=48 GB, per_worker=2.0 GB)
00:28:38 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
00:29:09 INFO  collimator.features: trigram prevalence benign-shortlist-1: 8/98 batches processed, 30.9s elapsed
00:29:39 INFO  collimator.features: trigram prevalence benign-shortlist-1: 18/98 batches processed, 61.7s elapsed
00:30:11 INFO  collimator.features: trigram prevalence benign-shortlist-1: 27/98 batches processed, 93.5s elapsed
00:30:45 INFO  collimator.features: trigram prevalence benign-shortlist-1: 34/98 batches processed, 126.9s elapsed
00:31:20 INFO  collimator.features: trigram prevalence benign-shortlist-1: 42/98 batches processed, 162.1s elapsed
00:31:52 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50/98 batches processed, 194.7s elapsed
00:32:25 INFO  collimator.features: trigram prevalence benign-shortlist-1: 61/98 batches processed, 227.0s elapsed
00:32:58 INFO  collimator.features: trigram prevalence benign-shortlist-1: 72/98 batches processed, 260.7s elapsed
00:33:29 INFO  collimator.features: trigram prevalence benign-shortlist-1: 81/98 batches processed, 291.7s elapsed
00:34:03 INFO  collimator.features: trigram prevalence benign-shortlist-1: 90/98 batches processed, 325.8s elapsed
00:34:34 INFO  collimator.features: trigram prevalence benign-shortlist-1: 98/98 batches processed, 356.2s elapsed
00:34:34 INFO  collimator.vocabulary: vocab ranged merge: 12 shards through 16 writers in 356s, appended in 0s
00:34:34 INFO  collimator.features: trigram selection complete: 12288 shortlist candidates tested, 500 selected, 2 rounds, exhaustive fallback=False
00:34:34 INFO  collimator.features: extended metrics: 288 keys from 5000 scanned rows (always-keep below threshold: ast_depth_capped)
00:34:34 INFO  collimator.features: crit-category n-grams: 36 unigrams, 154 bigrams, 500 trigrams from 5000 scanned rows
00:34:35 INFO  collimator.features: ATT&CK/MBC n-grams: 500/500 atk bi/tri, 500/500 mbc bi/tri from 5000 scanned rows
00:34:35 INFO  collimator.features: feature vocabulary: 23311 columns (no fixed name filter)
00:34:35 INFO  collimator.features: vocab: 866 paths, 148 filetypes, 2490 elements, 5000 bigrams, 0 ghosts, 288 ext_metrics -> 23311 features
00:34:35 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=56 GB after reserve=48 GB, per_worker=2.0 GB)
00:34:35 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
00:52:37 INFO  collimator.features: ruleword: 644530 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:37 INFO  collimator.features: fullword: 649738 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:40 INFO  collimator.features: contextword: 8219084 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:40 INFO  collimator.features: saved feature spec: 53311 features to out/cache/experiment/azoth/vocabulary_e56f14b9cb9911a42ad7d366646b03fcd93ea3ec4d25e2330123eec491ffc0fe/feature_spec.tmp
00:52:41 INFO  collimator.experiment: pass 2: extracting all features (worker-local DB fetching)
00:52:41 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=59 GB after reserve=48 GB, per_worker=2.0 GB)
00:52:41 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=59 GB after reserve=48 GB, per_worker=2.0 GB)
00:52:41 INFO  collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
make[2]: *** [Makefile:2220: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-54-20_20261205T045420-confirm-4b39a9c4966981f9_try_full_rule_keywords_true_replay_confirm_seedsearch_3.log
- **Full-train**: not run (confirm gate failed)

## Metrics

| | original (screen) | confirm (seed=43) | full-train (samples=600000) |
|---|---|---|---|
| key | `4b39a9c4966981f9` | `` | `—` |
| PR AUC | 0.9743 | — | — |
| ROC AUC | 0.9966 | — | — |
| F1 | 0.7971 | — | — |

## Disposition

This spec did not survive the promotion ladder.

confirm did not hold: experiment failed: timed out after 1h30m0s (timeout(1) exit 124)
--- experiment log tail ---
...(truncated)...
12 shards through 16 writers in 343s, appended in 0s
00:28:37 INFO  collimator.features: trigram shortlist: round 2, 8192 candidates, 13/500 accepted so far
00:28:38 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50000 benign rows, 0/98 batches resumed
00:28:38 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=60 GB after reserve=48 GB, per_worker=2.0 GB)
00:28:38 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
00:29:09 INFO  collimator.features: trigram prevalence benign-shortlist-1: 8/98 batches processed, 30.9s elapsed
00:29:39 INFO  collimator.features: trigram prevalence benign-shortlist-1: 18/98 batches processed, 61.7s elapsed
00:30:11 INFO  collimator.features: trigram prevalence benign-shortlist-1: 27/98 batches processed, 93.5s elapsed
00:30:45 INFO  collimator.features: trigram prevalence benign-shortlist-1: 34/98 batches processed, 126.9s elapsed
00:31:20 INFO  collimator.features: trigram prevalence benign-shortlist-1: 42/98 batches processed, 162.1s elapsed
00:31:52 INFO  collimator.features: trigram prevalence benign-shortlist-1: 50/98 batches processed, 194.7s elapsed
00:32:25 INFO  collimator.features: trigram prevalence benign-shortlist-1: 61/98 batches processed, 227.0s elapsed
00:32:58 INFO  collimator.features: trigram prevalence benign-shortlist-1: 72/98 batches processed, 260.7s elapsed
00:33:29 INFO  collimator.features: trigram prevalence benign-shortlist-1: 81/98 batches processed, 291.7s elapsed
00:34:03 INFO  collimator.features: trigram prevalence benign-shortlist-1: 90/98 batches processed, 325.8s elapsed
00:34:34 INFO  collimator.features: trigram prevalence benign-shortlist-1: 98/98 batches processed, 356.2s elapsed
00:34:34 INFO  collimator.vocabulary: vocab ranged merge: 12 shards through 16 writers in 356s, appended in 0s
00:34:34 INFO  collimator.features: trigram selection complete: 12288 shortlist candidates tested, 500 selected, 2 rounds, exhaustive fallback=False
00:34:34 INFO  collimator.features: extended metrics: 288 keys from 5000 scanned rows (always-keep below threshold: ast_depth_capped)
00:34:34 INFO  collimator.features: crit-category n-grams: 36 unigrams, 154 bigrams, 500 trigrams from 5000 scanned rows
00:34:35 INFO  collimator.features: ATT&CK/MBC n-grams: 500/500 atk bi/tri, 500/500 mbc bi/tri from 5000 scanned rows
00:34:35 INFO  collimator.features: feature vocabulary: 23311 columns (no fixed name filter)
00:34:35 INFO  collimator.features: vocab: 866 paths, 148 filetypes, 2490 elements, 5000 bigrams, 0 ghosts, 288 ext_metrics -> 23311 features
00:34:35 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=56 GB after reserve=48 GB, per_worker=2.0 GB)
00:34:35 INFO  collimator.features: worker budget: initial -> 2/2 workers; rechecking every 10s (0 running, 2.00 GiB per worker)
00:52:37 INFO  collimator.features: ruleword: 644530 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:37 INFO  collimator.features: fullword: 649738 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:40 INFO  collimator.features: contextword: 8219084 distinct words, 10000 selected (document frequency >= 5, cap 10000)
00:52:40 INFO  collimator.features: saved feature spec: 53311 features to out/cache/experiment/azoth/vocabulary_e56f14b9cb9911a42ad7d366646b03fcd93ea3ec4d25e2330123eec491ffc0fe/feature_spec.tmp
00:52:41 INFO  collimator.experiment: pass 2: extracting all features (worker-local DB fetching)
00:52:41 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=59 GB after reserve=48 GB, per_worker=2.0 GB)
00:52:41 INFO  collimator.features: mem-aware workers: 2 workers fit (headroom=59 GB after reserve=48 GB, per_worker=2.0 GB)
00:52:41 INFO  collimator.features: extraction worker budget: initial -> 2/2; preserving row order (0 running, 2.00 GiB per worker)
make[2]: *** [Makefile:2220: experiment] Terminated
--- end log tail ---
full log: /home/t/src/collimator/out/autocollie/runs/2026-12-05T04-54-20_20261205T045420-confirm-4b39a9c4966981f9_try_full_rule_keywords_true_replay_confirm_seedsearch_3.log
