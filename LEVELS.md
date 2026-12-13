# Severity levels: the shared Collimator, Azoth, and Scan contract

This is the FPR contract for Collimator's training and evaluation, Azoth's model bundles,
and Scan's CLI and API. See [LEVEL_PLAN.md](LEVEL_PLAN.md) for the calibration evidence
and [LEVEL_PLAN_CLI.md](LEVEL_PLAN_CLI.md) for relative presets and caller syntax.

## Definition

A level is a **false-positive rate per 100 million benign files, across the file population**: all file
types together, weighted by how common each type is.

- **L > 0:** the model targets about **L** of every 100,000,000 benign files. L100 is about 1 in 1,000,000.
- **FPR 0 (L0):** the fitted cut targeting **0.5 per 100 million**, half the FPR 1 target. Zero is
  the wire marker. Report this extrapolated target beside the observed results.

Each bundle records its recommended budget as `default_severity_level`. See the bundle's evaluation
for recall at that budget and at other operating points. Lower budgets are stricter.

A level describes **the model's decision for one file**. It does not include Scan's rule-based trait floor,
and it is not a per-scan or per-archive rate: an archive is flagged when any member is, so a package with
many files is flagged more often than a single file.

## How levels are set

`scripts/azoth_level_ladder.py` (pure logic in `src/collimator/ladder.py`) runs after every policy search:

1. Policy search fits two policy families per filetype on dev: the L0 entry and the L25 entry.
2. **One shared shift per level.** Every cut of a family moves by the same amount in logit space,
   `t → expit(logit(t) + δ)`. The ladder walks one path: the L0 family from strict down to unshifted, then
   that decision OR the L25 family loosening further. Per-filetype shifts overfit and are not used.
3. **Rates come from held-out data.** Dev is split into 8 folds by sha bucket; calibration and policy search
   are rerun on 7 folds and counted on the 8th, rotating through all. Counts are scaled by 7/8 for the
   smaller fit folds. This estimate ran about 25% above test on the 2026-12 models: conservative.
4. **Population weighting.** Each filetype's held-out rate is weighted by its share of a sample of hopper's
   unlabelled files (`population_mix.json`). Filetypes with fewer than 1,000 dev benign files are not
   measurable and are reported as uncovered.
5. Each budget maps to a point on the fitted rate curve. The strict end extrapolates with a generalized
   Pareto tail and reports its basis as `tail`. Scan reads the smallest firing marker from the curve
   and compares it with the caller's budget.

`level_ladder.json` records each level's shift, estimate, held-out events, recall and basis. Inputs are kept
as `route_policies.base.json` and `config.base.json`.

## Honesty rules

- **Test is never used to choose.** The locked test partition (sha bucket < 32) measures the frozen
  decisions once per bundle. Tuning against test outcomes would need fresh confirmation data.
- **The label is a target; the measurement is the claim.** Each bundle's README publishes, per level, the
  target, the dev estimate, its basis, and the test false positives with a 95% Poisson interval and recall.
- **Small counts are uncertain.** At FPR 100 a test partition with 2.1 million benign files expects about
  two false positives. At FPR 0 it expects about 0.01. Report the count and interval alongside the estimate.
- **Labelled benign files stand in for the population.** Mislabelled or unusual files, and file types with
  no dev data, are outside the estimate.

## Numerical limits

The continuous ladder uses log-odds margins in Collimator and Scan to keep the strict cuts distinct
when float32 probabilities would round to 1.

## What models optimize: the tail band

Training and autocollie share one objective (`src/collimator/tail.py`): **recall averaged over FPR 100, 250,
500 and 1000**. The publish gate judges the bundle's chosen default instead (see Gates). A single strict budget is sensitive to individual files, so the band
averages four nested operating points. On one file type's holdout a budget allows
`floor(FPR × benign / 100M)` benign files above the cut. Malware tied with the cut does not count.

- **Guards:** recall at FPR 2500 and 10000, and PR-AUC.
- **Reported, not optimized:** L0, L1 and L5. They are too noisy to choose on.
- **Seed search** picks the seed with the best band, with PR-AUC breaking ties.
- **Autocollie** promotes only when a paired bootstrap on the same rows puts the band gain above zero with 95%
  confidence and both guards hold. Each run saves `holdout_scores.npz`, and `azoth_score_deployed.py
  --candidate-scores` adds `paired_tail_band` to `deployed_on_same_data`. Where the band is saturated (both
  at least 0.999), PR-AUC decides under the same guards.

## Gates

- **Publish gate** (`scripts/check_azoth_regression.py`): judges each bundle's chosen default on its own
  locked test partition. The staged default's FPs per 100M must not exceed the deployed default's beyond Poisson
  noise (the deployed rate rescaled to the staged benign count, plus two standard deviations). Its recall must
  not fall by more than two standard errors (`--max-recall-loss` widens that), unless the FP rate improved beyond
  noise: then recall may fall to a floor of 77% (`--min-recall`). The ladder's dev estimate at the
  default must sit within 0.8–1.25 times its target. Recall at every documented FPR (the reference set plus the
  presets, as in the table above) is printed with its change from the deployed bundle, for context only. The gate
  verifies that the locked-test report matches the served FPR curve.
- **FP-count gate** (`AZOTH_BUDGET_GATE_ARGS=--fail-on-budget`, opt-in): checks served decisions at the
  bundle's default FPR, including fallback and benign-only file types. An exact FPR override is available to
  the gate. The gate checks observed counts against empirical allowances, not the population FPR itself.

## Historical research

[FP_CURVE_PROPOSAL.md](FP_CURVE_PROPOSAL.md) and [FP_CURVE_RESULTS.md](FP_CURVE_RESULTS.md) preserve earlier
estimator experiments. [METHODOLOGY.md](METHODOLOGY.md) defers to this contract for severity-level semantics.
