# Relative presets and exact false-positive budgets

This is the CLI and API companion to [LEVEL_PLAN.md](LEVEL_PLAN.md) and
[LEVEL_PLAN_PLUMBING.md](LEVEL_PLAN_PLUMBING.md). It changes how callers
choose a policy and how results name it. It does not change how Collimator
chooses the bundle default or require retraining. The bundle remains the
authority for its recommended setting. L3000 in the examples is the
December 7 dry-run result, not a default to hard-code.

## Caller contract

| Intent | Scan CLI | Scan and Beamline v1 API |
| --- | --- | --- |
| Use the model's recommendation | `scan /bin/ls` or `scan -5 /bin/ls` | Omit both parameters, or use `level=5` |
| Go one step stricter | `scan -4 /bin/ls` | `level=4` |
| Go to the loosest preset | `scan -9 /bin/ls` | `level=9` |
| Target 0.5 false positives per 100 million | `scan -0 /bin/ls` | `level=0` |
| Pin an exact budget | `scan --fpr 3000 /bin/ls` | `fpr=3000` |

Use **level** for a preset from L0 to L9. Use **FPR** for the exact budget,
expressed as an integer count of false positives per **100 million benign
files**. The unit is unchanged. An FPR of 3000 per 100 million is 30 per
million. Bare numbers use the published unit in both interfaces. Supporting
unit suffixes later is optional and does not change that meaning.

The budget is a calibration target. It is not a measured false-positive
rate for a specific artifact, nor a promise about the combined behavior of
model, traits, reviews and outside sightings. Publish the observed rates,
uncertainty and coverage in the model's evaluation.

### Resolving presets

- L0 selects the bundle's fitted cut at 0.5 false positives per 100
  million, half the FPR 1 target. `--fpr 0` and `fpr=0` select the same
  cut. Report the fitted 0.5 target and observed counts separately.
- For L1 through L9, compute `round(default_fpr * level / 5)`. Each step
  adds or removes 20% of the **default** budget. Use integer arithmetic
  with a wide intermediate. For nonnegative integers this is
  `(default_fpr * level + 2) / 5` with integer division.
- When the default is positive, keep L1–L9 at least 1 so integer rounding
  does not accidentally select L0. Cap preset values at the model's
  supported maximum. Show the effective FPR even when rounding or the cap
  makes multiple presets equivalent. If a calibrated bundle defaults to
  zero, the proportional presets resolve to zero. An explicit positive
  FPR is how to request a looser budget on that bundle.
- An exact FPR is never rescaled or silently clamped. It accepts a whole
  number from 0 to 65535, the shared marker range. Above a particular
  model's range it cannot yield any model firings the model did not already
  emit at its maximum.
- The default suspicious ceiling uses the **effective** FPR and the model
  limit, following Scan's existing rule. Keep the historical reader
  behavior for legacy rows whose inputs cannot reconstruct that policy.

For a bundle whose default FPR is 3000 and whose maximum is at least 5400:

| Preset | L0 | L1 | L2 | L3 | L4 | L5 | L6 | L7 | L8 | L9 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Effective FPR | 0 | 600 | 1200 | 1800 | 2400 | 3000 | 3600 | 4200 | 4800 | 5400 |

## Compatibility and errors

- **Scan CLI:** remove `--level N` and the old argument-taking `-l N`.
  They were exact budget inputs. Update first-party scripts, service units,
  examples and release tooling to use `--fpr N` when preserving behavior.
  Give old invocations a targeted error, for example
  “Use `--fpr 4` to keep the old exact budget, or `-4` for preset L4.”
  Check collisions with existing short options and preserve the `--`
  end-of-options convention. Reject multiple presets and combinations of
  a preset with `--fpr`.
- **v1 API:** `false_positive_budget=N` remains an exact-budget alias for
  `fpr=N` throughout v1. Deprecate its spelling in docs. Accept only one
  of `level`, `fpr` and `false_positive_budget`. Reject conflicts,
  duplicate policy parameters, empty values, nonintegers, preset values
  outside 0–9 and FPR values outside 0–65535 with a 400. Apply the same
  rules to lookup and analyze and validate before dispatch. Explicit 0
  remains distinct from omission. Beamline's current 3000 limit rises to
  the shared 65535 limit when the downstream path supports it.
- **Defaults:** no policy parameter and L5 mean the same thing. A legacy
  stored record with no model policy uses 25 per 100 million, never the
  active setting from an old upload or the default of today's installed
  model. Explicit server configuration must be migrated and documented
  separately from the per-model recommendation. It must not be recorded as
  or silently replace the bundle default.
- **Manual thresholds and unknowns:** distinguish a modern result without
  a calibrated FPR policy from a legacy record missing metadata. Preserve
  a manual verdict's explicit class and omit unavailable FPR fields.
  An explicit FPR policy cannot reclassify an unmeasured manual verdict.
  Preserve pending, unanalyzed and unavailable states. Legacy fallback
  resolves a policy choice; it does not supply evidence that is missing.

## Results, storage and evidence

Use FPR names at the new interfaces, while keeping existing wire keys
readable during migration. “Level” in historical data continues to mean
what it meant when written.

| Proposed field | Meaning | Lifetime |
| --- | --- | --- |
| `default_fpr` | Bundle's exact recommended budget | Persist with the opinion, including explicit 25 or 0 |
| `max_fpr` | Largest calibrated budget of that bundle | Persist alongside the default |
| `fires_at_fpr` | Tightest calibrated budget where the model evidence fires | Persist as measured model evidence. Preserve old marker representations at compatibility boundaries |
| `effective_fpr` | Budget applied to this answer | Show in CLI diagnostics and analyzed API responses. Do not store as bundle metadata or add it to archived full JSON |

Keep the existing `config.json` `default_severity_level` as the bundle
source during this change. In the plumbing plan's proposed v8 stamp, use
`scan.default_fpr` and `scan.max_fpr` instead of names ending in
`severity_level`. Keep accepting old uploads carrying `scan.level` as
an active setting. New full JSON omits that setting. Hopper's storage
representation may keep its existing column names. Widen the marker
validation and storage range before emitting values above 32767.

The legacy `fires_at` field can represent a merged or policy-assigned
marker. Do not rename that value wholesale to `fires_at_fpr` or call it a
model measurement. Introduce the measured field from model evidence and
preserve the existing field's meaning for callers that still depend on it.
Keep source information and explicit classes for trait floors, reviews,
manual verdicts, ledger claims and dependency raises. A lookup may combine
those sources into its final severity without pretending that each source
has a measured FPR.

Hopper carries the original assigned class separately from the original
numeric marker. Scan marks an API answer as `severity_is_fixed` when an
assigned class or review settles it, so Beamline can report the caller's
effective FPR without recalculating that class. Scan's HTTP path uses the
server's analysis settings for interpreter admission and dependency
collection. The standalone CLI uses the bundle's recommended operating point
for those decisions. The caller's FPR grades the resulting model evidence
for the response, not the analysis job. Beamline shares HTTP analysis across
selectors and regrades compact responses on read. Both `full=1` and
`--format json-full` return the canonical analysis document, with the same
classes and evidence regardless of the caller's FPR. Use the compact
response for a decision at a requested FPR.

In particular, keep one ordinary uncorroborated sighting suspicious.
Place it 25% into the **bundle default's** suspicious band on the log
scale for display and ordering, as specified in LEVEL_PLAN_PLUMBING.md.
This is separate from the linear preset scale. Its placement is not a
`fires_at_fpr`, does not move with the caller's budget, and cannot
independently block or raise a parent package to hostile. Preserve review
precedence and the existing conviction bar for stronger evidence until
that policy is reviewed separately.

## Implementation and rollout

1. **Agree on fixtures before changing names.** Define shared behavior
   cases for omission, every preset, exact budgets, legacy fallback,
   rounding and saturation. Keep the same expected resolutions in Scan,
   Beamline and any reader that performs the calculation itself.
2. **Deploy compatible Hopper readers and ingestion first.** Accept the
   new optional v8 stamp fields before Scan sends them. Store them through
   root, member, dependency and refresh paths. Expose the metadata and
   evidence provenance in lookup, preserving old response fields. Perform
   the marker range migration before any writer relies on the new range.
   Follow the storage and corroboration work in LEVEL_PLAN_PLUMBING.md.
3. **Add Scan's selector and writer.** Route the CLI and HTTP parser through
   the same preset/exact-budget resolver. Fresh analysis resolves against
   the model it actually loads. Lookup and corpus reuse resolve against
   the record's policy, including on a mixed-model batch. Ensure local
   active settings remain available to grading for that run but stay out
   of archival full JSON. Update in-tree old flags and CLI help.
4. **Update Beamline lookup and analyze.** Stop resolving omission to 25
   in the parser. Forward the unresolved selection to Scan on fresh
   analysis. For lookup, apply it per artifact once its stored policy is
   known. Return the default and effective FPR for each analyzed row.
   Keep existing response status and severity semantics. Update API docs,
   landing page examples and client or stress fixtures. Start with
   `beamline.js`'s budget parser and response normalization, where today
   the default and ceiling are supplied before the record's policy.
5. **Preserve cache correctness.** Cache reusable evidence and bundle
   metadata, not the caller's resolved budget or rendered severity.
   Reapply policy per compact response on both hot and cold paths. Changing
   the requested FPR must not affect Scan's HTTP evidence collection, so
   exact, preset and omitted requests share the same analysis cache.
   Full responses remain canonical. Old cached records must retain their
   legacy fallback, and a new row must not inherit policy from a different
   scan or model.
6. **Align Prism and other readers.** Read stored policy for default views
   and preserve explicit policy overrides. Keep explicit class and
   provenance for non-model evidence. Check mixed-model members,
   indexed feeds and any downstream callers that still inject an L25
   fallback or advertise the old API maximum.
7. **Roll out and verify.** Readers should first accept both old and new
   records. Then enable the new Scan writer and selectors, followed by
   Beamline and other model-aware consumers. Compare a canary through
   fresh analysis, Hopper lookup and a Beamline cache hit before enabling
   model-aware behavior broadly. Deploying or retraining a model remains
   a separate operation.

## Acceptance criteria

- For default FPR 3000, CLI `-4`, API `level=4` and exact FPR 2400
  agree on resolved budget and model severity. Omission and L5 agree,
  and exact FPR 3000 agrees with the old API spelling under v1.
- Changing the fixture bundle's default changes the resolved preset but
  not an exact request. A batch with multiple defaults resolves each
  row independently. Legacy records use FPR 25, and stored explicit zero
  survives serialization, ingest and lookup.
- The upper cap, tiny defaults, default zero, special L0, explicit
  budget 65535, and invalid or conflicting input produce identical CLI
  and API behavior where the inputs have the same meaning.
- Fresh Scan responses, Hopper reads, Prism views and Beamline warm and
  cold reads agree on policy and evidence. A caller override is visible
  in the answer and absent from full JSON and Hopper's durable metadata.
- A lone sighting stays suspicious even under an exact budget looser
  than its placement and cannot block a parent. A measured hostile
  verdict or a review can still settle the answer independently.
