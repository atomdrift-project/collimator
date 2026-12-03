# npm and wheel development toward 90% recall at L25

The target is at least 90% recall for each production package route at its cumulative L25 false-positive allowance. Keep older published test results and the reserved later test intact. The earlier 15-trial campaign is archived separately. The current work uses additional development experiments under the new goal. [Earlier package campaign](AZOTH-PACKAGES-L25-PLAN.md)

## December 3 baseline and label revision check

The deployed bundle is `952b2c49`. Its published L25 test recall was 2,510/4,055 for npm and 343/654 for wheels. It produced one npm false positive and two wheel false positives, against an allowance of one per route.

A read-only audit kept every captured development decision fixed and applied the current Hopper labels to the same package IDs. The audit included both classes. npm had 12 old malicious labels changed to benign, six benign changed to malicious, and two benign changed to dual-use. Wheels had one change in each direction. The table uses the originally published score-table decisions for both label snapshots. Current scan results and new arrivals were outside this check. [Label audit](../out/experiments/package-l25-90-20261203/label-revision-audit.json)

| Route | Archived dev TP / malware | Archived FP | Current-label dev TP / malware | Current-label FP |
|---|---:|---:|---:|---:|
| npm | 2,532 / 4,131 | 1 | 2,533 / 4,125 | 0 |
| whl | 360 / 655 | 1 | 359 / 655 | 2 |

The current-label wheel FPs start at L0 and L1. The L0 decision came from the wheel specialist alone. The L1 package was flagged by both general and wheel models. Replacing L25 alone cannot recover the shared FP allowance.

## Current experiments

| Experiment | npm | whl |
|---|---|---|
| Scanner-native sparse hard negatives | Warm start from `2b34a424e8c7c778`, cutoff zero, two percent hard negatives at 12× weight | Warm start from `73eba0b167b046fa`, malware cutoff two, three percent hard negatives at 10× weight |
| Nonlinear route-score classifier | 2,220/4,131 at zero FP, versus 2,532/4,131 and one FP deployed | 102/655 at zero FP, versus 360/655 and one FP deployed |
| Joint OR cutoffs with revised labels | 505/759 at zero FP in grouped development versus 444/759. Full dev 2,791/4,125 with three FPs, above allowance | Full dev tied the incumbent at 359/655 with two FPs, above allowance |
| Evidence reachable through package entry points | npm manifest roots and bounded local imports. The frozen gate admits 1,503 of 1,599 archived dev misses | Wheel package roots, declared entry points, executable path configuration files and bounded local imports. The frozen gate admits 286 of 295 archived dev misses |

The entry-point experiment captures bounded archive content without importing or executing it. The first-stage gate uses a percentile fixed from calibration positives in the historical training partition. It applies to every eligible incumbent dev miss regardless of label. Train on earlier project groups and compare against an outer-report control on identical captured packages. Apply each fixed threshold to all dev packages with incumbent fallback. The gate counts describe eligibility before capture and the second classifier. [Experiment scripts and run records](../out/experiments/package-l25-90-20261203/)

The wheel byte capture supplied usable entry-point evidence for 202 incumbent misses. Keeping all incumbent detections and recovering every one of those 202 would reach only 562/655 (85.80%). Of the 93 remaining misses, 50 have at least one individually scanned Python member, including 16 of 45 packages whose whole archive was unservable. Existing member scores are weak on this subset. At their recorded thresholds, wheel-to-sdist transfer recovered 17 with six FPs and the multiple-instance model recovered one with zero. The next wheel challenger needs to use the member evidence more selectively and correct the lower-level FPs. [Byte coverage](../out/experiments/package-l25-90-20261203/whl/reachable/dev-coverage.json) · [Available member evidence](../out/experiments/package-l25-90-20261203/whl/reachable/missing-member-coverage.json)

The package whose label changed to benign and still fires at L0 contains compressed wrappers in all 16 Python modules. A bounded static inspection found cluster and inference library code underneath. The scanner's decompression-and-execution observation is accurate at the wrapper level. This package illustrates why context inside decoded modules matters. The bench contains only five wheels with this finding on the recorded development representation, so this one case provides insufficient support for a special-case rule.

## Verified development results from this round

A conservative npm threshold recalibration set one cutoff per deployed component using current labels on dev project groups 0–7 and a calibration allowance of zero. The staged scanner policy adds the resulting OR rules at L25. The existing lower levels and component models are retained. It detected **2,585/4,125 (62.67%)** versus **2,533/4,125 (61.41%)**, with zero FPs among 87,878 current-label benign packages on the same frozen scan table. On stored later development scores it detected **26/54** versus **23/54**, with zero FPs among 78 benign packages for both. On original archived labels it had three FPs rather than one. The revised-label comparison therefore needs independent confirmation. A cache-disabled slow scan loaded the isolated candidate bundle and classified a reviewed npm archive as benign. This is a one-package runtime check. [Staged scanner policy and matched results](../out/experiments/package-l25-90-20261203/npm/scanner-stage/paired.json)

The wheel archive-report fallback combined schema-compatible outer and member features, using current labels and upweighting difficult benign training examples. It recovered one package in the 93-package byte-coverage gap with zero FPs within that fallback subset. The replacement policy lost 76 detections and had two FPs on the full current-label cohort. [Report fallback](../out/experiments/package-l25-90-20261203/whl/report-fallback/metrics.json)

| Matched entry-point experiment | Outer report | Entry-point plus outer report |
|---|---:|---:|
| npm, full archived development | 2,587/4,131 at 4 FP | 2,551/4,131 at 2 FP |
| whl, recent training subset on full archived dev | 361/655 at 1 FP | 361/655 at 1 FP |

The npm feature addition reduced false positives at the recorded cutoffs and also reduced recall. The wheel recent-data arm tied its control. [npm feature comparison](../out/experiments/package-l25-90-20261203/npm/reachable/comparison.json) · [Wheel recent-data comparison](../out/experiments/package-l25-90-20261203/whl/reachable/recent-train-comparison.json)

## Cached wheel refits

Out-of-fold predictions on the existing scanner-native training matrix selected 225 hard benign packages and 478 difficult malicious packages for additional weight. The exported weighted model detected 285/663 at one FP on the same dev rows, versus 277/663 for the matched uniform-weight fit and 280/663 for the historical ensemble. On held-out development project buckets 8–9 at their fixed thresholds, the weighted arm detected 40/98 and the control 41/98, each with zero FPs. [Weighting experiment](../out/experiments/package-l25-90-20261203/whl/oof-tail/comparison.json)

Adding the weighted native model to a recalibrated wheel route recovered nine additional detections at one FP on common archived development rows. Applying the current labels to those same decisions gives two FPs for both routes. A fresh calibration with current labels restored the one-FP allowance and reduced detections from the incumbent's 359/654 to 315/654. The cached comparisons match package IDs and labels. They can combine scores from different scan revisions. The two-sample offline scanner check confirmed that the additional native ONNX model loads and runs in the wheel route. [Staged wheel replay](../out/experiments/package-l25-90-20261203/whl/oof-tail/scanner-stage/paired.json) · [Current-label recalibration](../out/experiments/package-l25-90-20261203/whl/oof-tail/routed-live-label-screen.json)

## Wheel specialists for different training patterns

Separating positive training reports into three clusters enabled three scanner-native heads. On 663 dev positives, their combined score policy detected 411 at nine FPs. Calibrating the same native heads and incumbent components against the broader set of current-label benign development projects yielded 362/654 at zero FPs on common cached rows, versus 359/654 at two FPs from the incumbent. The outer held-out project buckets gave 50/98 versus 48/98, both at zero FPs. [Head fit](../out/experiments/package-l25-90-20261203/whl/native-mixture/comparison.json) · [Broader calibration](../out/experiments/package-l25-90-20261203/whl/native-mixture/routed-calibration.json)

A second experimental policy corroborates incumbent flags with the new native heads and retains the conservative route as a recovery path. On those same cached rows it produced **376/654 (57.49%)** at **one FP** with current labels, compared with **359/654 (54.89%)** at two FPs. It gained 35 detections and lost 18. On project buckets 8–9 it gained four and lost two, with zero FPs. On archived labels the same decisions produced two FPs. This conjunction is a research decision layer. The frozen same-snapshot replay verifies whether the gain survives current extraction before any production implementation. [Corroboration screen](../out/experiments/package-l25-90-20261203/whl/native-mixture/corroborated-cached-screen.json)

A new residual wheel head trained against the hardest 35% of positives as identified by out-of-fold scores in the training partition. Its ONNX export joined the conservative mixture without changing the benchmark rows. At the one-FP full-development allowance it detected **389/654 (59.48%)** on current labels, compared with **362/654** at zero FPs for the matched mixture control and **359/654** at two FPs for the incumbent. It added 27 detections to the mixture and one FP. On grouped dev the result increased from 50/98 at zero FPs to 52/98 at one FP. The residual arm still requires a same-snapshot replay. [Residual head comparison](../out/experiments/package-l25-90-20261203/whl/residual-head/comparison.json)

A rule bank built from high-severity behavior conjunctions that had zero benign matches in its training calibration recovered 132 npm and 18 wheel detections on broad archived dev. It also added 19 and 11 FPs respectively. Broad benign calibration remains necessary even for precise-looking behavioral rules. [npm rule screen](../out/experiments/package-l25-90-20261203/npm/clean-rule-recovery/metrics.json) · [Wheel rule screen](../out/experiments/package-l25-90-20261203/whl/clean-rule-recovery/metrics.json)

## npm behavior rules with score corroboration

Using the staged npm components to corroborate high-severity behavior clauses enabled nine additional rules. Their thresholds were set against benign dev projects 0–7. The fixed combination detected **2,654/4,125 (64.34%)** with zero FPs on current labels, adding **69** detections to the staged OR policy and **121** to the incumbent. Project buckets 8–9 had 476/759 detections versus 459/759 staged and 444/759 incumbent, all with zero FPs. Archived labels produce three FPs. On fresh later development reports the rules detected 35/54 and produced four FPs among 78 benign packages. The staged OR policy caught 25/54 and the incumbent caught 22/54, both with zero FPs. The rules exceeded the one-FP allowance. [Behavior and score screen](../out/experiments/package-l25-90-20261203/npm/clean-rule-recovery/corroborated-dev.json) · [Later replay](../out/experiments/package-l25-90-20261203/npm/rules-later-replay/paired.json)

On the completed broader wheel entry-point capture, the raw feature model detected 368/655 at two FPs versus 376/655 at two FPs for its matched outer-report control. The reachability features in this form did not improve the route. [Broad wheel entry comparison](../out/experiments/package-l25-90-20261203/whl/reachable/comparison.json)

## Staged npm hard-negative fit

Experiment `a1cee145abc45ce1` pins the existing scanner vocabulary and upweights the hardest 0.8% of benign training examples by 14×. It exports an ONNX component that adds detections at L25. Its cutoff was calibrated on current-label development project buckets 3–7 and frozen before later replay. The scanner loaded the staged component in a cache-disabled check. [Matched development replay](../out/experiments/package-l25-90-20261203/npm/pinned-sparse-tail/replay.json) · [Stage verification](../out/experiments/package-l25-90-20261203/npm/pinned-sparse-tail/scanner-stage/stage.json)

| Development cohort | Deployed route | Staged route | Benign packages |
|---|---:|---:|---:|
| Broad, current labels and cached component scores | 2,533/4,125 at 0 FP | **2,996/4,125 (72.63%) at 1 FP** | 87,878 |
| Held-out project buckets 8–9, current labels | 444/759 at 0 FP | 531/759 at 0 FP | 14,639 |
| Later arrivals, fresh shared scanner snapshot | 22/54 at 0 FP | **41/54 (75.93%) at 0 FP** | 78 |
| Later arrivals from projects absent from training | 8/12 at 0 FP | 10/12 at 0 FP | 5 |

The broad comparison can combine scores from different scan revisions. On the archived labels the candidate route has five FPs. Independent Hopper revisions identify four of those packages as malicious and one as benign. The fresh later replay scores both routes from the same reports and checks that the rows are absent from the candidate's screens. The later benign cohort is small, so it provides limited evidence about the false-positive tail. [Later paired replay](../out/experiments/package-l25-90-20261203/npm/pinned-sparse-tail/later-dev/paired.json)

`make nightly` and Autocollie import the pinned recipe and development evidence, including the fresh replay, through the tracked research history. The deployed bundle is still `952b2c49`. [Autocollie research history](autocollie/package-l25-history.json)

Advance candidates after the full routed dev comparison supports the shared FP budget. Preserve fit and calibration provenance in Autocollie. Use independent project and payload groups for confirmation, then evaluate the resulting scanner policy on an unopened later cohort.
