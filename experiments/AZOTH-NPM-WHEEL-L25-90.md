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

Advance candidates after the full routed dev comparison supports the shared FP budget. Preserve fit and calibration provenance in Autocollie. Use independent project and payload groups for confirmation, then evaluate the resulting scanner policy on an unopened later cohort.
