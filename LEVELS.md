# Severity levels: the shared Collimator, Azoth, and Scan contract

Updated 2026-12-07. This is the authoritative level definition for Collimator's training and evaluation,
Azoth's model bundles, and Scan's `-l` option and API. It replaces the per-pool allowance of 2026-11-01
(kept in git history); the evidence and the decision are in [LEVEL_PLAN.md](LEVEL_PLAN.md).

## Definition

A level is a **false-positive rate per 10 million benign files, across the file population**: all file
types together, weighted by how common each type is.

- **L > 0:** the model flags about **L** of every 10,000,000 benign files. L100 is about 1 in 100,000.
- **L0:** the most malware detectable with zero known false positives; always stricter than L1.

**L100 is the deployment default.** Lower levels are stricter; higher levels catch more malware for more
false positives. Rough scale on the 2026-12 models: L25 ≈ 37% recall, L100 ≈ 70%, L250 ≈ 80%, L1000 ≈ 88%,
L2500 ≈ 92%.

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
5. Each level takes the loosest point on the path whose estimated rate is within its target. Where fewer
   than 20 held-out events remain, the strict end is extrapolated log-linearly and flagged `extrapolated`.
   Levels nest (Scan sweeps every level up to the active one) and neighbouring levels differ.

`level_ladder.json` records each level's shift, estimate, held-out events, recall and basis. Inputs are kept
as `route_policies.base.json` and `config.base.json`.

## Honesty rules

- **Test is never used to choose.** The locked test partition (sha bucket < 32) measures the frozen
  decisions once per bundle. Tuning against test outcomes would need fresh confirmation data.
- **The label is a target; the measurement is the claim.** Each bundle's README publishes, per level, the
  target, the dev estimate, its basis, and the test false positives with a 95% Poisson interval and recall.
- **Small counts are uncertain.** At L100 the test partition (~2.1M benign files) sees about 20 false
  positives, so a release's measured rate moves ±40% from noise alone. Below about L10 test cannot confirm a
  rate at all.
- **Labelled benign files stand in for the population.** Mislabelled or unusual files, and file types with
  no dev data, are outside the estimate.

## Numerical limits

Scan compares float32 probabilities; near 1 their spacing is 6e-8. Cuts at the strictest levels (L0 to
about L10) sit within a few float32 steps of 1, and a few benign files score exactly 1.0, so no probability
cut excludes them. Those levels need decisions in logit space before they mean what they say.

## What models optimize: the tail band

Training, autocollie and the publish gate share one objective (`src/collimator/tail.py`): **recall averaged
over L10, L25, L50 and L100**. A single strict level is decided by a handful of files (L0 by the single worst
benign file), so the band averages four nested operating points instead. On one filetype's holdout a level
allows `floor(L × benign / 10M)` benign files above the cut. Malware tied with the cut does not count.

- **Guards:** recall at L250 and L1000, and PR-AUC, must not drop.
- **Reported, not optimized:** L0, L1 and L5. They are too noisy to choose on.
- **Seed search** picks the seed with the best band, with PR-AUC breaking ties.
- **Autocollie** promotes only when a paired bootstrap on the same rows puts the band gain above zero with 95%
  confidence and both guards hold. Each run saves `holdout_scores.npz`, and `azoth_score_deployed.py
  --candidate-scores` adds `paired_tail_band` to `deployed_on_same_data`. Where the band is saturated (both
  at least 0.999), PR-AUC decides under the same guards.

## Gates

- **Publish gate** (`scripts/check_azoth_regression.py`): judges pooled test recall across the band
  (L10/L25/L50/L100) and checks the guards: recall at L250 and L1000 must not fall by more than 0.2pp. FPs must
  stay within noise of the deployed bundle's, and the ladder's dev estimate at L100 must sit within 80–125 per
  10M. A stricter bundle may pass at matched FP counts. Test only confirms. The first bundle under this
  definition changes level meaning and ships only with a reviewed `AZOTH_ALLOW_REGRESSION=1`.
- **FP-count gate** (`AZOTH_BUDGET_GATE_ARGS=--fail-on-budget`, opt-in): reads each level's
  `target_per_million` (L / 10).

## Historical research

[FP_CURVE_PROPOSAL.md](FP_CURVE_PROPOSAL.md) and [FP_CURVE_RESULTS.md](FP_CURVE_RESULTS.md) preserve earlier
estimator experiments. [METHODOLOGY.md](METHODOLOGY.md) defers to this contract for severity-level semantics.
