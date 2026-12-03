# Azoth package detection plan for 95% recall at L25

Target 95% recall **separately** on npm archives, Python wheels and Python source distributions with the production scanner's final package decision. All 15 experiment slots per file type have been used. The ledger counts fitted models, learned blends and separately tuned decision policies, including unsuccessful attempts. Frozen replays, dataset audits and scanner parity checks do not consume a slot. The three candidates selected on development data all exceeded the false-positive allowance in the locked historical audit. No route qualified for a production refit.

## December 2 production baseline

Azoth `952b2c49`, Hopper cutoff `11256664438`, December 2, 2026. These are the published routed L25 test decisions. The final column gives the **net** additional detections required on a population of this size. Future cohorts will have their own denominators. [Deployed per-filetype metrics](../../azoth/per_filetype_metrics.json) · [Standalone specialist baselines](AZOTH-L25-TUNING-PLAN.md#primary-models-in-recall-order)

| Package | Detected / malware | Recall | Benign | FP / allowance | Additional detections for 95% |
|---|---:|---:|---:|---:|---:|
| npm | 2,510 / 4,055 | 61.90% | 86,973 | 1 / 1 | 1,343 |
| whl | 343 / 654 | 52.45% | 12,240 | 2 / 1 | 279 |
| python_sdist | 401 / 467 | 85.87% | 2,193 | 0 / 1 | 43 |

**npm needs evidence beyond its existing specialists.** On frozen dev, removing the hard-negative recovery member costs 106 detections and saves zero FPs. Removing all eight auxiliaries costs 375. Keep that policy as the control and measure newly recovered misses alongside lost detections. [Parallel campaign's npm ablation](../out/experiments/l25-campaign-20261203/npm-retained-dev-ablation.json)

**Wheels need better separation at the benign tail.** The wheel recipe already uses archive member context. A paired replay of the existing cutoff-zero candidate is recorded below. The sdist native fits start from the deployed bundle recipe. The November confirmation of candidate `ec4f86ddd0ec8e2b` was interrupted, so its screen is exploratory evidence. [Wheel history](autocollie/filetypes-whl.md) · [sdist confirmation record](autocollie/promote-filetypes-python_sdist-ec4f86ddd0ec8e2b.md)

## Experiment design and isolation

The package campaign uses its own output directory alongside the simultaneous general L25 campaign. The outer archive is the decision unit. The incumbent is the complete production route, including retained auxiliaries, lower-level decisions and fallback. Compare both sides on identical rows and frozen labels. A candidate that cannot score a package falls back to the incumbent. Count every malicious package in the routed denominator.

The initial pilot contains 45,363 npm packages, 24,070 wheels and 15,707 sdists from the pre-cutoff training partition. It includes all eligible malicious packages with project identity and an individual scan, and samples benign packages by hash. A hash of the normalized project assigns 70% of projects to fitting, 10% to calibration and 20% to screening. Wheel and sdist share the project hash. Raw-code experiments additionally remove projects with overlapping substantive normalized code sketches from the lower-priority split. Independent malware-family and repack separation across the entire historical corpus is unverified. Historical results are exploratory for that reason and because some retained models predate this split.

Model inputs for new package features use static behavior, archive structure and member roles. Package identities, payload hashes, verdicts and collection paths are reserved for grouping and audit. Historical root reports could be checked against their recorded revisions on 88,555 of 92,005 npm dev packages, 12,408 of 12,732 wheels and 2,583 of 2,649 sdists. Child revision matching remains unverified. Keep future evaluation features at the scanner and intelligence vintage available when the file arrives. [Research scripts, configuration and cohort records](../out/experiments/package-l25-20261203/)

## Per-route experiment ledger

Each column has its own 15-slot budget. Values written as **TP / FP** are full routed development results. A *pilot* entry was screened inside the historical training partition. Development contains 4,131 malicious and 87,874 benign npm packages, 655 and 12,077 wheels, and 516 and 2,133 sdists. The L25 allowance is one FP per route in these cohorts. The incumbent scored **2,532 / 1**, **360 / 1** and **442 / 1** respectively.

| Slot | npm | whl | python_sdist |
|---:|---|---|---|
| 1 | Outer behavior traits, pilot | Same | Same |
| 2 | Pairs of behaviors attributed to the same member, pilot | Same | Same |
| 3 | Outer traits and archive metrics, 2,731 / 11 | 404 / 14 | 484 / 5 |
| 4 | Behavior by role for up to 16 direct members, 2,697 / 10 | 393 / 13 | 469 / 1 |
| 5 | Downweight repeated malicious releases per project, 2,730 / 14 | Add sdist training projects at 25% donor weight, 430 / 23 | Add wheel training projects at 25% donor weight, **471 / 1** |
| 6 | Read current and historical outer scan schemas, 2,749 / 16 | 456 / 24 | 458 / 1 |
| 7 | Static manifest and member behavior from bounded package bytes, pilot | Same | Full scanner-native specialist at cutoff zero with rule context, 480 / 3 |
| 8 | Learn a logit blend of deployed scores, 2,561 / 4 | Learn a blend at L25 and retain lower-level decisions, **387 / 1** | Bounded package bytes, pilot |
| 9 | Normalized code structure with duplicate filtering, pilot | Same | Blend deployed scores, 442 / 1 |
| 10 | Recalibrate slot 6 on 44,320 independent benign calibration packages, **2,594 / 1** | Recalibrate on 7,473 benign packages, 366 / 2 | Combine member transfer and byte evidence, exploratory only |
| 11 | Apply a frozen gate to every eligible package below the incumbent cutoff before reading bytes, 2,609 / 2 | Same, 363 / 1 | Normalized Python code structure with duplicate filtering, pilot |
| 12 | Learn how to pool findings by member within each package, 2,534 / 1 | Same, 364 / 1 | Give the highest-risk 2% of benign training examples eightfold weight, 463 / 1 |
| 13 | Mine 2,500 hard benign examples from previously unused benign training rows, 2,649 / 6 | Replace decisions through L25 with a conservatively calibrated blend, 306 / 0 | Apply the gate and code-structure model to eligible misses, 476 / 2 |
| 14 | Fit joint weights against the highest-scoring benign packages, 2,300 / 3 | Same, 357 / 3 | Same, 451 / 1 |
| 15 | Schema-compatible behavior pairs within executable members, by role, 2,544 / 3 | Same, 371 / 11 | Same, 446 / 5 |

Slot 15 reads at most 16 direct executable or startup-related members, uses role and broad behavior categories, and falls back when a package has no trained feature. Freeze the vocabulary on training projects. Set the incremental cutoff above the largest covered benign calibration score and score all frozen development packages. The run ledger records the result file, sample counts and artifact hashes for each charged slot. [Machine-readable ledger](../out/experiments/package-l25-20261203/ledger.json) · [Extraction and fit](../out/experiments/package-l25-20261203/member_evidence.py)

Four details affect how to read the ledger.

- Slots 1–5 used a research extractor that missed some legacy report fields. The deployed scanner already reads those fields. Slot 6 corrected the outer extractor. The low pilot recall ceiling measured for wheels applies only to that original feature representation.
- Initial byte captures sampled by class. This is appropriate for training but makes their hybrid routed dev totals unsuitable for model selection. In particular, the exploratory sdist union at slot 10 appeared to reach 476 TP at one FP. The later label-blind gate requested bytes for every admitted package, inspected 42 of 53 sdists and produced 476 TP with **two** FPs. The corresponding npm and wheel gates inspected 7,561 of 7,907 and 1,383 of 1,574 admitted packages. [npm gate](../out/experiments/package-l25-20261203/npm/cascade.json) · [Wheel gate](../out/experiments/package-l25-20261203/whl/cascade.json) · [sdist gate](../out/experiments/package-l25-20261203/python_sdist/cascade.json)
- A frozen replay of the historical cutoff-zero wheel specialist produced 23.18% standalone recall versus 45.00% deployed at one FP each on the same eligible dev rows. One isolated slow-scanner smoke test exercised the slot 8 wheel policy. Broad scanner parity and runtime qualification remain outstanding. [Paired wheel replays](../out/experiments/package-l25-20261203/whl/replay/) · [Scanner smoke test](../out/experiments/package-l25-20261203/whl/scanner-pilot.jsonl)
- The plan originally reserved the last two slots for confirmation and a production refit. No route qualified. Those slots tested benign-tail separation and previously omitted child behavior on development data. The locked historical and forward policies stayed fixed.

## What the locked candidates recovered

One candidate per route was frozen by digest before comparison on the December 2 published test. That retrospective replay uses the historical test labels for both policies and includes fallback. It cannot certify performance on future projects. Each audit records gain and loss counts, score coverage, the matching-root subset and a project-cluster bootstrap interval. [Candidate lock](../out/experiments/package-l25-20261203/archived-confirmation-lock.json)

| Route and candidate | Historical detections | Recall | Additional TP / lost TP | FP / allowance | Later dev TP, incumbent → candidate |
|---|---:|---:|---:|---:|---:|
| npm, schema-compatible outer features and broader calibration | 2,565 / 4,055 | 63.26% | +55 / 0 | 3 / 1 | 23 → 30 of 54 |
| whl, deployed-score blend | 372 / 654 | 56.88% | +29 / 0 | 2 / 1 | 2 → 2 of 3 |
| python_sdist, cross-format member training | 423 / 467 | 90.58% | +22 / 0 | 2 / 1 | 1 → 1 of 2 |

On later-arriving development packages, both policies had zero FPs among 78 benign npm packages, seven benign wheels and three benign sdists. On the subset assigned to previously unseen registry projects, npm improved from 8/12 to 9/12 with zero FPs among five benign packages. Historical labels were paired with the available scan revisions. More independent projects and prospective benign packages are needed before drawing a deployment conclusion. [npm audit](../out/experiments/package-l25-20261203/npm/compatible/archived-audit.json) · [Wheel audit](../out/experiments/package-l25-20261203/whl/deployed-score-blend/archived-audit.json) · [sdist audit](../out/experiments/package-l25-20261203/python_sdist/member-transfer/archived-audit.json) · [Later development replay](../out/experiments/package-l25-20261203/later_dev.py)

The unopened forward test through Hopper ID 11533367093 contains 75 malicious and 56 benign npm packages, two malicious and 12 benign wheels, and one malicious and two benign sdists. Restricting to known projects with no earlier registry row leaves 21 malicious and three benign npm packages, two malicious wheels with zero benign wheels, and zero sdists. Even a perfect result on two independent malicious wheels would give a one-sided 95% exact lower recall bound of 22.4%. For one malicious sdist the bound would be 5.0%. Continue reserving prospective arrivals. [Cohort support and row-set digests](../out/experiments/package-l25-20261203/forward-reservation.json)

A count-only refresh through Hopper ID 11534066623 added one malicious wheel and two benign npm packages. The individually scanned forward pool now has 75 malicious and 58 benign npm packages, three malicious and 12 benign wheels, and one malicious and two benign sdists. These represent 46, three and one recorded malicious registry projects, respectively. Among previously unseen projects, wheels and sdists still have zero benign packages. [Refreshed forward support](../out/experiments/package-l25-20261203/forward-census-11534066623.json)

## Replay of existing Autocollie specialists

Three previously trained specialists were replayed at their recorded cutoffs. The comparison reran the deployed package policy on the same development rows and scan snapshot. Count rows for the temporal comparison only when they arrived after that candidate's own training snapshot and were absent from its original screen. This replay used no additional experiment slots. [Paired replay and cohort checks](../out/experiments/package-l25-20261203/existing-specialists-summary.json)

- **npm, `2b34a424e8c7c778`.** Detected 38/54 later malicious packages versus 23/54 deployed, with zero false positives among 78 benign packages for both. It kept every incumbent detection and gained 15. Among projects with no earlier registry identity, it detected 10/12 versus 8/12 with zero false positives among five benign packages. In the original, larger specialist-only screen, its recall at one FP was 65.72% versus 72.49% for the then-deployed specialist. The later gain needs a broader benign cohort and family-disjoint validation. [npm replay](../out/experiments/package-l25-20261203/npm/existing-specialist/replay.json)
- **whl, `0f2e1d896689488a`.** All ten replay rows predated this artifact's training snapshot, and five appeared in its original screen. The available replay cohort supplies zero qualifying post-training rows. [Wheel replay](../out/experiments/package-l25-20261203/whl/existing-specialist/replay.json)
- **python_sdist, `ec4f86ddd0ec8e2b`.** Both policies detected one of two post-training malicious samples, with no false positives among three benign samples. [sdist replay](../out/experiments/package-l25-20261203/python_sdist/existing-specialist/replay.json)

The 15 npm gains span 12 registry projects, and the largest project accounts for three gains. Fourteen gains share at least one identical direct script or native Node member of 512 bytes or more with an earlier malicious npm archive eligible for the training partition. Twelve gains also share such a member with another positive in the later replay. The remaining gain had zero qualifying direct members. This check can pick up commonly bundled code, and the earlier archives may or may not have been sampled for fitting. The result leaves generalization to new payload families unverified. [Project and member overlap audit](../out/experiments/package-l25-20261203/npm/existing-specialist/gain-independence.json)

An inventory of archived specialist runs with recorded L25 metrics found 18 npm runs, 69 wheel runs and 40 sdist runs. The best original npm and wheel screens reached 79.04% and 46.60% respectively. Sixteen sdist runs reached at least 95% on their original development screens. Those runs used only three distinct row sets. Every pair shared at least 98.94% of the union of its rows. Among the tied sdist leaders, the depth-three baseline `6d680cfd2ba1ca8e` recorded 364/367 detections at one FP on 1,418 benign packages. [Historical specialist inventory](../out/experiments/package-l25-20261203/legacy-catalog.json) · [sdist screen overlap](../out/experiments/package-l25-20261203/legacy-sdist-screen-overlap.json)

At its recorded cutoff, the sdist baseline detected eight of eight post-training dev packages excluded from its original screen, with one FP among 33 benign packages. The deployed route caught the same positives with two FPs. Even eight successes out of eight give a one-sided 95% exact recall lower bound of 68.8% under independent sampling. [Archived sdist baseline, post-training replay](../out/experiments/package-l25-20261203/python_sdist/archived-specialist-6d680cfd2ba1ca8e/replay.json)

On the broader historical development cohort that excludes its original screen, the same sdist cutoff detected **331/371 (89.22%)** versus **316/371 (85.18%)** deployed. The candidate gained 28 detections and lost 13. It flagged 21/1,806 benign packages at an allowance of one, versus two deployed. With a cutoff chosen with hindsight, its one-FP score frontier was 303/371 (81.67%). The small chronological slice therefore gives insufficient evidence for an sdist promotion. [Broader sdist replay](../out/experiments/package-l25-20261203/python_sdist/archived-specialist-6d680cfd2ba1ca8e-unscreened-dev/replay.json) · [Archived replay comparison](../out/experiments/package-l25-20261203/legacy-replay-summary.json)

The highest-ranked archived npm specialist `3c205f58879582f0` detected 114/142 later dev positives versus 65/142 for the deployed route, with 49 gains and zero losses. It used its original cutoff and produced three false positives among 346 benign packages, against an allowance of one and zero deployed false positives. Even a hindsight cutoff on those scores can reach only 68.31% recall at one FP. [Archived npm specialist replay](../out/experiments/package-l25-20261203/npm/archived-specialist-3c205f58879582f0/replay.json)

The highest-ranked archived wheel specialist `73eba0b167b046fa` detected 18/23 post-training dev wheel positives at its original cutoff, versus 21/23 from the deployed route. Both made zero false positives among 21 benign packages. The archive gained zero detections and lost three, so the historical peak did not carry over to this paired route evaluation. [Archived wheel specialist replay](../out/experiments/package-l25-20261203/whl/archived-specialist-73eba0b167b046fa/replay.json)

## Where new evidence could close the gap

The final member experiment separates absent evidence from evidence scoring below its frozen cutoff. These categories refer specifically to its vocabulary and 16-member limit. For npm, 1,462 of the 1,599 misses already contained a usable member feature. Simply increasing member coverage would leave most of that gap open. [Miss counts and accounting](../out/experiments/package-l25-20261203/miss_coverage.py)

| Route | Incumbent dev misses | No usable member feature | Usable evidence below cutoff | Newly detected | Additional benign flags |
|---|---:|---:|---:|---:|---:|
| npm | 1,599 | 125 | 1,462 | 12 | 2 |
| whl | 295 | 104 | 180 | 11 | 10 |
| python_sdist | 74 | 33 | 37 | 4 | 4 |

The recorded incumbent already spends the single FP on full dev for each type. An optimistic audit gives each stored package score its best possible cutoff against all remaining benign dev packages and counts the union of the resulting detections. Even with this hindsight, adding independent thresholds to the incumbent reaches at most 2,629/4,131 npm, 369/655 wheels and 489/516 sdists for the scores audited. That leaves 1,296, 254 and two detections to reach 95%, respectively. This bound covers additive thresholds on those stored scores. A new score or a replacement for an incumbent decision can fall outside it. [Retrospective capacity audit](../out/experiments/package-l25-20261203/rescue-capacity.json)

The deployed dev misses span at least 1,067 npm projects, 235 wheel projects and 65 sdist projects. Among 95 misses from the npm slot 6 pilot that had bytes available, 79 had no lifecycle hook. For npm, prioritize evidence reachable from the published library entry point during ordinary use. For wheels, link startup declarations to shipped Python or native members and measure coverage on both malicious and benign projects. For sdists, prioritize build-entry evidence available within the archive. Matching wheel and source releases is feasible where counterpart metadata exists. In each case, first quantify which incumbent misses actually contain the proposed evidence and how often the same behavior occurs in benign tooling. A prior-release comparison needs trustworthy release chronology. None of the examined official dev misses had a populated publication timestamp. [Miss audit](../out/experiments/package-l25-20261203/miss_groups.py) · [Evidence inspection](../out/experiments/package-l25-20261203/subtypes.py)

The cross-format audit found a matching earlier release with a current scan report for **0 of 295 wheel misses** and **3 of 74 sdist misses**, using recorded registry name and version. Coverage among benign packages was 9 of 12,077 wheels and 206 of 2,133 sdists. An earlier Hopper ID is a proxy for when the sibling became available. Publication timestamps were absent for these dev rows, and only 17 of the 74 missed sdists had both registry identity and version. Historical matched releases are too sparse for evaluating a cross-format detector across the full route. [Release-pair coverage](../out/experiments/package-l25-20261203/release-pair-coverage.json)

## Nightly and Autocollie handoff

`make nightly` imports the package run references before its publish-training pipeline. The Autocollie sweep, screen and replay targets use the same importer. Autocollie includes the scoped development results and false-positive failures in the next proposal for each route. The import preserves the original metrics on existing runs and restores missing records as research candidates. Nightly's accepted-configuration path takes over after the normal replay, confirmation and promotion gates pass. [Durable run references](autocollie/package-l25-history.json) · [Run-history importer](../scripts/autocollie_import_package_research.py)

| Route | Scanner-native replay key | Evidence Autocollie also sees |
|---|---|---|
| npm | `2b34a424e8c7c778` | Schema-compatible outer-trait rescue and later-arrival replay |
| whl | `73eba0b167b046fa` | L25 score blend and archived specialist replay |
| python_sdist | `36321a2019b5b181` | Cross-format member model and cutoff-zero native specialist |

The route-wide research results describe the policies named in each evaluation. The replay keys recover scanner-native training settings. The compact feature extractors and the wheel blend are separate research artifacts, so replaying a key fits the corresponding native specialist. A fresh replay uses a new experiment slot.

## Promotion criteria

- On tuning data, rank candidates by routed true positives within the actual L25 allowance. Apply the deployed routing procedure, including fallback and blend decisions. Calibrate the complete package policy with one shared budget per decision pool. For a pool of N benign packages the L25 count is the smaller of N and floor(1 + 24 × N / 100,000,000). A pool with zero benign packages leaves the FP criterion unverified. Use the repository float32 threshold and tie behavior. [Level contract](../LEVELS.md) · [Threshold implementation](../src/collimator/thresholds/__init__.py)
- Select one recipe per route before confirmation. For every newly fitted artifact, derive its threshold on the designated calibration partition and apply it unchanged to subsequent partitions. Report TP gained and lost versus the incumbent on the same rows, FP count and allowance, L0 recall, family counts and a 95% project-cluster bootstrap interval for the paired recall difference. Prefer the simpler recipe when gains depend on one family or one borderline benign package.
- Advance a route only if independent confirmation improves on the incumbent within budget. Replay the final production artifact on confirmation as well. Check scanner versus offline decisions on identical reports, cold-scan time, peak memory, archive-limit behavior and affected fallback pools against the existing promotion gates. If concurrent work changes the incumbent, repeat the paired routed comparison before proposing promotion.
- Open the fresh forward cohort once for the frozen finalists. Mark a type **at standard** only with at least 95% routed recall and observed FPs within allowance on both independent confirmation and forward test. Show positive and benign group counts and recall uncertainty beside each verdict. A below-target gain earns its measured result and residual gap. An over-budget result fails even at 95% recall. Never select a runner-up or move a threshold using those holdouts.
- Record each slot's status, artifact and data digests, comparator, threshold, class counts, TP/FP, coverage, runtime and decision in the route ledger. If a route stalls, publish the number of misses attributable to unavailable evidence versus scoring errors on development data. That distinction determines whether the next investment belongs in scanning or modeling.
