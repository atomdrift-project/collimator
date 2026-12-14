# Recall at the shared population budget

The 2026-12-13 reference bundle selected 1,250 false positives per 100 million benign files. This is a population budget. A small filetype can spend more than 1,250 per 100 million of its **own** benign files. The observed rate on a test sample can also differ from the calibrated population estimate.

## Nightly calibration

`make azoth-policies`, validation and nightly all use `AZOTH_LEVEL_LADDER`. The variable `AZOTH_RECALL_BLENDS` lists the requested filetypes and their development recall targets. By default the release uses ordinary filetype offsets. The extra candidate is written beside the held-out cache in `out/level_ladder/recall-comparison`. Validation and nightly write its locked-test results to `global_policy_metrics.json` in that directory. The comparison cannot select the release policy.

Pass `AZOTH_RECALL_BLENDS=` to skip the comparison or `AZOTH_RECALL_COMPARISON_DIR=` to build with blends as the primary policy under the existing release checks. The training configurations and labels are independent of these switches.

1. Fit the ordinary grid and its cross-fitted filetype offsets. Keep these as a fallback.
2. For each requested filetype, check that the development row IDs and labels match the held-out roster. In each of eight interleaved SHA folds, use only the other seven folds to fit the decision. The final decision uses all development rows. Training uses buckets 64–255, development uses 32–63 and test uses 0–31.
3. Search all 66 nonnegative mixtures of the three route logits in steps of 0.1, including single models. Clip each input as Scan does. For a target recall, take the score of the last positive needed to reach it. Count ties as hits. Minimize the weighted sum of log false-positive counts plus one at five nearby recall points. The neighboring cuts reduce sensitivity to one example.
4. Reject fits that would cost over 220 false positives per 100 million **population** files at the target cut. A missing route, too little support or an unaffordable fit leaves the ordinary decisions in place for that fit. This limit applies to the fitting sample at the anchor. The shared curve still charges all held-out false positives.
5. Write the two base decisions using Scan's existing logit blend format. Scaling weights and the cut together preserves the anchor and controls how fast recall changes as the shared cut moves. The sweep uses a looser cut. The entry phase ends a little earlier to keep the sweep available to other formats. Both the grid and continuous curve use the same bases.
6. Select the default with the existing pooled recall and collapse rules. Check `level_ladder.json` for `default_level`, `recall_blends`, `recall_at_default` and the population rate on the selected rung. The anchors are tuning parameters. Only the measured recalls at the selected level answer whether a release clears 70%.

The raw `--held-out` cache precedes offsets and blends. The `--save-held-out` output includes only the adjustments applied to the primary policy for cohort analysis and triage. A missing triage cache is rebuilt by replaying the saved offsets and refitting the specified blends. Positive quantiles set blend cuts, so the benign cut-setter heuristic is skipped for those decisions.

## Locked evaluation

This candidate passed the eight recall targets at the **configured** default and failed publication. On 6,955,436 benign test files, the count rose from 107 to 237. The observed rate rose from 1,538 to 3,407 per 100 million and the regression check allowed at most 128 false alarms. Pooled recall fell from 84.32% to 83.83% across 395,214 positives. C# fell from 57.42% to 44.78% and plain text from 30.06% to 14.95%. The release policy therefore keeps the ordinary ladder. No deployment or gate override was performed.

| Filetype | Previous test | Cross-fitted dev | Candidate test | Caught / positive | False positives |
| --- | ---: | ---: | ---: | ---: | ---: |
| Go | 7.06% | 79.14% | 73.32% | 426 / 581 | 0 |
| Rust | 17.33% | 77.53% | 86.67% | 65 / 75 | 71 |
| Python | 33.03% | 74.39% | 73.00% | 1,125 / 1,541 | 28 |
| C | 41.57% | 79.46% | 81.34% | 1,534 / 1,886 | 44 |
| whl | 42.31% | 74.83% | 74.25% | 444 / 598 | 7 |
| go_module | 51.58% | 78.63% | 74.74% | 213 / 285 | 9 |
| JavaScript | 50.79% | 80.55% | 79.93% | 14,123 / 17,669 | 13 |
| npm | 59.66% | 76.43% | 76.95% | 2,974 / 3,865 | 12 |

The experiment rescored Go, Python and C using three newly trained members each. It kept the other route scores and the previous ordinary fold decisions fixed. It replayed the nightly ladder command in isolation, refitted the offsets and compared the resulting served curve using the repository's locked test tools. The development estimate was 1,248 per 100 million at L1250. The deployment check compared the same number of test rows for each model. The next full nightly rebuild will also regenerate the other routes and fold decisions, so its results can differ.

On matched development matrices, the old and new specialists alone needed 17 and 4 false positives for 70% recall on Go, 27 and 1 on Python, and 28 and 1 on C. Fresh extraction was important because reports changed after the original build. The comparison uses the original frozen labels and row IDs.

A post-evaluation source audit found that 145 false alarms among the eight target types came from the previously reviewed `good/mislabeled-bad` collection. Rust alone had 66 false alarms in that collection. The live catalog had 178 good Rust files in that collection in test, 64 in development and 32 in training. This imbalance limits how well development predicts false positives. All the original test rows and labels remain in the metrics. No model was selected using this audit.

The local experiment outputs are in `out/experiments/recall70/integrated`, including `level_ladder.json`, `global_policy_metrics.json` and `route_policy_eval_oof.json`. The regression output is in `out/experiments/recall70/regression2.log`. This is an isolated evaluation directory and lacks a deployable set of models.

## Data review

The 472 Hopper corrections were training-only. The samples were ordinary dependencies or parser fixtures harvested with a hostile parent project. The endpoint verdict applies to each file individually. The local review ledger is `out/experiments/recall70/label-audit.tsv`.

| Filetype | Files moved to good | Evidence |
| --- | ---: | --- |
| Go | 95 | 23 individually reviewed helpers and parser fixtures, 54 Kerberos library files matched after import-prefix normalization, 18 byte-identical SDK files |
| Python | 194 | CPython 3.13.0a5 library and test sources matched allowing line endings |
| C | 183 | bit7z 3.1.5 and its pinned 7-Zip SDK matched allowing line endings |

The vocabulary pins under `model-vocabularies/filetypes` travel with the per-route training settings. Their SHA-256 digests are checked at load time. C uses an expanded vocabulary built on training rows. The training run used snapshot maximum ID 12032830644. That ID bounds membership while Hopper can continue updating reports.

## Follow-up at 90% recall

The requested operating point remains L1250. A nightly comparison now records `dev_grid_minimum_at_90` in its `level_ladder.json`. This is a diagnostic. It never selects a cut or a model. For each requested filetype, the calculation finds the least costly way to catch at least 90% of development positives on the 66-point blend grid. It includes ties and charges missing positive scores against recall. The population contribution is the number of false positives divided by the benign count, multiplied by the filetype weight and 100 million. An unmeasurable filetype leaves the total null.

This calculation fits and measures on the same development rows. It gives each filetype its own cut and ignores all other filetypes. The raw sum is optimistic and uses no fold-size adjustment or tail fit. Only the ladder measures recall at the actual operating point. Replaying the frozen comparison above gave 4,677.1 false positives per 100 million for those eight types. The release and comparison curve identities both matched the replay before the diagnostic was added.

### Training data

Hopper confirmed 992 additional corrections to benign. Each row had a verified digest in training buckets 64–255 and a clean static scan. The ledger is `out/experiments/recall90/label-audit.tsv`. No development or test verdicts changed.

| Filetype | Count | Evidence for the individual file |
| --- | ---: | --- |
| Go | 71 | Matches a checksum-verified dependency at the vendored version |
| Rust | 40 | Parser, interpreter and language unit tests with local fixtures |
| Python | 15 | Additional CPython 3.13.0a5 regression tests |
| C | 866 | 706 single configuration directives, 64 Windows SDK declarations, 72 Microsoft STL headers and 24 libssh headers |

A separate read-only digest check found 113 development positives containing just one such C configuration directive. At a cut allowing ten benign hits, the earlier specialist flagged all 113 and the first retrained specialist flagged none. The frozen metric penalizes these decisions. We retain the original denominator throughout.

### Experiment design

The first four pilots used training positives, a sample of benign files and hard negatives selected with training out-of-fold scores. The trials varied tree depth, regularization, class weighting, keyword and symbol coverage, and the weight given to reviewed benign examples. Feature selection used only the training rows. The package trials used the current specialist vocabularies with refreshed reports. The wheel and Go module fits used all available training rows from the saved roster. JavaScript and npm used all positives and a subsample of negatives that included high-scoring benign examples. All comparisons used complete frozen development rosters.

The specialist choice minimized a weighted sum of log false-positive counts plus one at 78%, 82%, 86%, 88%, 90% and 92% recall. The respective weights were 0.3, 0.4, 0.7, 1, 2 and 1. The wheel column uses the four exported models described below. The grid and calibration results here are for development pilots. They include model selection on development, even though the policy cuts themselves were cross-fitted. Only the wheel recipe from this round entered the nightly training configuration.

| Filetype | Earlier grid FP at 90% | New grid FP at 90% | New cost per 100M | Cross-fitted comparison recall at L1250 |
| --- | ---: | ---: | ---: | ---: |
| Go | 16 | 10 | 159.7 | 79.86% |
| Rust | 32 | 22 | 324.8 | 78.65% |
| Python | 26 | 16 | 395.7 | 75.26% |
| C | 24 | 30 | 286.9 | 79.74% |
| whl | 47 | 19 | 569.6 | 75.17% |
| go_module | 27 | 23 | 581.5 | 78.24% |
| JavaScript | 27 | 18 | 258.5 | 80.96% |
| npm | 65 | 40 | 367.6 | 77.16% |

The last column replays the comparison's normal anchors and cap on the selected pilots with all other filetype margins fixed. It measured 1,240.8 false positives per 100 million and 85.66% pooled recall. These numbers do not predict a fresh release. A separate stress test set every anchor to 90% and removed the individual fit cap in scratch space. The shared L1250 cut then brought pooled recall down to 56.42%, and none of the eight reached 90%.

At 90% the raw grid total fell from 4,677.1 to 2,944.2 per 100 million. Even dev-selected independent cuts would spend 1,234.9 at 84% and 1,323.7 at 85% on the eight types alone. A stronger diagnostic allowed every monotone decision on the three selected route scores. A benign row scoring at least as high as a detected positive on every input must also be flagged. For each type an integer program minimized the number of distinct benign rows required to cover the necessary positives under these implications. The optimal counts, in table order, were 3, 10, 10, 17, 16, 5, 2 and 24. They cost about 1,461 per 100 million before any allowance for other formats. This bound applies only to these scores and frozen labels. New features, new models or independently reviewed data can change it.

### Wheel verification

The wheel control and candidate used identical 99,577-row training matrices, the standard 12% internal holdout, seeds 43–46 and the same 28,818 features. Both ensembles were exported to ONNX and evaluated on all 604 hostile and 15,747 benign development wheels. At zero false positives the candidate improved from 51.16% to 58.77%. At 85% recall the count rose from 11 to 12, and at 90% it fell from 22 to 19. The earlier frozen ensemble required 47, so a fresh control accounts for most of the gain.

The next nightly uses the candidate settings in `model-configs/filetypes/whl.json` and the matching SHA-256-pinned vocabulary. The comparison still uses the ordinary L1250 budget and the same 75% wheel calibration anchor. Locked comparison decisions were fitted separately for control and candidate before scoring the untouched 598 hostile and 15,784 benign test wheels. The control caught 439 with five false positives. The candidate caught 443 with six. An isolated threshold fitted to 90% development recall produced 533 detections with 31 false positives for the control and 525 with 30 for the candidate. That threshold is diagnostic only. No release was published.

Local outputs under `out/experiments/recall90` include `standard.log`, `final.log`, `limit.log`, `control.log`, `tuned.log`, `test-whl.json`, the per-type score arrays and the two ensemble exports. The original frozen comparison was replayed in `pair` and `recall-comparison`.
