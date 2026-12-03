# Text group L25 experiments

## December 3, 2026

Lowering the minimum training score for malware from 4 to 0 improved full-group dev recall from the deployed model's 2.95% to 11.15% at one false positive each. The opening round used four of 15 fits. No candidate has reached the 80% target or advanced to promotion.

### Four small fits

The screen used the deployed training recipe with a single seed (42), a 180-tree cap, and up to 12,000 rows each for train and dev. Each recipe used the canonical text training pool, which includes rows Hopper historically labeled INI or TOML. The cutoff-4 fits saw 626 labeled malware and 6,000 benign training rows. The cutoff-0 fit saw 6,000 of each. The cutoff governs which labeled samples enter training. All four artifacts and the deployed ensemble were subsequently scored together on the same 1,256 malware and 6,000 benign dev samples. L25 allowed one FP. The table reports measured recall at that allowance.

| Recipe | Experiment key | TP | FP | Recall |
|---|---|---:|---:|---:|
| Deployed ensemble | Incumbent | 113 | 1 | 9.00% |
| Small-fit control, cutoff 4 | `7423906b435f9061` | 100 | 0 | 7.96% |
| Pooled rule and description keywords, cutoff 4 | `de9baa4b95029ae7` | 51 | 0 | 4.06% |
| Context keywords, cutoff 4 | `05418650f88ddac2` | 104 | 1 | 8.28% |
| Control with malware cutoff 0 | `f64c374e2663be17` | 440 | 1 | 35.03% |

Context selected 5,000 keywords from 5,734 eligible candidates using balanced mutual information. Its four additional detections over the control came with one additional FP. Pooled keywords lost 49 detections. Training coverage offered a larger gain than either vocabulary change on this screen. [Keyed experiment records and artifacts](../../out/experiments/azoth/runs/) · [Paired dev reports](../../out/experiments/l25-campaign-20261203/text/)

### Full-group dev rescore

We rescored the frozen cutoff-0 and deployed artifacts at Hopper max ID `11524279851`, across all eligible dev rows for the deployed group's three filetypes (text, INI and TOML). This covered 74,919 benign and 1,256 malware samples, including the screen cohort. This comparison measures the effect of a much larger benign population. Independent malware confirmation remains open.

| Artifact | TP at full-dev L25 | FP | Recall | TP at fixed screen threshold | FP at fixed screen threshold |
|---|---:|---:|---:|---:|---:|
| Deployed | 37 | 1 | 2.95% | 113 | 20 |
| Malware cutoff 0 | 140 | 1 | 11.15% | 440 | 20 |

At zero FPs the cutoff-0 model caught 127 malware samples and the deployed model caught 36. The broader dev revision is `88049153035bec6c5def833834e191e64e5af5db65701e1f432c0092c22398b9`. Both artifacts used the same rows and revision within each comparison. Autocollie's keyed records preserve the original fit metrics and the subsequent dev evaluations. [Cutoff-0 full dev](../../out/experiments/l25-campaign-20261203/text/cutoff0-broad.json) · [Deployed full dev](../../out/experiments/l25-campaign-20261203/text/deployed-broad.json)

For the next fit, compare cutoff 0 with and without a small hard-negative training fraction. Check that the gain survives on later samples and on families withheld from training. Draw mining candidates only from training. The small-screen FP tail understated the false positives for both artifacts, so retain the full benign dev rescore. No samples were relabeled.

### Hard-negative comparison

The next two fits tested cutoff 0 with and without upweighting the hardest 10% of benign training rows by 5×. Ingestion changed some report revisions between fits. The cached training matrices and labels still matched exactly, and both used the same feature spec. The table uses a single refreshed full-dev evaluation revision for every exported artifact.

| Recipe | Experiment key | TP | FP | L25 recall |
|---|---|---:|---:|---:|
| Deployed ensemble | Incumbent | 37 | 1 | 2.95% |
| Earlier cutoff-0 fit | `f64c374e2663be17` | 140 | 1 | 11.15% |
| Refreshed cutoff-0 control | `036c9ce51d8d9ea0` | 117 | 0 | 9.32% |
| Cutoff 0 with hard negatives | `a168d79e531fe939` | 0 | 0 | 0.00% |

Drop this hard-negative profile. The control's gain over deployed survives a second fit, with some sensitivity to the training sample. The next comparison increases training coverage to all eligible rows with cutoff 0 and retains the existing feature recipe. Six fits completed. An initial full-cohort attempt stopped in the metadata pass before fitting and restarted after that pass was simplified. The first post-cutoff interval contained zero eligible text test rows. [Round-two reports](../../out/experiments/l25-campaign-20261203/text/round2/) · [Forward cohort counts](../../out/experiments/l25-campaign-20261203/text/forward-test-cohort.json)

### Full training coverage

The first full-training recipe, `c8ac16fc80bdcb5a`, fit 7,452 malware and 450,383 benign rows at cutoff 0. At the full-dev L25 allowance, it found **410 of 1,256** malware samples (32.64%) with one FP. The deployed ensemble found 37 of 1,256 (2.95%) with one FP on the same 74,919 benign samples. At zero FPs the new fit found 304. The small dev estimate was 58.92%. The full-training control was the seventh fit. [Full-training reports](../../out/experiments/l25-campaign-20261203/text/full-train/)

### Context and full text metrics

With full training and cutoff 0, context keywords selected by balanced mutual information added 41 dev detections. Full text metrics added 30. Both improved zero-FP recall as well. All models in the table share 1,256 malware and 74,918 benign dev rows with one FP allowed.

| Recipe | Experiment key | TP | FP | L25 recall | TP at zero FPs |
|---|---|---:|---:|---:|---:|
| Deployed ensemble | Incumbent | 37 | 1 | 2.95% | 36 |
| Cutoff 0, full training | `c8ac16fc80bdcb5a` | 410 | 1 | 32.64% | 304 |
| Control plus full text metrics | `550690aa2ab4e9cd` | 440 | 1 | 35.03% | 352 |
| Control plus context keywords | `8d2bd57cca3cb95b` | 451 | 1 | 35.91% | 385 |

Nine fits completed. The tenth fit added full text metrics to the context recipe. The context fit selected 5,000 of 96,681 eligible tokens using only fitting rows. [Paired dev reports](../../out/experiments/l25-campaign-20261203/text/full-features/)

The combined recipe (`01bd087a89e7eb02`) caught 435 malware with one FP, against 451 at one FP for context alone on the same full dev rows. The context-only recipe remains the leader. The next fit changes trait depth from 3 to 4 and keeps the context settings fixed. Ten fits completed. [Combined recipe comparison](../../out/experiments/l25-campaign-20261203/text/combined-features/)

Depth 4 added 29 detections with the same FP count as depth 3, reaching **480 of 1,256** (38.22%) with one FP in the paired full-dev comparison. Eleven fits completed. The next run is a chronological replay with three seeds trained at the November 14 cutoff. The reservation contains 75 later malware and 2,069 benign test samples. A subset requiring known names absent from earlier training yielded zero samples, so this replay measures later ingestion rather than family novelty. [Depth comparison](../../out/experiments/l25-campaign-20261203/text/context-depth4/) · [Chronological reservation](../../out/experiments/l25-campaign-20261203/text/temporal-reservation.json)

### Chronological replay

The twelfth fit (`592eb195efd9d974`) trained a three-seed ensemble of the depth-4 context recipe at the November 14 cutoff. Thresholds for both artifacts were selected on the earlier dev rows and frozen before the later assessment. The candidate caught **four of 75** malware (5.33%) and the deployed artifact caught **one of 75** (1.33%). Both produced zero FPs across 2,069 benign samples. The reserved row IDs and class counts held. Some evaluation inputs changed between reservation and scoring, so both models used the same refreshed assessment revision. The small gain and low absolute recall leave the text model in research. [Threshold lock](../../out/experiments/l25-campaign-20261203/text/temporal-confirm/threshold-lock.json) · [Later assessment](../../out/experiments/l25-campaign-20261203/text/temporal-confirm/assessment.json)

A capture audit found 1,248 malware and 13,859 benign samples with standalone reports, and eight malware and 61,058 benign samples seen as archive members. On the shared dev revision, the depth-4 model caught 480 of the standalone malware and zero members. Its one FP had a standalone report. At the threshold needed to catch 80% overall, that model admits 62 dev FPs. The sparse hard-negative trial uses 0.25% of the training benign rows and the best saved feature layout. The earlier 10% trial used a different, smaller recipe. [Capture audit](../../out/experiments/l25-campaign-20261203/text/capture_replay/capture-breakdown.json)

The thirteenth fit `ff47cbdf31af28e9` reused the depth-4 vocabulary and applied a 5× weight to the hardest 0.25% of benign training examples. It caught 378 of 1,256 dev malware (30.10%) at one FP on the full 74,917-benign cohort, down from 480 for the earlier depth-4 fit at the same allowance. The sparse trial had reached 81.85% in its 6,000-benign screen. The full-dev result is recorded in autocollie research history. [Sparse trial reports](../../out/experiments/l25-campaign-20261203/text/sparse-hnm/)

Two high-scoring benign files were fetched from Hopper and verified against their stored SHA-256 hashes. The Godot zlib license matched the vendored upstream text apart from the copyright year. The Capture One resource consisted of 16 Swedish localization entries. Offline Atomscan classified both as benign. Their dev labels were retained. [Static review](../../out/experiments/l25-campaign-20261203/text/benign-review/file-evidence.json) · [Godot's vendored license](https://raw.githubusercontent.com/godotengine/godot/master/thirdparty/zlib/LICENSE)

One low-scoring dev sample labeled `bad` was byte-identical to the documentation index from libbpf v0.5.0. Its standalone Atomscan verdict was benign. Hopper's dry run scoped the correction to that SHA, and the subsequent move to `good` was verified on the scoring replica. The older reports retain their original labels and revisions. [Verified label correction](../../out/experiments/l25-campaign-20261203/text/bad-label-review/verified-relabel.json) · [libbpf v0.5.0 index](https://raw.githubusercontent.com/libbpf/libbpf/v0.5.0/docs/index.rst)

The post-correction replay kept the relabeled index in dev. A different benign file had changed type to Markdown and left the text cohort. The three models had the same TP and FP counts before and after the refresh. The depth-4 lead now reads 480 of 1,255 at one FP, reflecting the smaller malware denominator. This replay used zero fits. [Before and after tally](../../out/experiments/l25-campaign-20261203/text/post_doc_relabel/before-after.json)

Four fixed combinations paired the depth-4 lead with the sparse hard-negative artifact, and four paired it with the published model. The best tied the depth-4 lead at 480 detections and one FP. The log-odds mean of the two research artifacts caught 473 at one FP. These score-only comparisons used no fits. [Fixed score comparisons](../../out/experiments/l25-campaign-20261203/text/post_doc_relabel/fixed-score-combinations.json)

The preselected three-seed ensemble `592eb195efd9d974` retained its standalone gain in the corrected chronological replay, with four detections versus one at zero FPs. The reservation had the same IDs and refreshed labels of 74 malware and 2,070 benign files. With both primary-only routed policies fitted on the original early dev IDs, replacing the text group caught 21 malware versus 22 for the recalibrated incumbent. The published routed policy with its retained text component caught 25. All three stayed at zero FPs. The candidate remains in research. [Frozen policies](../../out/experiments/l25-campaign-20261203/text/routed-temporal-replay/policy-lock.json) · [Paired assessment](../../out/experiments/l25-campaign-20261203/text/routed-temporal-replay/assessment.json)

The full-coverage depth-4 candidate `40f7d7c40fb963a6` passed Scan parity on 18 reports with a maximum probability error of 8.94 × 10⁻⁸. On a separate replay of archived SHA-test IDs with current reports and dev-locked cuts, it caught 499 of 1,284 malware at the standalone L25 cutoff, with two FPs among 68,121 benign files. The incumbent group caught 18 with zero FPs. The candidate raised primary-only routed detections from 464 to 568, with two FPs against one for the recalibrated incumbent and an allowance of one. The candidate remains in research. This assessment used zero fits. [Frozen policies](../../out/experiments/l25-campaign-20261203/text/current-primary-locked-routing/policy-lock.json) · [Matched results](../../out/experiments/l25-campaign-20261203/text/current-primary-locked-routing/result.json) · [Scan parity](../../out/experiments/l25-campaign-20261203/text/current-primary-locked-routing/scan-parity.log)

The extra locked-test FP fired first at L1 on the candidate group threshold alone. Hopper provided a hash-verified 133-byte Python dependency list. Static review and offline Atomscan supported its existing `good` label. Its test verdict remains separate from tuning. A separate score-agreement screen used dev data only and fitted its policies on the older half. On newer dev, the guarded candidate caught 198 of 429 malware, versus 202 for the equally guarded incumbent. Each flagged one of 34,153 benign files. This screen used zero model fits. [Decision attribution](../../out/experiments/l25-campaign-20261203/text/current-primary-locked-routing/false-positive-attribution.json) · [Label review](../../out/experiments/l25-campaign-20261203/text/current-primary-locked-routing/label-review/verdicts.json) · [Dev agreement screen](../../out/experiments/l25-campaign-20261203/text/current-primary-locked-routing/primary-agreement-dev.json)
