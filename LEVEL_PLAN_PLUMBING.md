# Carry the model's default level from Scan to Hopper and its readers

This plan covers the wire format, storage and readers for the bundle-owned
default in [LEVEL_PLAN.md](LEVEL_PLAN.md). It does not change how Collimator
chooses the default or require retraining. The wire spellings below follow
[LEVEL_PLAN_CLI.md](LEVEL_PLAN_CLI.md).

## Contract

| Value | Meaning | Where it belongs |
| --- | --- | --- |
| Bundle default | The model's `config.json` `default_severity_level` | v8 field `scan.default_fpr`, persisted with the atomscan opinion |
| Effective default | The recorded bundle default, or L25 for a legacy record | Resolved by readers. Absence and L0 are distinct |
| Active FPR | The operating point selected for this run, possibly by a preset or an exact FPR | Scan's runtime state. Omit from new full JSON and do not use historical `scan.level` as a default |
| `fires_at` | The level marker used to classify an opinion | Keep on each opinion. A model measurement and a level assigned by a floor, review or other policy have different provenance |
| `fires_at_fpr` | The calibrated model's firing point for this file | Persist with the atomscan opinion for lookup. Do not populate it from the merged verdict |

For a leveled result, write the bundle default even when it is L25 or L0.
Using the December 7 dry-run value from [LEVEL_PLAN.md](LEVEL_PLAN.md) as
an example, a bundle with default L3000 still emits
`"scan":{"engine":"…","ruleset":"…","default_fpr":3000,"max_fpr":65535,"at":"…"}`
when the caller runs with `--fpr 100`. A model without a calibrated level policy has no
default to emit. Manual thresholds do not turn an unmeasured verdict into a
measured one, even if the loaded bundle has a default.

For new records, also carry the loaded model's level limit as
`scan.max_fpr`. Readers need it to reproduce Scan's suspicious
ceiling, `min(model_max, max(500, 100 * budget))`, including when a caller
chooses a different hostile cutoff. Keep each legacy reader's existing
suspicious boundary for rows without policy metadata until a separate
compatibility decision changes it. Hopper and Prism historically used
different ceilings at L25.

For a default view or lookup, use an explicit caller budget when present,
otherwise use the result's bundle default, otherwise L25. Explicit zero is
valid. Prefer the stored class for a view that specifically shows what the
original run reported, or for a manual verdict with no comparable marker.
A standard default view may legitimately show a different class than a scan
run with an override. Do not use the original class as a proxy for that
view's default operating point. Keep review precedence and unknown states.

## One uncorroborated sighting

A single ordinary sighting, without independent corroboration, is suspicious
on its own and does not block or raise a parent package to hostile. Independent
model, review or other evidence can still make the artifact hostile.

For display and ordering, place the sighting 25% of the way through the
model's default suspicious band on the log scale, matching Scan's geometric
placement convention. Let `first = default + 1` and let `ceiling` be Scan's
suspicious ceiling at that default. When the band exists, use
`round(first * (ceiling / first)^0.25)`, clamped to the band. Compute the
edges in a wide integer type. If the model has no suspicious band or the
edges cannot be established, keep the explicit suspicious class without
inventing a placement.

Keep this placement separate from measured `fires_at`. It is set by the
bundle default and does not move with the active level or a lookup override.
An explicit budget can reclassify model evidence but cannot turn the synthetic
placement for a lone sighting into a block. Keep legacy level-only responses
compatible while readers adopt the separate evidence and placement fields.

## Implementation order

1. **Hopper accepts and stores the policy.** Add optional unsigned 16-bit
   fields to the v8 stamp in `scanresult/scanresult.go`. The strict header
   decoder requires this receiver change before Scan emits the new fields.
   Keep accepting old `scan.level` uploads. Store the new fields in the
   atomscan opinion summary for each judged file, including members and
   separately uploaded dependencies. Include them in the equality and
   refresh paths in `store/write.go` so a policy-only update is not lost.
   Expose nullable policy metadata on the stored record and lookup response
   as well as in the opinion summary. Keep L25 fallback in the read path.
   Leave historical rows untouched, and never fill the default from their
   active level or from the currently installed bundle.
2. **Make Hopper accept the full marker range.** Widen PostgreSQL
   `verdicts.fires_at` from `smallint` to an integer constrained to
   `-1..65535`, leaving null valid. Update the validator, write and fill
   casts, and search for narrow casts in related legacy or migration paths.
   Test an upgrade from the existing schema and account for the lock or
   rewrite on the production table before rollout. Include 32767, 32768 and
   65535 in the tests.
3. **Scan writes the policy from the loaded model.** Retain the bundle
   metadata on `Model` and pass it through the v8 builder for CLI full JSON
   and Hopper uploads. Cover roots, archive members, standalone dependency
   uploads and deferred LLM re-emission. Old deferred payloads should still
   decode with missing metadata. Replace the public v8 `scan.level` field
   with the new policy fields and update `docs/JSON.md`. Check all existing
   full JSON consumers before dropping the field.
4. **Fix Scan's internal and API assumptions.** Replace the hard-coded L25
   reference band in `engine/verdict.rs` with the loaded bundle's policy.
   Keep the active level for immediate classification. Check policy-assigned
   markers from trait floors and LLM changes under different overrides. Where
   one marker cannot express both outcomes, preserve provenance and the
   explicit verdict rather than manufacturing a model measurement. Verify
   that served analysis without an override uses the loaded default and that
   lookup can use the stored record's policy, including on cache hits and
   adopted records. Keep explicit server and request settings distinct from
   the stored model default.
   In deployed decisions, an assigned or unmeasured class is carried
   independently of `fires_at`. A tighter independent raise can still
   change the answer. Reusing a verdict resolves CLI presets against that
   verdict's saved policy rather than the currently installed model.
5. **Prism reads the policy per result.** Pass it through the catalog
   envelope, member classification and SHA lookup. Use each member's own
   policy if its verdict is from a different scan. Keep a missing API budget
   unset until the record has been loaded, and keep an explicit L0. Review
   confidence and color labels that describe L25 or L50 as the default.
   Replace constant-sync tests with shared behavior cases. Check the
   advertised explicit budget range in Prism and Beamline against Scan's
   0–65535 range so callers can request the published default explicitly.
6. **Align Hopper's default-policy queries and downstream readers.** Audit
   current verdict-store readers and the legacy Go, PostgreSQL and SQLite
   paths in Hopper. Update paths that promise classification at the record's
   default, including class filters, review queues and indexed derived
   classes where applicable. Keep fixed triage or export cutoffs explicit
   where they represent deliberate operating policy. If a maintained
   indexed class changes, keep the indexed fast path for the per-record
   default and a separate path for a caller override, including L0. Test the
   query and backfill on a mixed set of old and new records. Audit Beamline
   and Promoter for code or docs that inject L25 or a fixed suspicious
   ceiling, and preserve explicitly configured consumer policies.

   The verdict store's default feed, Fallout, and time-windowed review queues
   use the merged atomscan opinion at its recorded FPR, preserving explicit
   policy-assigned classes and review precedence. An expression index serves
   the default non-benign feed without rewriting existing verdicts. Explicit
   overrides take a separate path and can be zero. Floor and LLM work queues
   retain their original admission rules. The old PostgreSQL and SQLite
   `litmus_result` paths consume historical envelopes, not v8 uploads, and
   retain their legacy policy. Promoter uses the model default unless pinned
   and applies a pin locally when it reads the canonical full report from
   either Postdoc or the CLI scanner. Its requirement for a never-firing
   artifact before automatic promotion does not change.
   Policy-only uploads invalidate lookup caches for affected roots and
   members, even when the merged marker and class are unchanged.

## Policy decisions before switching reader behavior

- **Stronger corroboration and dependency raises.** Keep the existing
  conviction bar for stronger or independent evidence until its policy is
  reviewed separately. Do not compare the old ledger rungs directly against
  the new bundle default. Trace both direct and rolled-up lookups, including
  code that currently gates model raises on the stored active-run class.
  Keep review precedence. Before changing the stronger tiers, compare new
  direct and inherited blocks separately on recent lookups.
- **Width of the suspicious band.** The current Scan formula can cover the
  entire calibrated range above the hostile cutoff. Record enough metadata
  for readers to match Scan, and review the size of that band separately
  before changing the policy.
- **Public API budget limits.** The stored default must work when clients
  omit the budget. Confirm whether Prism and Beamline widen their explicit
  budget limits in the same release, or document a deliberate narrower limit.

## Acceptance and rollout

Local compatibility checks cover Scan's canonical report under two FPR
overrides, Hopper's parser and store, Prism against both its pinned Hopper
client and the updated local Hopper checkout, and Beamline's shared-cache
response grading. Prism uses Hopper's crit-4 feed finding to recognize weak
sightings across both client versions.

The local producer-to-reader canary used a real Scan build and a synthetic
bundle on disposable PostgreSQL. Scan reported `default_fpr: 3000` and a
measured marker of `1000` with a caller FPR of `100`, without persisting the
caller setting. Hopper's v8 parser, store and lookup kept those values.
Prism's HTTP lookup read hostile by default and suspicious at `?fpr=100`.
Separate PostgreSQL tests covered the default expression index, explicit
zero on re-upload, review, and member raises. The post-deployment live
canary is still pending.

- Run a full producer-to-reader test with a bundle default of L3000,
  `fires_at=1000`, and an active override of L100. The full JSON carries
  L3000, Hopper retains it, and an ordinary Prism lookup reads hostile.
  An explicit lookup at L100 reads suspicious under a model whose ceiling
  includes L1000. The override used for production does not become policy.
- Cover explicit defaults L25 and L0, manual thresholds, no policy, legacy
  records with and without an old active level, and a ceiling bounded by
  the model. Verify default and explicit reads in the same dataset, including
  mixed-model members, raised and reviewed results, and a policy-only
  re-upload. Results from the old and new producers must coexist without
  backfilling a guessed model policy.
- Test one uncorroborated sighting with the same bundle under two different
  caller budgets, including one looser than the displayed placement. It
  stays suspicious on its own, keeps the same placement, does not replace
  measured `fires_at`, and cannot raise a containing or referring package to
  hostile. Cover an empty suspicious band and independently hostile evidence.
- Deploy the compatible Hopper parser and storage first, with the range
  migration on the writer and its read replicas before any result can
  exceed 32767. Build the default verdict expression index on existing
  replicas as well. Then deploy Scan's writer and compatible readers.
  Verify a canary upload through Hopper lookup
  and Prism before enabling model-aware default classification broadly,
  including any changes to indexed queues or corroboration.
