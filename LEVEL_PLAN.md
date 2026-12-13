# Level plan: honest levels per 100 million files

Status (2026-12-07): levels count false positives **per 100 million** files (switched from per 10M, user,
2026-12-07), and the default level is chosen from recall (goal 84%, see [Goals and release
rule](#goals-and-release-rule)). The ladder, tail-band objective and gates are implemented and unshipped.
Figures in the log dated before the switch are per 10M unless marked; multiply by 10 to compare.
Continuous levels, Stage 1 (no rescore) is implemented in collimator and Scan, with the bundle checks
(validator, README, parity in the gate), and passes them on a scratch bundle (see
[Continuous levels in logit space](#continuous-levels-in-logit-space)). Real-valued `-l` was dropped (integer
levels are the contract). Stage 2 code (log-odds scores and cuts end to end) is implemented; next is the
retrain and rescore, which needs the user's go-ahead. Progress is tracked in
[Progress](#progress). [LEVELS.md](LEVELS.md) is the contract.

## Decision

- **A level is a false-positive rate per 100 million files** (user, 2026-12-07: "Since 100M is our goal,
  let's switch to it now. In theory, it only buys us accuracy."). `L1000` means about 1,000 benign files
  flagged per 100 million scanned (1 in 100,000), across the file population, all file types together. The
  unit is a label; the claim is the measured rate, its interval and its coverage, published beside it. The
  wire marker is u16, so the loosest expressible level is L65535 (0.066%).
- **The default is chosen from recall, not fixed** (user, 2026-12-07: "I think 84% is a good goal ... go
  lower if it lowers the false-positive rate significantly"; "significantly" = "I'd trade 1% of recall to
  reduce false-positives by 10% ... I'd go up to 5%"). Start at the strictest grid level reaching 84%
  cross-fitted dev recall, then step stricter while each recall point given up buys at least 10% fewer false
  positives, never below 77% (user); see [Goals and release rule](#goals-and-release-rule). On the dry run that is
  L3000 per 100M at 80.9% (today's default measures ~7,000 at 86.4%; today's L0 ~2,400 at 80.0%). This replaces the earlier "default L100 per
  10M" (= L1000 per 100M, ~70% recall), which the recall goal overrides.
- **The bundle names its default.** `config.json` `default_severity_level` is written by the ladder and
  required by the validator and Scan for any bundle with levels; Scan's constant is only a placeholder for
  runs with no level grid.
- **FPR 0 (L0)** selects the fitted cut targeting 0.5 false positives per 100 million benign files, half
  the target of FPR 1. The zero marker remains an integer on the wire.
- **Honesty comes from measurement:** every release publishes each level's measured rate, interval, recall and
  coverage. The label is a calibration target; the published numbers are the claim.
- Train/dev/test split unchanged; nothing is selected on test.
- **Scope: the model's decision.** Scan's trait floor is out of scope for levels (user, 2026-12-07): it is
  calibrated, measured and published as model rates. The floor's own benign rate (~240 Hostile per 10M on
  recent reports) is recorded in the log, not in the level numbers.

## Goals and release rule

Recorded 2026-12-07 from the user's decisions and the critique discussion. Provisional where marked.

- **Recall goal 84%** at the default, population-weighted, cross-fitted dev (test confirms, never chooses).
- **The 10:1 trade** (user, 2026-12-07): from the 84% level, step to the next stricter grid level while its
  false-positive cut is at least 10% per recall point given up. Judged step by step (a good step cannot pay
  for a bad one), in log rate so steps compound (each point must cut log rate by >= -ln 0.9 = 0.105), on the
  fitted rates (smooth, less noisy than raw counts). The walk stops at the first step that does not pay.
- **Floor 77%** (user, 2026-12-07; first proposed as 5 points below the goal, 79%): a hard guardrail against noisy steps near the elbow, where each
  step is 1-2 recall points on 60-100 events. The ladder records every step weighed (`default_choice.steps`);
  `--default-level` remains for a reviewed override.
- **The default moves only on confirmation:** a frozen, served setting must pass independent confirmation
  (fresh data the ladder never saw) before it replaces the incumbent. Candidate and incumbent recall are
  compared pairwise on the same fresh cohort against a recall loss agreed in advance.
- **Autocollie and training reward recall at the next quieter budget**, guarded at the incumbent default:
  a model is better when it catches more at fewer false positives, never by spending more of the budget.
  Experiments freeze the incumbent FPR and a target 10% lower (rounded down) from the published bundle
  (`AZOTH_INCUMBENT_DIR` in Make). Seed search prefers recall at that target when both budgets are
  observable and distinct. Autocollie requires a positive paired 95% interval at the target, with
  recall guarded at the incumbent FPR and at the fixed broad guard points. An underpowered holdout
  cannot establish this gain. Legacy bundles without a published FPR still use the fixed band.
  (Open: the tail band is still the per-10M band restated, L100-L1000 per 100M, stricter than the
  recall-chosen default; re-centering it is a separate decision.)
- **Coverage is part of the claim.** About 2.9% of the population is in file types with no dev or test data.
  Every published rate states its coverage and how high the uncovered share's rate would have to run to use up
  the rest of the budget.
- **The publish gate's default-level check is circular** (the dev estimate at the default comes from the
  same fit that placed the cut), so it is now a sanity bound (0.8-1.25 times the label) that catches a broken
  inversion, not evidence. For independent confirmation, use observed rates at both frozen defaults on the
  same fresh cohort. A candidate passes with a confirmed FPR reduction within the allowed recall loss, or
  a confirmed recall gain within the allowed FPR increase. Its FPR upper bound must satisfy a prespecified
  ceiling and its recall lower bound must clear the 77% floor. Too few events can leave the result
  inconclusive.

### Running independent default confirmation

Before scoring, predeclare the sampling plan and all three margins. Use an
independent cohort with the target population mix within each class, since
the gate uses unweighted counts. Save its roster as an NPZ with integer
`row_ids`, `labels` (0 benign, 1 malware), and `file_types`.

Check feasibility before setting the collection window. For example, a ceiling
of FPR 3000 needs at least 182,686 benign files even with **zero** candidate FPs.
A recall-loss margin of 0.2 percentage points needs 2,738 malware files to
establish the recall guard if the models agree on every one. These are
best-case bounds, not powered sample sizes or proposed release settings.
Power the actual plan for expected false positives and paired disagreements,
using a separate pilot or historical cohort, then freeze the plan before
scoring the confirmation cohort. A cohort with too little evidence is not a pass.

```sh
python scripts/azoth_default_confirmation.py --size \
  --max-recall-loss "$MAX_RECALL_LOSS" --max-candidate-fpr-per-100m "$MAX_CANDIDATE_FPR"
```

For a prospective Hopper cohort, use an exclusive `AFTER_ID` covering
every row available to either bundle's training, calibration, tuning and
previous evaluations. Set the inclusive end of the collection window and
sample sizes before looking at model results:

```sh
python scripts/azoth_default_confirmation.py --sample roster.npz --db "$DB" \
  --after-id "$AFTER_ID" --through-id "$THROUGH_ID" \
  --benign "$BENIGN_COUNT" --malware "$MALWARE_COUNT" --seed "$SEED"
```

This samples uniformly within each label from usable labelled Hopper rows
in that ID range, with no model-score filter. It records the eligible
counts, window, seed and SHA-256 for each selected artifact. It refuses an
undersized window. This is a sample of **Hopper's labelled intake**. Use it
to support a deployment-population claim only when the label and report
collection process supports that claim. An externally sampled and reviewed
roster can use the same gate.

Freeze the roster and runtime bundles together:

```sh
python scripts/azoth_default_confirmation.py --freeze frozen.json --roster roster.npz \
  --incumbent "$INCUMBENT" --candidate "$CANDIDATE" \
  --max-recall-loss "$MAX_RECALL_LOSS" \
  --max-fpr-increase-per-100m "$MAX_FPR_INCREASE" \
  --max-candidate-fpr-per-100m "$MAX_CANDIDATE_FPR"
```

For a new run, build `scan-confirm-defaults` in the Scan repository with
`cargo build --release --bin scan-confirm-defaults`. Score the frozen roster
with the native scorer:

```sh
make azoth-score-confirmation DB="$DB" \
  AZOTH_FROZEN_CONFIRMATION=frozen.json AZOTH_STAGED_BUNDLE="$CANDIDATE" \
  AZOTH_INCUMBENT_DIR="$INCUMBENT" AZOTH_DEFAULT_CONFIRMATION=confirmation.json
```

The scoring command reconstructs reports from one read-only Hopper
snapshot and sends each report to both models. Scan applies each bundle's
own default using its model-only prediction path. The manifest records
hashes of the exact report stream and scoring binary. Review the sampling
and report coverage before using the results as release evidence.
`AZOTH_INCUMBENT_DIR` can point to a preserved copy without changing the
deployment destination. Publication still checks the confirmation against
the actual deployed incumbent, so a stale comparison cannot ship a release.

For an incumbent in the old probability cut format, the new Scan binary
intentionally refuses to load it. Build the same `src/bin/confirm_defaults.rs`
entry point in a separate checkout of the Scan revision that supports the
incumbent, and set `AZOTH_CONFIRMATION_INCUMBENT_SCORER` to that binary.
Keep `AZOTH_CONFIRMATION_SCORER` on the new runtime for the candidate. Both
executables then receive exactly the same report stream and the manifest
records both executable hashes. Do not convert the incumbent's policy as
part of confirmation.

To reuse already scored cohorts, supply a table per bundle with
`row_ids`, `labels`, `file_types`, `route_names`, a `logits` matrix
shaped as routes × rows, and scalar `bundle_sha256` identifying the
bundle used to score it. The preparer requires a continuous curve in
both bundles. It aligns the rows and replays each default through the
same curve evaluator used for Scan parity:

```sh
python scripts/azoth_default_confirmation.py --prepare frozen.json \
  --incumbent "$INCUMBENT" --candidate "$CANDIDATE" \
  --incumbent-scores incumbent.npz --candidate-scores candidate.npz \
  --output confirmation.json
```

The JSON manifest uses schema `azoth.default_confirmation.v1`. Its fields
are `schema`, `incumbent_bundle_sha256`, `candidate_bundle_sha256`, `cohort`
(path relative to the manifest), `cohort_sha256`, `max_recall_loss` (recall
fraction), `max_fpr_increase_per_100m`, and `max_candidate_fpr_per_100m`.
The gate checks hashes and unique row identities. The cohort producer is
responsible for independence, population sampling, and scoring at the
frozen cuts.

Pass the manifest as `AZOTH_DEFAULT_CONFIRMATION=/path/to/manifest.json`
when validating or publishing. A supplied manifest must pass. Workflows
that produce fresh confirmation evidence can set
`AZOTH_REQUIRE_DEFAULT_CONFIRMATION=1` to reject publication with an
incumbent and no manifest. Set both flags once the evidence path is ready.

## Background: why today's levels are not honest

Today `allowance(L) = floor(1 + (L-1) * N / 1e8)` false positives per filetype pool on dev. Pools hold 3k-234k
benign files, so the floor of one false positive is the whole level: L1 through ~L300 are the same threshold,
and the dev counts are in-sample. Measured on the locked test partition (12-06 bundle): **L0 ≈ 244 per 10M
(80.0% recall), L25 ≈ 700 per 10M (86.4%)**, against labels that suggest 0 and 2.5.

Population-weighted frontier from today's default downward (cross-fitted dev, 2026-12-07 log entries):

| Cut vs today's default | Recall | Cost per further 10% cut |
|---|---|---|
| 0% (~700 per 10M) | 86.7% | |
| 60% (today's L0, ~250) | 80.3% | ~1pp |
| 75% (~175) | 75.8% | ~3pp |
| 85% (~100) | ~70% | ~5pp |
| 90%+ (< 75) | < 66% | 10pp+ (cliff) |

## Scale

| Level | Meaning | Expected recall (prototype) | Basis |
|---|---|---|---|
| L0 | zero known false positives | ≤ ~5% today (see Strict end) | sweep |
| L1 | 1 per 10M | ~5% | extrapolated |
| L10 | 10 per 10M | ~25% | 2 dev events: rough |
| L25 | 25 per 10M | ~37% | 6 events: rough |
| L50 | 50 per 10M | ~45% | 8 events |
| **L100 (default)** | **100 per 10M** | **~70%** | 23-30 events |
| L250 | 250 per 10M (≈ today's L0) | ~80% | measured on test |
| L700 (between L500 and L750) | ≈ today's L25 | ~87% | measured on test |
| L2500 | 2,500 per 10M | ~92% | dev, ~500 events |

(This table is per 10M, from before the switch: multiply the levels by 10 for per 100M; L100 per 10M is
L1000 per 100M.) The level grid (`SEVERITY_LEVEL_TARGETS`, L0 … L25000) was already labelled per 100M; the
ladder now uses that meaning too. Levels
above ~L250 are well measured on dev; L25-L100 lean on the out-of-fold pool; below ~L10 they are extrapolated
and published as such.

## Method

### One shared shift per level

Policy search keeps fitting today's L0 and L25 policy families per filetype. A new **ladder step** then sets
every level from them:

- A level's decision is a policy family with every cut shifted by one shared δ in logit space,
  `t → expit(logit(t) + δ)`, for thresholds, blend thresholds and conjunctions alike. The result is an
  ordinary policy, so the bundle format and Scan's reader are unchanged.
- For each level, choose the family and δ with the highest recall whose **estimated population rate** is at
  or below the target. Free per-filetype δs per level overfit (nested cross-fitting, 12-06 log).
- **Per-filetype offsets** (12-11 log; on by default, `--no-filetype-offsets` turns them off). Before the
  shared shift, each filetype base with >= 50 dev malware and a population weight gets one log-odds offset:
  its base cuts move by it, fitted once at L1500 to maximise pooled cross-fitted dev recall, then halved. The
  rate curve is fitted on cross-fitted offsets (each fold's rows carry offsets fitted without them); the bundle
  ships the offsets fitted on all of dev, already applied to `ladder_base` and every level's decision.
  A no-collapse guard bounds them: a move is kept only if, with the shipped (halved) offsets, no filetype with
  >= 50 dev malware loses more than 10 recall points against the shared shift at L500, L1000 or L1500.
- Calibrate on the swept decision Scan applies (the union of all levels ≤ L), so levels nest and every level
  is strictly stricter than the next one up.

### Estimating the rate (never test)

- **Production models on dev, cross-fitted** (K = 8 by `sha_bucket`), held-out counts scaled by (K−1)/K and
  by the measured caution factor (test/dev ≈ 0.76; the dev estimate runs ~25% high).
- **Out-of-fold pool** (fold-model scores on 10.9M train benign) where dev has fewer than ~20 events, scaled
  by the measured production:fold ratio (0.30, stable over 1.5 decades). Fold specialists that fire on
  benign files at any shift (`makefile`, `deb` today) are excluded by a health check.
- **Population weighting:** each filetype's rate weighted by its share of the 296M `unknown` samples
  (1% sample, refreshed per release). Filetypes with < 1,000 dev benign are pooled.
- **Small or unmeasured filetypes:** about 2.9% of the population has no test data (`registry`, `cargo.toml`,
  `dockerfile`, …), and rare filetypes fire far more often than common ones. Before shipping, they must
  either route to a conservative rule (the strictest general cut that keeps their pooled rate within
  target) or be excluded from the promise and listed. Coverage is published with every rate.

### Strict end and L0

The prototype exposed two limits at the strict end:

1. **Float32 saturation.** Scan compares `f32` probabilities (`../scan/src/model.rs:203`), and the score
   table is float32. Near 1 their spacing is 6e-8. Three dev benign files score exactly 1.0f on some
   route, so no probability cut can exclude them, and the L1 cuts below sit two float32 steps from 1.
   The strict end needs decisions in logit (margin) space: models emit, and Scan compares, logits or
   float64. Until then L0-L10 are not implementable as computed.
2. **Recall collapses there anyway:** ~5% at 1 per 10M on today's models. Improving it is a modelling
   task, starting with reviewing the top-scoring benign files (some are probably mislabelled).

FPR 0 uses the same fitted rate curve as FPR 1, evaluated at 0.5 per 100 million.
Report fitted and observed rates separately. Use the **known-FP sweep** to list benign files still firing
at that cut for diagnostic review. A cut changed after seeing test results needs fresh confirmation data.

### Example: what the cutoffs look like

From the prototype: L100 needs δ ≈ +0.85 on today's L0 policies, L25 δ ≈ +3.05, L1 δ ≈ +7.05
(extrapolated). Shifting by δ multiplies a cut's odds by e^δ: ×2.3, ×21 and ×1,153. Near 1 that divides the
gap to 1 by the same factor, so cuts are easiest to read as **1 − cutoff in parts per million** (a file fires
when its score is closer to 1 than this):

| Filetype | Route | Today's L25 | Today's L0 | New L100 | New L25 | New L1 / L0 |
|---|---|---|---|---|---|---|
| javascript | `filetypes/javascript` | 167 | 131 | 56 | 6.2 | 0.11 |
| javascript | `filegroups/scripts` | 167 | 64 | 27 | 3.0 | 0.06 |
| javascript | `general` | 167 | 256 | 109 | 12 | 0.22 |
| python | `filetypes/python` | 1,281 | 1,275 | 545 | 60 | 1.1 |
| pe | `filetypes/pe` | 362 | 803 | 344 | 38 | 0.70 |
| pe | `filegroups/native` | 362 | 2,238 | 958 | 106 | 1.9 |
| npm | `filetypes/npm` | 137 | 132 | 56 | 6.3 | 0.11 |
| npm | `filegroups/archives` | 259 | 252 | 108 | 12 | 0.22 |

(ppm = 1 − cutoff, × 1e6; today's L0 and L25 are the 12-06 bundle's OR thresholds; each new level fires if
any listed route clears its cut, as today.) Reading the javascript row: today's default flags a file whose
javascript score is above 0.999833; the new default requires 0.999944. Every route of every filetype moves
by the same odds factor, so filetypes keep their relative strictness. Values in the L1 column are at or
within a few steps of float32 resolution near 1 (0.06 ppm), which is the saturation problem above.

## What changes

- **New `scripts/azoth_level_ladder.py`** after policy search, in every Makefile path that runs it (deploy,
  validate, publish): reads `route_policies.json`, writes the shifted decision for every level, records each
  level's δ, family, estimated rate and basis.
- **Defaults:** the ladder chooses the default from recall and writes it to `config.json`
  `default_severity_level`; the validator and Scan refuse a leveled bundle without it. Omit the selector or
  use `-5` to follow the recommendation. Use `--fpr 25` only to pin that exact budget.
- **Default guard:** the ladder's dev estimate at the default must be within 0.8-1.25 times its label (a sanity
  bound; see Goals and release rule for the independent check that replaces it).
- **Regression gate:** tail band L100/L250/L500/L1000 per 100M, guards L2500/L10000, and matched
  false-positive counts. Level-for-level comparison against a pre-switch deployed bundle is meaningless, so
  the first bundle needs one reviewed `AZOTH_ALLOW_REGRESSION=1`.
- **README / evaluation:** per release, for L0, the default and a few levels around it: measured test rate per
  100M with 95% interval, population-weighted rate, recall, coverage, and whether the level is measured or
  extrapolated.
- **Docs:** LEVELS.md rewritten for the per-100M definition; this plan's log kept as the evidence.
- **Not changed:** the train/dev/test split. (Training's objective, autocollie and the bundle format change
  later: see the tail band in LEVELS.md and [Continuous levels in logit space](#continuous-levels-in-logit-space).)

## Validation plan

1. **Prototype (done):** cross-fitted curve, out-of-fold pool, population weighting, frontier, measured
   rates of the shipped bundle (log below).
2. **Whole-system measurement.** Trait floor: measured, then excluded from the model-only FPR claim
   (log, 2026-12-07). The stored-report floor diagnostic now replays the served curve at FPR 0 and the
   model default, without prototype shifts. Still to
   measure, by running Scan on benign packages from the test partition (needs read access to the sample
   store): the archive's worst-member roll-up and adopted dependency verdicts, which the model evaluation
   does not see. Report per-file rates and per-package rates by package size (npm median 12,
   mean 89, p99 ~1,000 members). Per-package rates are published alongside the per-file level, not
   folded into it.

   Use `scripts/level_package_fp.py --roster benign.sha256 --full baseline-full.ndjson
   --baseline baseline.ndjson --with-dependencies followed.ndjson --output package-fp.json` to summarize
   the captures. Freeze the roster, package bytes, Scan build, traits, bundle and corpus source first.
   Capture all three on the same inputs at the model default, with full analysis (`--mode slow`) and
   no refresh (`--no-update`). Use `--follow=none` for both baseline captures and `--follow=dependencies`
   for the followed compact capture, leaving the other settings unchanged. The full baseline must use
   `--format json-full --all-members`. Keep unavailable and skipped packages visible as coverage gaps.
   The paired result measures the net effect of following dependencies, including adopted opinions when
   enabled. It does not attribute the effect to adoption alone, which needs separately identified adoption
   evidence. The per-member denominator includes only directly observed verdicts, not omitted or rolled-up
   member verdicts. Neither rate changes the model's per-file FPR target.
3. **Implementation** of the ladder, defaults, guard, gate and README changes, with tests for nesting,
   distinct levels, the L0 sweep and the guard.
4. **One confirmation on test** for the frozen ladder. Accept if the default level's test rate is at or below
   its label within its 95% interval, its test recall is at least 77% (the floor), L0 has the fewest test FPs,
   and levels are ordered. Test is used once; changing the ladder after reading it needs fresh confirmation
   data.
4b. **Downsampling experiment** (can the rate be predicted for sparse file types?). Take well-sampled file types,
   reduce each to 10,000 benign files, fit and freeze the cuts on those, then count false positives on the
   disjoint remainder. Success criterion, fixed before running: at least 90% of (file type, level) cells have
   the observed count inside the predicted 90% interval, and no cell is under-predicted by more than 3x. Report
   the worst misses by name. Run on the OOF scores first (no rescore needed; offered, not yet approved), then
   repeat on the retrained production models.
5. **One nightly, the reviewed deploy, LEVELS.md and release notes.**

   After approval to retrain, run `NIGHTLY_FRESH=1 NIGHTLY_CANDIDATE_ONLY=1 make nightly`. It preserves
   the validated runtime candidate under `out/models/azoth-last-built/bundle`, without deploying,
   committing or pushing the bundle. Freeze and confirm against that exact candidate before another
   build replaces it. Publication is separate: `make azoth-deploy-last-built` runs the release checks
   and mirrors it when they pass. Apply the reviewed migration override and independent-confirmation
   options where called for above. The training-only go-ahead is not a publication approval.

Later, as the gold standard: Scan on a random sample of the 296M `unknown` files with flags reviewed. That
is the only measurement free of label bias and file-type re-weighting.

## Continuous levels in logit space

Decided 2026-12-07 (user): put in a smooth rate curve, and take whichever route gives the best long-term
maintainability and precision, since Scan has to change for float32 anyway.

### Problems it fixes

- **Flat neighbours and a cliff.** The trial ladder reads its rate off a staircase of held-out counts, so
  adjacent levels land on the same step (L30/L40 at shift 3.06/3.05, L60/L70, L80/L90, L125/L150 identical),
  and recall jumps 51% → 66% between L90 and L100, where extrapolation hands over to measurement.
- **Float32 saturation.** Probabilities near 1 are 6e-8 apart; three dev benign files score exactly 1.0f.
  - Scan: the ONNX sigmoid runs in f32 (`model/fast_tree.rs`). Ensemble means are cast back to f32
    (`model/backend.rs`). Thresholds are parsed as f32 (`model/policy.rs`, `verdict.rs`). Every compare is
    in f32.
  - Collimator: it scores through onnxruntime and LightGBM into f32 probabilities (`model.predict_proba`,
    `bundle.Ensemble`) and stores f32 score tables. `policy.margin` mirrors Scan in f32. `ladder.logit` clips
    at 1e-7.
- **Integer grid.** Only the listed levels exist, and every level copies the policies into the bundle.

### Design

1. **Scores are logits end to end.**
   - Each member's raw tree margin `z` (the sum of leaves plus base value, before the sigmoid) is the score.
     Scan already computes it in `fast_tree.rs`. Collimator reads it with LightGBM `raw_score=True`, or from
     ONNX with the post-transform set to `NONE`.
   - Ensembles keep today's semantics (the mean of probabilities) but compute it without loss. The ensemble
     logit is `logit(mean σ(z_i)) = logsumexp(−softplus(−z_i)) − logsumexp(−softplus(z_i))` in f64.
   - Median: the middle member's `z`. For an even count, apply the same formula to the two middle members.
   - Probabilities remain for display only.
2. **Decisions are logit margins in f64.**
   - A rule's margin is `logit_score − logit(cut)`, with the cut parsed as f64 from the JSON. OR takes the max
     over routes, a conjunction the min over its routes.
   - A blend's margin is its `z − logit(threshold)`, with no sigmoid round trip. Inputs stay clipped at 1e-6
     as trained.
   - Collimator's `policy.margin` and `ladder.logit_margin` become one shared function with this arithmetic.
     Scan's `PolicySeverity::fire` and `sweep_general_grid` match it.
3. **One curve maps margin to level.**
   - The ladder is one path. Phase 1 is the L0 family shifted by `a`. Phase 2 is the phase-1 end OR the L0..L25
     sweep shifted by `b`.
   - So a file's strictest firing level is a function of two margins:
     - `m0` against the L0 family: if `m0 ≥ a_last`, the level is `curve₁⁻¹(m0)`;
     - otherwise `m25` against the sweep: the level is `curve₂⁻¹(m25)`.
   - The bundle stores the two base decisions per filetype, the config fallback base, and the curve.
   - Scan computes a file's level directly, in O(1), instead of sweeping a grid. A file is hostile at `-l L`
     when its level is at or below L.
   - Levels are strictly ordered: every integer level is its own cut.
   - The zero marker uses the path coordinate at 0.5 false positives per 100 million. The positive knots
     still start at 1.
4. **The curve is smooth and strictly decreasing.**
   - Start from the population-weighted held-out benign survival `S(δ)` (cross-fitted dev, scaled (K−1)/K).
   - Where `S` rests on at least 50 held-out events: a monotone fit of `log S` against δ, then PCHIP.
   - Strict tail: a generalized Pareto fitted by weighted maximum likelihood to the exceedances over the
     tail threshold (~30-50 held-out events), with the shape floored at 0. It is never lighter than
     exponential, so the extrapolation can only err toward caution. It joins continuously there, so the
     hand-over has no cliff. The fitted shape and its interval are reported per bundle.
   - Phase 2 is measured throughout: the monotone fit plus PCHIP.
   - Stored as knots `(level, phase, δ)` every 0.02 in log10 L, from L1 to the loosest level (~240 knots).
     Interpolation is piecewise-linear in (log L, δ), so it is monotone by construction.
   - Each level reports its fitted rate, the raw held-out count beside it, and its basis (measured or tail
     fit).
5. **One coordinate per file, a new model number.**
   - The two phases fold into one path coordinate `t`: `t = m0` when `m0 ≥ a_last`, otherwise
     `t = a_last − (A_MAX − min(m25, A_MAX))`. It is monotone along the path, so one curve maps `t` to a level.
   - The bundle stores "a decision that yields one number per file" plus one curve. Scan computes `t`
     and looks up the level, so the reader does not change when a later model supplies `t` directly.
   - The model number is bumped (user, 2026-12-07), so Scans without the curve reader never install these
     bundles. No legacy per-level grid is written.
   - The integer `level` marker is the ceiling of the file's real level, so `-l L` is hostile exactly when
     the real level is at most L. Levels stay integers on the wire (user, 2026-12-07).
6. **Scope of the rescore.**
   - Logit score tables invalidate every score cache: OOF stage 6, calibrate stage 7 (~7.5 h), the triage
     table and autocollie baselines.
   - Bump `PIPELINE_VERSION`. Run it on a fresh nightly (`NIGHTLY_FRESH=1`) only when no nightly is running,
     and with the user's go-ahead (the timer stays stopped).

### Risks

- **Tract fallback:** `Backend::load` falls back from the fast tree to tract, whose ONNX output is an f32
  probability. Either read the raw output there too, or refuse the fallback for the logit path. Count which
  bundle models take the fallback first.
- **ONNX `NONE` post-transform on binary classifiers:** the output layout (`[−z, z]` or `[0, z]`) must be
  checked against onnxruntime and Scan before relying on it.
- **Two families are a stopgap:** the two-phase path exists only because policy search supplies an L0 and an
  L25 family. The end state is one calibrated combiner per filetype over route logits, whose output is `t`
  directly: no OR rules, phases or conjunctions in Scan. It is a model change and must beat the OR rules on
  the tail band in autocollie first. Item 5 keeps the bundle and Scan ready for it.
- **Parity:** the f64 change moves margins by up to ~1e-6 logit against today's f32. Parity tests compare with
  a tolerance, plus exact agreement on verdicts for the top benign and near-cut malware files.

## Progress

Done (2026-12-07, uncommitted):

- [x] Per-10M ladder: `src/collimator/ladder.py`, `scripts/azoth_level_ladder.py`, Makefile wiring, tests
- [x] Population mix, cross-fitting, NEVER_FIRES fallback cuts, README ladder section
- [x] Tail-band objective (`src/collimator/tail.py`): experiment metrics, seed search, per-run
      `holdout_scores.npz`, paired bootstrap in `azoth_score_deployed.py`
- [x] Autocollie decides on the tail band with guards (`cmd/autocollie/tail_band.go`)
- [x] Publish gate: tail band, L250/L1000 guards, L100 dev estimate within 80-125
- [x] `make triage-population`: global top-X by population-weighted FP impact
- [x] LEVELS.md rewritten

Continuous levels in logit space:

- [x] **Research checks** (answers in the log, 2026-12-07):
  - [x] Tract fallback: none (231 of 231 members load through the fast tree).
  - [x] ONNX `NONE` layout: `[−z, z]`; Scan's raw score is the class-0 sum before the sigmoid.
  - [x] Generalized Pareto tail shape: mixed, so the fit floors the shape at 0 (see the log).
  - [x] Float32 exposure: tiny, confined to the strict end (see the log).
- [x] **Collimator scores** (code; the retrain produces the tables).
  - [x] `predict_logit` for LightGBM, ONNX and `bundle.Ensemble`, using the stable mean/median formula
        (`src/collimator/logodds.py`; shipped zip ensemble matches `predict_proba` to 2e-7).
  - [x] Score tables store float32 logits under the key `logits` (no `scores` key, so an unmigrated reader
        fails loudly). No compatibility with older probability tables or models (user, 2026-12-07): the
        retrain after this work produces every table. `score_space` keeps its meaning (`raw` = production
        scores, not out-of-fold).
  - [x] Every reader the pipeline runs migrated; decisions take logits directly.
  - Stage 2 design (2026-12-07; maintainability over compatibility, user):
    - **One unit end to end: log-odds.** Score tables store float32 logits; cuts in `config.json`,
      `route_policies.json`, `ladder_base` and the curve fallback are log-odds too, under a required
      `"cut_space": "logit"` marker in both files. Scan and the validator refuse a bundle without it, so an
      unmigrated writer fails loudly instead of writing a log-odds number into a probability field.
    - **Never fires is `null`** (was any cut outside [0, 1], e.g. one ulp above 1).
    - **The ladder shift is addition** (`t + delta`); `expit`/`logit` round trips and the 1e-7 / 1e-6 clips
      on probabilities go away. The blend's input clip becomes ±logit(1 − 1e-6) on log-odds, as trained.
    - **Artifact keys change** so readers cannot mix units: `score_table.npz` `scores` → `logits`;
      `threshold_scores.npz` / `calibration_scores.npz` `probs` → `logits` (their `scores` key is the
      cleave integer score and stays). Producers use `model.predict_logit` / `Ensemble.predict_logit`.
    - **Scope:** what the nightly and bundle gates run, the level tooling and the shared modules
      (`policy`, `thresholds`, `experiment`, `backtest`, `bundle`). Research scripts with private
      artifacts keep their formats; those that read the shared artifacts fail loudly on the old keys
      until someone needs them.
    - Probabilities remain for display only (`expit` of a logit, f64).
  - [x] Bump `PIPELINE_VERSION` (1 → 2).
- [x] **Collimator decisions.**
  - [x] One margin function in f64 logit, shared by `policy.margin` and `ladder.logit_margin`.
  - [x] Remove the f32 casts in `policy.py` and the 1e-7 clip in `ladder.py`.
  - [x] Component-scope margins in `scripts/mislabeled_by_scope.py` are log-odds too, so `scope_margins`
        share one unit.
- [x] **Smooth curve.**
  - [x] The survival fit and Pareto tail in `ladder.py`. The measured part uses step midpoints
        (geometric) in log rate instead of PCHIP: strictly decreasing by construction.
  - [x] Knots: `config.json` `level_curve.knots`, every 0.02 decades from L1 to at most L65535 (Scan's
        u16 marker). Rungs are read off the knots, so the reports describe the shipped cut (within 1% of
        the fitted rate).
  - [x] Tests: strictly decreasing, continuous at the join, every integer level distinct.
- [ ] **Bundle.**
  - [x] Model number 27 → 28. The ladder cannot bump it (route hashes, feature cache key), so
        `stage_azoth_runtime_bundle.py` stamps `version` 28 on every staged route spec when `config.json` has
        a `level_curve`; Scan's `EXPECTED_SPEC_VERSION` is 28. Old Scans refuse specs newer than they know,
        so manifest-gen's per-release validation keeps them on older bundles. v24 set the precedent: it
        changed ensemble aggregation without changing the feature ABI.
  - [x] Write `level_curve`: decision-only `ladder_base` per filetype, the general fallback as two scalar
        cuts (L0, loosest at or below L25: what `policy.routing_levels` measures), `a_last`, knots on `t`.
        `apply` still writes the per-level grid; Scan ignores it for verdicts on curve bundles.
  - [x] The collimator validator checks the curve: schema, monotone knots within L65535, `l0_t`, fallback
        cuts, a `ladder_base` for every filetype with a grid, and v28 specs on every route.
  - [x] The README reports the fitted dev rate beside the raw held-out rate and its events, with the
        measured/tail basis.
  - [x] The stamp keeps calibration identity: the stager changes only the version digits and writes
        `spec_stamp.json` (`from`, `to`, the calibrated spec's sha256); the validator undoes exactly that and
        checks the hash (`ladder.calibrated_spec_revision`). `cache_identity.py` is a features cache-key
        input, so it is untouched and the validator carries a stamp-aware copy of `require_reserved_dev`.
- [ ] **Scan.**
  - [x] f64 logit scores from `fast_tree.rs`, plus the ensemble formula in `backend.rs`
        (`src/model/logodds.rs`).
  - [x] f64 cuts.
  - [x] Margin-based `fire`.
  - [x] Curve reader (`src/model/curve.rs`): path coordinate `t`, O(1) file level, integer marker =
        ceiling. The grid sweep stays for bundles without a curve (v20-27 still load).
  - [x] ~~Real-valued `-l`~~ dropped (user, 2026-12-07): integer levels are the contract. Each file's level
        is real internally, the wire carries its ceiling, and integer `-l` already gives distinct cuts.
  - [x] `validate`: not needed. Its `logit_margin` feeds one warning line from a `Decision`'s f32 pair;
        no verdict depends on it.
- [ ] **Parity.**
  - [x] Verdicts and levels: `scripts/level_curve_parity.py` writes cases from dev rows (top benign,
        near-cut malware, random); Scan's ignored `curve_levels_match_collimator` replays them. Scratch
        bundle: 6,391 cases, worst level difference 8e-15, no marker differs.
  - [ ] Margins from features (Scan fast tree vs onnxruntime logits): after the retrain.
  - [x] Log-odds units: a scratch bundle converted to Stage 2 units (cuts and scores) validates, matches Scan
        on 6,391 cases (worst level difference 2.4e-16, no marker differs), and passes Scan's
        `validate --offline`; Scan refuses the probability-era bundle with a `cut_space` error.
  - [x] Wire it into the bundle gate: `AZOTH_CURVE_PARITY` in `azoth-validate` and the deploy gate, after the
        litmus checks; passes with nothing to check on bundles without a curve.
- [x] **Per 100M** (2026-12-07): `ladder.PER` 1e8; ladder fields `target_per_100M`, `saturated_rate_per_100M`,
      semantics `population_rate_per_100M_v1`; tail band L100/L250/L500/L1000, guards L2500/L10000, contract
      2 (metric keys `recall_at_<L>_per_100M`); gate levels, triage band and README defaults restated.
- [x] **Default from recall:** `choose_default` in `scripts/azoth_level_ladder.py`: goal 0.84, then stricter
      steps that pay 10% fewer false positives per recall point, floor 0.77 (`--recall-goal`,
      `--trade-per-point`, `--recall-floor`, `--default-level` for a reviewed override); report carries
      `default_choice` with every step.
- [x] **The bundle owns its default:** Scan refuses a leveled bundle without `default_severity_level`; the
      library `Analyzer` uses the bundle's default; bloom-claim levels use their own `CONVICTED_LEVEL` (hopper
      contract). Collimator validates the name and range. The release gate compares only legacy fallback
      constants, and its runtime smoke test verifies Scan writes the staged recommendation without the active FPR.
- [x] Gate's default-level check is relative (0.8-1.25 times the label) and refuses a ladder report not per 100M.
- [x] `_fit_tail` keeps the negative-shape likelihood (it used the exponential one for every negative shape, so
      the reported unconstrained shape was wrong); test added.
- [x] Independent paired default gate for a supplied frozen cohort.
- [x] Freeze the roster and budgets, align two logit score tables, and replay both defaults for confirmation.
- [x] Score a supplied frozen roster against both bundles using Scan's model decisions on the same reports.
- [x] Sample a prospective labelled Hopper cohort by label beyond an explicitly established exposure cutoff.
- [x] Rank experiment seeds and paired Autocollie candidates at the next quieter FPR, guarding incumbent recall.
- [ ] Choose the prospective label collection and sample sizes for routine releases, then require confirmation.
- [x] Per-filetype and global policy reports, dev replay, and release budget checks evaluate the served curve
      for every row, including fallback and malware-free slices. The report records the exact model default
      and curve identity, and the publish gate checks identity, coverage, and comparable FPR units.
- [x] Bundle documentation includes the exact model default, observed test coverage at each reported FPR,
      and the uncovered slice's break-even rate. It distinguishes that estimate from corpus-mix counts.
- [ ] Downsampling experiment (validation 4b).
- [x] **Triage for a lower default** (`make triage-leverage`, `scripts/triage_default_leverage.py`): ranks
      samples in recall points at the default FPR (10:1 trade) across three channels: held-out benign firing
      at the default (population-weighted), benign files that hold a filetype's base cut up (the 12-09 PE
      pair), and missed malware nearest the cut. The ladder now saves its cross-fitted margins with row ids
      (`--save-held-out`, `out/level_ladder/held_out.npz`), checked against the bundle before reuse.
- [x] Robust per-filetype base cuts for the curve (FPR >= 1), chosen by nested cross-fit (see the 12-09 and
      12-11 logs): per-filetype offsets, on by default.
- [ ] **Rescore and confirm.**
  - [ ] Fresh nightly (with the user's go-ahead).
  - [ ] Ladder rerun.
  - [ ] One test confirmation.
  - [ ] Publish gate with the reviewed override.
- [ ] **Docs and release.**
  - [x] LEVELS.md (continuous FPR, logit decisions, and gate behavior).
  - [x] Unreleased Scan notes (continuous FPR, model-specific default, and CLI presets).
  - [ ] Publish under the new model number only.

Still open from earlier steps:

- [ ] Whole-system measurement on benign packages: needs read access to the sample store.
- [ ] Conservative routing or exclusion for the ~2.9% of the population without dev data.
- [ ] List known benign hits at FPR 0 for diagnostic review. The ensemble triage reporter now supports the
      served curve at `--scope ensemble --kind false-positives --level 0` with no `--no-cutoff` flag.
- [ ] Review the triage-population list (mp3 dominates the top 100).
- [ ] Later: one calibrated combiner per filetype producing `t` directly, screened in autocollie on the tail
      band.

## Open questions

- Re-centre the tail band and gate levels near the recall-chosen default (today's band is the per-10M band
  restated: stricter than the default).

- Conservative routing or exclusion for the 2.9% of the population with no test data.
- Equal per-filetype rates as a later refinement (needs borrowing strength from file groups; plain per-filetype
  fitting overfits).
- The cause of the ~25% gap between dev estimates and test.

## Log

- 2026-12-06: plan written. Evidence so far: dev-split harness (one route per filetype, 50 half
  splits): the current one-FP rule gives ~1.0 held-out FP per pool, and the real L0 rule is no
  stricter held out (48.9 vs 49.6 FPs over 49 pools). Removing FPs near the top costs about 0.4pp
  of pooled recall per FP.
- 2026-12-06: step 1, first run (`scripts/level_crossfit.py`, K = 4, real calibration, policy search and
  evaluator per fold, test unread). Cross-fitted dev vs the bundle's test evaluation:

  | Level | Dev held-out FP/1M | Test FP/1M | Test/dev | Adjusted for fold size | Dev recall | Test recall |
  |---|---|---|---|---|---|---|
  | L0 | 45.7 | 24.4 | 0.53 | 0.71 | 80.78% | 79.96% |
  | L1 | 117.2 | 69.4 | 0.59 | 0.79 | 87.10% | 86.34% |
  | L25 | 122.6 | 69.9 | 0.57 | 0.76 | 87.16% | 86.42% |
  | L1000 | 124.6 | 74.5 | 0.60 | 0.80 | 87.31% | 86.68% |

  Recall is predicted within ~0.8pp. FPs are over-predicted by ~25-30% even after the (K-1)/K fold-size
  adjustment: conservative, which errs toward fewer FPs, but outside the 0.8-1.25 band. Next: K = 8
  to see whether the gap is fold size.
- 2026-12-06: K = 8: dev held-out FP/1M 39.9 (L0), 105.1 (L25); test/dev 0.61 / 0.66 raw, 0.70 / 0.76
  adjusted, the same as K = 4. The fold-size adjustment is right; a residual ~1.3x remains, spread across
  many filetypes (most pools show a few more dev FPs than test; javascript, python, ole_doc show more on
  test), so no single pool explains it. Count view at L25: 185 expected on test, 149 actual (Poisson sd ~12).
  Recall predicted within 0.4pp. Status: the estimator is consistently conservative (0.70-0.80 across
  levels); accepting it as such is a decision for the user, since it misses the 0.8-1.25 band.
  Fold score tables deleted after the run (regenerable in minutes); policies and evals kept under
  out/level_plan/.
- 2026-12-06: step 1b (`scripts/level_curve.py`, K = 8 fold policies). Policies shifted by delta in logit space;
  counts on each fold's held-out dev rows.
  - **Per-filetype delta overfits.** Picking each filetype's delta from summed held-out counts looked good
    in-sample (L0 9.6 FP) but nested cross-fitting (pick on 7 folds, score the 8th) shows it dominated:
    L0 77.9 FP / 74.88% vs the current L0's 71.8 / 80.31%; its L25 144 FP / 81.69%. Rejected.
  - **One global delta per policy family is honest** (one parameter on ~2M benign) and traces a smooth
    frontier. Cross-fitted, scaled to dev size: L0 policies +3 / +2 / +1 / +0.5 / 0 give 7.0 / 12.2 / 23.6 /
    43.8 / 71.8 FP at 38.3 / 52.8 / 68.6 / 74.7 / 80.3% recall; L25 policies +0.5 / +0.25 / 0 / -0.25 / -0.5
    give 112 / 143 / 186 / 404 / 585 FP at 82.5 / 84.7 / 86.7 / 88.4 / 89.8%. Shifting L25 to the strict
    end is worse than the L0 policies (74 FP at 77.2%), so the strict end comes from L0's family.
  - **The current formula cannot spread the labels.** Summed per-pool allowances are 84.0 (L1), 84.5 (L25),
    86.1 (L100), 105 (L1000) FPs: every L1..L100 maps to the same point on the frontier (about today's L0).
    The range exists in the curve (7 to 585 FPs) but not in the level scale; exposing it means changing
    what level numbers denote. Decision for the user.
- 2026-12-06: direction from the user: a level is a rate across the whole file population (all file types
  together), ideally per 100M, with L0 and a top anchor exact and extrapolation in between where data runs out.
  Facts gathered: `verdict.samples` holds ~327M files: 296M `unknown`, 20.6M `good`, 9.5M `bad`; about 4% of
  the unknowns have a scan row (0.05% sample). Stage 3's out-of-fold general scores cover 17.0M benign rows
  (one event = 5.9 per 100M) against dev's 2.1M (47 per 100M). Population file-type mix (0.5% sample of
  unknowns) differs from dev benign (javascript 33.5% vs 11.0%, c 2.7% vs 9.4%), but re-weighting the
  cross-fitted curve to it moves the pooled rate little: today's L0 2,953 vs 3,366 per 100M, today's L25
  8,242 vs 8,743. Recall on the honest per-100M scale (dev curve): ~24% at 164, ~69% at 1,108, ~80% at 3,366,
  ~87% at 8,743. Open: whether every route has out-of-fold scores, whether fold-model thresholds transfer to
  production models, and how many unknowns can be scored without new fetching.
- 2026-12-06: out-of-fold pool (`scripts/level_oof_pool.py`; shipped policies + shared shift applied to fold-model
  scores; test rows excluded by canonical-sha bucket). Background: OOF calibration was the publish path until
  commit 81163ec (2026-10-21) switched to production models on dev.
  - Pool: specialist filetypes cover 87.8% of the 20.07M OOF rows; 10.9M train benign usable (one event = 9 per
    100M). No policy names a route the pool lacks.
  - `makefile` and `deb` fold specialists are broken as proxies: 529 and 261 benign train files fire at any
    shift (production: none). Excluded; the fold models for small routes need a health check before use.
  - Fold models are not the production models: at the same thresholds production makes ~0.3x the FPs.
    Ratio production (dev, cross-fitted) : fold (train), L0 policies, shift 0..+8: 0.33 0.27 0.29 0.30 0.34
    0.35 0.41 0.36 0.31 0.23 0.35 0.48; pooled over the range where dev has >= 20 events: 0.30. Stable over
    ~1.5 decades, so the pool can stand in for production in the strict tail as rate = 0.30 x fold rate.
  - Honest per-100M scale, strict end (recall from production models on dev): L2500 77.7% (measured on dev,
    51 events); L1000 65.2%, L500 48.6%, L250 36.7%, L100 18.1% (pool proxy, 361 / 184 / 88 / 37 events);
    L50 ~8% (thin, 18 events); L25 beyond the pool (extrapolated). Today's L0 sits near 3,600 per 100M and
    today's L25 near 9,400 on these filetypes.
  - Not done: tier 3 sizing. About 4% of `unknown` samples have a scan row; whether they can be scored
    without new fetching depends on the hopper data model and was not determined.
- 2026-12-07: measured rates of the shipped bundle (config md5 1c3799d3), frozen decisions on the locked test
  partition (2,133,006 benign, 380,540 malware), for an honest statement to users:
  - L0: 52 FPs = 2,438 per 100M (95% Poisson 1,821-3,197), 1 in 41,019; recall 79.96%.
  - L25: 149 FPs = 6,985 per 100M (5,909-8,201), 1 in 14,315; recall 86.42%.
  - Re-weighted to the population's file-type mix (1% sample of `unknown` samples, out/level_plan/popmix.txt),
    over filetypes with >= 500 test benign (97.1% of the population): L0 2,860, L25 7,514 per 100M. Largest
    contributors: L0 github_actions 26%, javascript 21%; L25 javascript 28%, python 12%, github_actions 10%.
  - Not covered: 2.9% of the population is in file types with no test data (registry 0.72%, cargo.toml,
    tar.gz, dockerfile, ...). File types with < 500 test benign fire far more often (12 FPs in 2,770 benign at
    L0, 25 at L25); if the uncovered 2.9% behaved like those, the population rate would be several times higher.
- 2026-12-07: decisions and evidence for the per-10M scale (user): levels are false positives per 10M files
  across the population; default L100; whole-system measurement required before shipping.
  - Population-weighted recall by target (cross-fitted dev, adjusted by the measured 0.76 test/dev factor;
    conservative dev figure in brackets): 10 → ~25% (19%), 25 → ~37% (36%), 50 → ~45% (42%), 75 → ~55-65%
    (50%), 100 → ~70% (66%), 125 → ~71%, 150 → ~73% (71%), 175 → ~76%, 200 → ~78%, 225 → ~79%; the adjusted
    curve reproduces both test-measured points (today's L0 80.3% vs 80.0%, today's L25 87.1% vs 86.4%).
    Below 100 the curve rests on < 25 events and is lumpy.
  - Elbow: recall lost per halving of FPs is ~5pp from 700 down to ~175 per 10M, ~10pp from 175 to ~88, ~23pp
    below. 100-150 are indistinguishable within noise; 100 chosen as the round, strictest point before the
    cliff, with an 80-125 guard band.
  - Shifts on today's L0 policies: L100 +0.85, L25 +3.05, L1 +7.05 (log-linear extrapolation over +0.85..+4.6).
  - Float32 limit: 3 dev benign and 49 dev malware files score exactly 1.0f on some route; float32 spacing below
    1 is 6e-8; Scan compares f32 probabilities. One held-out dev FP persists at every shift up to +8 for this
    reason: the strict end needs logit-space decisions.
  - Scan's archive handling (`../scan/src/engine/pipeline.rs`): every member at any depth is scored on its own
    (`score_embedded_files`, no member cap), may be raised by rule findings (`apply_trait_floor`), and the
    archive takes the gravest of its own, its worst member's and adopted dependency verdicts. Benign npm
    packages (sample of 1,481): direct members median 12, mean 89, p90 177, p99 ~1,000.
- 2026-12-07: step 2, first half: the trait floor (`scripts/level_system_fp.py`). Scan raises a file to Hostile
  (reviewed trait, or confident crit-5s across 3 families) or Suspicious (confident crit-4s across 3 families)
  from cleave's findings alone, at every level. Ported to Python and replayed on stored reports; matches the
  floor verdicts Scan itself recorded on 99.3% of 4,000 recent files (23 crit4/crit5 arm swaps, 4 misses).
  - Model only, on test, for the dev-chosen shifts (frozen before reading test; not to be retuned on this):
    new L100 (L0 policies +0.85) 15 FP = 70 per 10M (95% ~39-116), recall 70.3%; new L25 (+3.05) 6 FP = 28 per
    10M, recall 36.6%. Both under target, as the ~25% dev caution predicts.
  - Floor on all 2.13M test benign reports: 263 Hostile, 1,765 Suspicious, but 74% of those reports are over 30
    days old and carry findings of rules since fixed. On the 585,779 test benign reports from the last 30 days:
    **14 Hostile = ~240 per 10M (roughly 130-400), 31 Suspicious = ~530 per 10M**; last 7 days alone 6 / 11 of
    212k (283 / 518 per 10M). Hostile by filetype: powershell 3, python 2, go_module 2, one each php, tar.xz,
    pe, crate, tar.gz, npm, whl. Recently scanned files may not be a random subset.
  - Consequence: the floor adds ~240 Hostile per 10M at every level, about 2.4x the L100 target and 3.4x the
    model's own L100 rate. System Hostile rate at new L100 ≈ 70 + 240 ≈ 310 per 10M; with Suspicious flags,
    ≈ 840. The floor adds 1-2pp recall at L100 (more at strict levels: L25 36.6% → 43.1%).
  - The floor must be part of the calibration: an honest L100 needs the floor's benign rate inside the budget
    (fix the trait FPs it fires on, and/or make the floor level-aware), and the published rate must say
    whether Suspicious counts.
- 2026-12-07: user decision: ignore the floor. Levels describe the model's decision only.
- 2026-12-07: step 3 implemented (uncommitted): `src/collimator/ladder.py`, `scripts/azoth_level_ladder.py` (runs after
  every policy search in the Makefile, no flag; ~9 min for 8 fold policy searches; `--held-out` caches margins),
  publish gate judges L25 + L100 (`--levels`), README level table, LEVELS.md rewritten, bundle default 100 via
  `config.json` (`DEFAULT_SEVERITY_LEVEL` and Scan untouched). Fallback cuts past a route's reachable score are
  written as never-fires. Phase 2 uses the merged L0..L25 sweep (the L25 entry alone cost 4.5pp at matched FPs);
  24 filetypes whose sweep holds a learned blend use their other entries.
  - Trial on a scratch copy of the 12-06 bundle (`out/level_plan/ladder_try`), validator ok. Test, read for the
    frozen ladder (population-weighted per 10M / corpus FP / recall): L25 19 / 5 / 33.6%; L100 48 / 13 / 66.1%;
    L250 207 / 39 / 78.1%; L500 497 / 75 / 81.1%; L1000 1,066 / 223 / 87.7%; L2500 3,181 (95% ~2,800-3,600) /
    879 / 92.3%; L5000 5,550 (5,100-6,000). Strict and middle levels at or under target; the loose end
    (L2500+) runs 10-27% over. Not adjusted on test.
  - Dev-only check of the fold-size scaling: raw held-out rates K=4 vs K=8 differ by 1.02-1.12x in phase 1 and
    1.11-1.27x in phase 2 (scaling predicts 1.17x), so the 7/8 scaling is right in phase 2 and not the cause.
  - Publish gate vs deployed: matched-FP recall 86.42% → 86.42% (same model, as it should be); level-for-level
    fails by design (L100 86.45% → 66.06%). First release needs the reviewed override.
- 2026-12-07, gates and triage:
  - Objective switched to the tail band (`src/collimator/tail.py`): mean recall at L10/L25/L50/L100, guards
    L250/L1000 and PR-AUC. Experiment metrics emit it (`tail_band_recall`, `recall_at_<L>_per_10M`), seed
    search selects on it, and each run saves `holdout_scores.npz`. `azoth_score_deployed.py
    --candidate-scores` (make `CANDIDATE_SCORES=`) adds a paired Poisson bootstrap.
  - Autocollie (`cmd/autocollie/tail_band.go`) decides on the band when present: the 95% interval must clear
    zero, the guards must hold, and it falls back to PR-AUC only when the band is saturated. Legacy records
    keep the old paths.
  - Publish gate judges the band plus guards, and checks that the ladder's L100 dev estimate is 80-125 per 10M.
  - `make triage-population`: the global top-X benign files by population-weighted FP impact across the band.
    On the trial ladder, 1,519 OOF benign files fire at ≤ L100. Of the top 100 by impact, mp3 has 68, go 14,
    github_actions 7.
  - Float32 saturation: not fixed yet. Planned as one coordinated change, see Open questions.
- 2026-12-07, research checks for continuous levels:
  - **Tract fallback:** none. `atomscan validate --offline` with debug logging loaded 231 of 231 members
    through the fast tree.
  - **ONNX raw scores:** with the post-transform set to `NONE`, onnxruntime outputs `[−z, z]`, and `sigmoid(z)`
    matches the shipped probabilities to 8e-8 (zip seed 42, 2,000 rows). Scan's fast tree keeps the binary
    margin in class 0 and applies the sigmoid last, so the raw score is in hand before it.
  - **Model number:** the feature spec `version` (26 today). Scan refuses newer specs, and manifest-gen
    validates every bundle against each release, so a bump keeps old Scans on old bundles.
  - **Tail shape** (generalized Pareto on the trial held-out L0-family margins, population-weighted):
    - from the 50th event (margin 0.15, ~236 per 10M): shape −0.07 (95% −0.56 to +0.22), exponential-like;
    - from the 100th: +0.53 (+0.16 to +0.90);
    - from the 200th: +0.11 (−0.01 to +0.24);
    - only one held-out benign file sits at the 1e-7 clip.
    - Decision: floor the shape at 0, so the tail can only err toward caution, and report it.
  - **Float32 exposure** (dev+test score table, best route per file):
    - exactly 1.0f: 5 benign, 98 malware;
    - within 1e-6 of 1: 7 benign, 469 malware (0.06% of malware);
    - within 1e-5: 7 benign, 41,962 malware.
    - So f32 matters only for cuts tighter than ~1−1e-6, the strictest levels. The five benign files at 1.0f
      cap L0 today. Whether logits separate them from the malware there is unknown until the rescore.
  - **Score tables already carry `score_space`** (`"raw"`), and several scripts refuse other values, so
    `"logit"` makes stale consumers fail loudly rather than misread the scores.

- 2026-12-07, Stage 1 implemented (uncommitted, collimator and Scan):
  - Scan scores in f64 log-odds (raw fast-tree margin; mean and median combined in log space) and decides on
    f64 margins. Bundles with a `level_curve` take their verdict from the curve; older bundles keep the grid.
  - Fixed before shipping: the curve's fallback had copied each route's own fallback cut, but collimator
    measures unpoliced filetypes with the general cut on every route; knots ran to L8.7M, past the u16 marker.
  - Scratch bundle (`out/level_plan/ladder_try`, staged copy): every route spec stamped v28; Scan loads it and
    `validate --offline` passes (8/8 benign fixtures); 6,391 parity cases agree.
  - Scan reads a never-fires hostile cut (> 1, which the ladder writes past a route's reach: 320 in the
    scratch config) as suspicious-only instead of logging an error and dropping the route.
  - A file with no traits can still be hostile on the model alone: the curve reads only route scores, the
    trait floor only raises, and only the opt-in `--llm` can lower a model verdict.
- 2026-12-07, bundle checks:
  - The first staging of a curve bundle failed validation on all 88 routes: calibration records the spec's
    sha256 and the stamp changed its bytes. Rewriting the spec as JSON would also have reformatted it. Hence
    the byte-level stamp with `spec_stamp.json`. Route spec versions vary (general is v20), and Scan uses the
    version only for validation and the reported model number, never to choose extraction, so raising it is
    safe.
  - `policy.margin` no longer turns +inf margins into 1.8e308 (`nan_to_num` replaced infinities too).
  - Tests that pinned float32 rounding (a score of 0.5 firing against a cut of 0.5000000001) now pin the
    shared f64 contract instead: it does not fire, in collimator or Scan. Production score tables are float32,
    so scores themselves are unchanged; only cuts lost their rounding. `azoth_calibrate_score_agreement.py`
    places cuts on float32 neighbours, so it now judges them on float32 scores.
  - The scratch bundle's README pairs the new dev rows with a test evaluation from the earlier staircase
    ladder (17:31, before the curve). The pipeline reruns the evaluation after the ladder; the one test
    confirmation waits for the rescore.
  - Full collimator suite: 2,140 pass; the 3 failures predate this work.
- 2026-12-07, Stage 2 code (uncommitted, collimator and Scan): one unit end to end, log-odds.
  - Producers write `logits` with `predict_logit` (calibrate, threshold scores, the OOF scorers, refresh
    specialists); `policy.table_logits` refuses a `scores` table. Policy JSON carries `"cut_space": "logit"`;
    Scan and the validator refuse a bundle without it (checked: the probability-era scratch bundle fails to
    load with that message). A cut that never fires is `null`; the sentinel one ulp above 1 is gone.
  - `quantile_severity_threshold` works on log-odds directly: no 1e-7 clip, no expit, and the L0 floor is one
    float32 step above the largest benign log-odds (saturation, the 2026-08-03 failure, cannot occur).
    `model_bounds.logit_bounds` replaces `probability_bounds`; its old 1e-6 slack in probability was ~2.6
    log-odds at the strict end and hid three L0 cuts (html, data_recovery, msi) that no score can reach. The
    ladder now writes those as null.
  - Scan keeps probabilities for display: a `Decision`'s cut and the diagnostic `Thresholds` band are
    `expit` of the log-odds cut.
  - `mislabeled_by_scope.py` reports log-odds scores and cuts; `probability` stays as a display field beside
    a new `logit` field. Threshold-report error rows carry `logit` instead of `probability`.
  - Not migrated (research, private artifacts): experiment holdout screens and `azoth_score_deployed.py`
    still compare probabilities (rank-based tail metrics, unaffected by the unit); recovery and comparison
    scripts that read `score_table.npz` fail on the missing `scores` key until someone needs them.
  - PIPELINE_VERSION 2: every receipt and score cache reruns. Scan's installed (probability-era) model is
    refused by this Scan build until the retrain.
  - Suites: collimator 2,140 pass (3 pre-existing failures); Scan all pass, clippy clean.
- 2026-12-07, unit and default decisions (user): levels per 100M ("Since 100M is our goal, let's switch to it
  now"); recall goal 84%, floor 80% only for a significantly lower false-positive rate. Implemented
  (uncommitted): see Progress. The default is the strictest grid level with dev recall >= 84%, which on the
  prototype curve lands near L4,000-5,000 per 100M, much looser than the earlier L100 per 10M (= L1000 per
  100M, ~70%). Default level moved into the bundle as the only source (user: "Should the default level be
  defined within the model? That seems like the right approach"). Suites: collimator 2,143 pass (3
  pre-existing failures); Scan all pass, clippy clean.
- 2026-12-07, dry run of the per-100M ladder (12-06 bundle converted to log-odds, cached K = 8 held-out margins,
  scratch copy; dev only, test unread): default **L5000** (fitted 4,982 per 100M, 105 events, dev recall 84.4%);
  the 80% floor is reached at **L3000** (80.9%, 0.60x the default's fitted rate: 40% fewer false positives for
  3.5pp of recall). L1000 62.1%, L2500 78.6%, L10000 88.1%. Measured from L2250 up; the tail fit below. Tail
  shape unconstrained −0.06 (floored at 0). Population coverage 97.3%. Validator passes. Dev recall here is
  the conservative dev figure; the retrain replaces all of it.
- 2026-12-07, "significantly" set (user): 1 recall point for 10% fewer false positives, down to 5 points below
  the goal. Implemented as a stepwise walk from the 84% level (see Goals and release rule). On the dry run's
  numbers: L5000 -> L4000 cuts 20% for 1.4pt (14%/pt, take), L4000 -> L3000 25% for 2.1pt (12%/pt, take);
  L3000 -> L2500 fails the trade (16% for 2.3pt, 7%/pt). Default: **L3000, 80.9% dev recall**. Floor then
  set to 77% (user); the dry-run default is unchanged, since the trade, not the floor, stops the walk.
- 2026-12-11, per-filetype offsets (`out/level_plan/offsets-20261211/`; deployed bundle's cached held-out
  margins; dev only, test unread). Nested 8-fold test, offsets fitted on 7 folds and shipped the ladder's way
  (base cuts moved, so a filetype's files can change phase), scored on the 8th at matched rates against the
  shared shift: L250 +6.1, L500 +5.3, L750 +3.6, L1000 +3.1, L1250 +2.6, L1500 +3.2, L3000 +3.3, L5000 +3.0
  recall points, 7-8 of 8 folds at every level. A 50-malware minimum per offset doubles the strict-end gain over
  none (L250 +4.0, 6/8) and keeps small filetypes (bz2 5 malware, cargo.toml 3) off the grid's edge; 200 adds
  nothing. The 12-06 rejection tested free per-level δs at the strict end on ~70 events. Rate honesty, the
  whole procedure run inside 7 folds and measured on the 8th (actual / claimed, geometric mean): offsets
  0.73-0.90 vs shared 0.65-0.95 at L750-L5000; no skew beyond fold noise (resolves ~20-30%). Ladder on the
  same margins: default **L500, 81.4%** cross-fitted dev recall (shared shift: L1250, 84.0%; collapse guard
  stops its L1000 step); L1250 86.6% vs 84.0%. 36 filetypes offset; largest ooxml/tar +1.5, batch +1.375,
  html/unknown +1.25. On by default (user). Also fixed: the ladder's summary crashed when the collapse guard
  stopped a step (KeyError fp_cut_per_point) after writing its outputs.
- 2026-12-11, offset guard. Unguarded offsets moved budget from small filetypes to large ones: out of sample,
  59 (filetype, level) pairs lost > 5 points against the shared shift (pkg_info -37 at L1500, ruby -26, crx -22,
  rust 18.6% -> 1.2% at L1250). Guard (above), nested 8-fold, against the shared shift: 10-point bound L500
  +2.1, L1000 +2.0, L1250 +1.5, L1500 +2.3, 18 pairs still > 5 points out of sample (worst cab -13 at L500);
  5-point bound +2.0 / +1.7 / +0.9 / +1.75 with a worse out-of-sample tail (ruby -22). Default 10. Ladder on the
  same margins: default **L1000, 84.4%** (shared: L1250, 84.0%); the chooser's collapse guard stops L750
  (static-lib 46% -> 5%). The move to L1000 costs rust (18.6% -> 1.2%) and python_bytecode (79% -> 49%): their
  malware is caught by the L25 sweep, which L1000 no longer reaches (shared L1000: 4.2%, 67.4%).
