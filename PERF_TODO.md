# Performance to-do

The 2026-12-04 nightly was stopped at 08:24 after the three general models finished
(receipts `prod-general.json`, `fold-a-general.json`, `fold-b-general.json` under
`out/nightly/resume/4764e7b6.../11581400621/`). Stage receipts depend on `PIPELINE_VERSION`, the
hashes of every `model-configs/**/*.json`, the command, and `EXP_`/`AZOTH_`/`COLLIMATOR_`
variables whose names do not contain MEM, WORKER, THREAD, PARALLEL, CONCURRENT, CHECKPOINT or
RESUME (`scripts/azoth_checkpoint.py:78`). Code edits and memory/worker settings do not
invalidate them; editing a model config does.

Work proceeds one stage at a time: examine what the run showed, plan, implement in
`/home/t/src/collimator-perf` (a copy of this tree with a baseline commit), test, then bring
the change here.

## Stage plan A: general models (stages 0-2), measured 04:00-07:34 (3 h 34 min)

| Step | Time | Lost to |
|---|---|---|
| Listing | 04:00-04:38 (37 min) | one query, one process |
| Production extraction, 17.2M rows | 04:40-06:40 (2 h) | per-task spec copy; 24 workers fixed; memory budget cuts; shares the machine with a fold extracting the same rows |
| Fold A extraction / fit | 04:40-05:40 / 05:40-05:55 | same; its fit cut production's extraction to 5-9 workers |
| Fold B extraction | 05:56-06:59 | same |
| Production fit waiting | 06:40-06:59 (19 min) | ceiling 144 less fold B's extraction |
| Production fit | 06:59-07:24 | 5 min 46 s of it in the single-threaded row gather |
| Fold B fit waiting / fit | 06:59-07:24 / 07:24-07:34 | queued behind production's fit (121 + 70 GiB > 168) |

Changes, in the order I would make them:

1. **Spec once per worker** (`features.py`). Written in `collimator-perf`; +20% to +42% in three
   A/B runs, identical output under one snapshot. Needs the existing extraction tests run.
2. **Listing in id ranges** (`data.py`, `COLLIMATOR_CORPUS_PASS_WORKERS`, default 8). Written in
   `collimator-perf`, not yet tested there; the experiment gave 5x with identical rows.
3. **Memory rules**: ceiling 164; no halving while the other chain holds a fit reservation;
   budget recheck every 5-10 s; kernel-available stop line 4 GiB. Not written.
4. **Elastic workers for the general extraction.** Not written; only useful after 3.
5. **Extract once, share with the folds** (decision needed, see below). Not written.

Finding that bears on 5, from comparing the cached matrices of this run on the rows they share:
fold A's 1,251,046 test rows have features identical to production's (both extracted
04:40-06:40). Fold B's 1,250,063 test rows (extracted 05:56-06:59) differ from production's on
21,267 rows (1.70%), 423,305 cells. Only 1,096 of those rows had their own report rewritten
after 04:40. The differing rows are mostly containers (npm 5,823, go_module 3,422, tar.gz 3,145,
zip 2,061, crate 1,284) and the differing features are aggregates over findings
(`struct:finding_count_log`, `formula:complexity_ratio`, `struct:packaged_capability`,
`agg:notable_*`). That points at member reports changing in the live database while the run
was extracting, not shown directly. It would also explain the 0.5-0.66% score differences
between identical stage 6 runs seen on 12-03. Consequence today: a fold model and the
production model can be trained on different features for the same row, depending on when each
happened to read it. Extracting once removes that and two hour-long extractions.

Expected general stage after 1-4: roughly 2 h 15 min; with 5 as well, roughly 1 h 45 min.
These are estimates from the per-step measurements above, not a measured run.

Work to do after the 2026-12-04 nightly finishes. Do not edit `src/collimator/data.py` or
`features.py` while a nightly is running: the corpus-pass cache key and the vocabulary identity
include those files, so an edit makes every later stage redo its passes.

## 1. Run the corpus listing pass in parallel id ranges

**Goal:** cut the full listing pass from about 38 minutes to about 8.

**Why:** the first step of the nightly lists every labeled row in one query read by one process.
On 2026-12-04 it took 2,240 s (04:00:29 to 04:37:50) for 17.5M rows, with the machine over 90% idle.

**Measured** (experiment in `/home/t/src/collimator-listing`, run beside the nightly, so noisy):

| Run | Rows | Time | Rows/s |
|---|---|---|---|
| Serial, one slice | 3.14M | 360 s | 8,700 |
| 8 workers, same slice | 3.14M | 71 s | 44,000 |
| 8 workers, second slice | 4.37M | 96 s | 45,000 |
| 16 workers, third slice | 4.02M | 147 s | 27,000 |

- Under one exported snapshot, ranged and serial output were identical (633,871 rows, same digest).
- About two thirds of the serial time is Postgres and report transfer, one third Python decoding.
- The full pass plans a sequential scan of all 284M `samples` rows plus a 27M-row sort; a range
  query uses `samples_pkey` and needs no sort.
- 16 workers was not shown to help (different, colder slice; uneven ranges). Default to 8.

**Implement** in `src/collimator/data.py`:

1. Add `id_range: tuple[int, int] | None` to `_corpus` (`s.id > lo AND s.id <= hi`). The scratch
   copy `collimator-listing/src/collimator/data.py` already has this change.
2. In `_stream_corpus_uncached`, when the database is PostgreSQL, the pass is pinned (`max_id > 0`),
   has no `limit`, and no `file_types`:
   - open an owner connection (repeatable read) and take `pg_export_snapshot()`, unless
     `COLLIMATOR_PG_SNAPSHOT` is already set, in which case reuse that one;
   - get range boundaries with one quantile query over labeled ids (about 15 s, see below);
   - run the ranges in a process pool, each worker importing the snapshot, and yield the
     ranges' rows in range order so the output stays in id order;
   - keep the owner connection open until every worker has imported the snapshot.
3. Worker count from `COLLIMATOR_CORPUS_PASS_WORKERS`, default 8, `1` meaning today's serial path.
   The name must match `_RESOURCE_SETTING` in `features.py` (it contains `WORKER`) so it stays
   out of the vocabulary identity. Remember the standing rule: do not set or unset it in the
   service environment between a run and its resume.
4. Sum the per-range drop counters into the one "corpus pass (...)" log line the nightly prints.

Boundary query (64 ranges gave even enough work for 8 workers):

```sql
SELECT percentile_disc((SELECT array_agg(g/64.0) FROM generate_series(0,64) g))
       WITHIN GROUP (ORDER BY id)
FROM samples WHERE label IN ('bad','good') AND id <= :max_id;
```

**Verify:**

- `collimator-listing/check.py FIRST COUNT` pattern: ranged against serial under one snapshot,
  equal row count and digest. Add a unit test on SQLite that the fallback path is unchanged.
- Time a full pinned pass once, serial and ranged, on a quiet machine.
- Editing `data.py` changes the pass cache key, so the first nightly after the change recomputes
  every pass; compare timings from the second nightly, not the first.

**Open questions:**

- The per-route passes in the specialist suites (about 44 per suite, shared through the pass
  cache) could use the same split. They filter by file type and use `samples_labeled_route`,
  so measure one large route (archives) before extending it.
- Load on storage shared with the logical-replication apply workers: 8 readers for about 8
  minutes. Postgres parallel query is off by default for this reason (`PG_PARALLEL_WORKERS`).

## 2. Larger option: keep risk and the stub/filler flags in hopper

The listing pass ships roughly 40 GiB of compressed reports to read a risk score and two flags
from each. Columns for those would remove the transfer and the decoding. Needs a hopper schema
change and a backfill; decide separately.

## 3. Use the memory the nightly is allowed (target: run down to 4 GiB free)

**Measured 2026-12-04 about 05:35, general-model extraction, two chains of 24 workers:**

| Term | Value |
|---|---|
| Nightly cgroup anonymous memory | 88 GiB (workers 63, two parents 24) |
| `COLLIMATOR_MEM_CEILING_GB` | 144, so 56 GiB of allowance unused |
| cgroup `MemoryHigh` / `MemoryMax` | 168 / 172 GiB |
| Host `MemAvailable` | 29 GiB; ZFS ARC 64 GiB (at `c_max`, 56 reclaimable) |
| Worker anon: mean / p90 / max | 1.26 / 1.75 / 2.0 GiB |
| Planning figure (1.25 x max) | 2.4-2.8 GiB per worker |

The budget was below 24 in 56 of 77 updates while the machine was 68% idle. The binding term is
the ceiling: 56 GiB spare, halved by `COLLIMATOR_MEM_SHARES=2`, less a growth reservation of
(plan - held) for each running worker, about 29-43 GiB per chain. The reservation assumes every
worker reaches 1.25 x the largest at once; none did.

**Changes, in order of value** (all are settings; apply between runs, never between a run and
its resume, and do not edit `scripts/nightly.sh` while it is running):

1. Raise the ceiling to 164 (`MemoryHigh` 168 less the 4 GiB floor): `default_ceiling` in
   `scripts/nightly.sh`.
2. Set `COLLIMATOR_MEM_MIN_AVAILABLE_GB=4` (default 8): admission stops when kernel-available
   memory, not counting ARC, falls below it.
3. Export `COLLIMATOR_MEM_WORKER_QUANTILE=0.9` for training too. Small gain here (plan 2.4 -> 2.2),
   since workers are close in size.
4. Shrink the growth reservation: reserve growth for the share of workers above p90 only, or
   lower the margin from 1.25 to 1.1. This is a `features.py` change
   (`clamp_workers_to_available_ram`, `_ObservedWorkerMemory`) and needs a test for the
   over-commit path.
5. Let the general fit use elastic workers, so freed memory becomes more than 24 workers.
6. Shorten `_WORKER_BUDGET_REFRESH_SECONDS` from 30 to 5-10 s. Required with item 2: 48 workers
   can add more than 4 GiB between two 30 s checks.

**Done 2026-12-04 05:42:** live ZFS ARC maximum lowered from 64 to 40 GiB
(`echo 42949672960 | doas tee /sys/module/zfs/parameters/zfs_arc_max`). ARC shrank to 38.7 GiB
within 20 s and host `MemAvailable` rose from 29 to 87 GiB. This is a runtime value and is lost
at reboot: `/etc/modprobe.d/hopper-storage-zfs.conf` says 32 GiB (34359738368). Set that file to
42949672960 if 40 GiB is to be the boot value too.

**Limits to respect:**

- Items 1 and 2 go in together with item 6, not before it.
- The ARC still shrinks slowly under pressure; the 40 GiB cap leaves about 32 GiB reclaimable
  above `c_min` (7.8 GiB). Watch ARC hit rate and Postgres read latency in the next run.
- Check `memory.events` (`high`, `oom_kill`) of `azoth-nightly.service` after the first run with
  new settings; all were 0 at 05:35 on 12-04.

## 4. Found during the 2026-12-04 run

- **General-model extraction is fixed at 24 workers per training.** Elastic sizing is only
  switched on by `scripts/azoth_specialist_suite.py`; the machine was about 75% idle during
  the general extraction. Enable it for the general fit too.
- **Killed runs leave pool workers behind.** `MetadataExtractionPool` workers survive a killed
  parent and hold about 4.7 GiB each; 119 of them delayed this nightly from 02:00 to 04:00.
  Make workers exit when the parent dies (for example `PR_SET_PDEATHSIG` in the initializer).
- **A chain that is fitting starves the other chain's extraction.** At 05:40 fold A's general fit
  was admitted with a 69.5 GiB reservation (accurate: it held 17 GiB at 05:44 and 63 GiB by
  05:48, during LightGBM dataset construction). Production's
  extraction budget fell from 24 to 6 workers and climbed back one worker per 30 s, with 93 GiB
  available on the host and the nightly at 55 of 144 GiB. Two causes stack:
  `ram_headroom_gb` subtracts the whole unspent reservation, and `COLLIMATOR_MEM_SHARES=2` then
  halves what is left, although the other chain's share is already covered by its reservation.
  Fix: do not halve while the other chain holds a fit reservation.
- **One-minute memory stall as the fit grew.** At 05:47 the nightly logged
  `PRESSURE ... memory stalls=30.9% of interval` at 71 of 168 GiB with 70+ GiB available on the
  host; no reclaim was running 60 s later. Seen once; note the time if it recurs.
- **Budget recovery is one worker per 30 s.** After a cut the pool needs about 9 minutes to get
  from 6 back to 24. Covered by the faster refresh in section 3, item 6.
- **General-model features are extracted twice for every row.** Production and both folds use
  the same frozen vocabulary file (`model-vocabularies/general/c09202a8....json`, 128,071
  features), and fold A's rows plus fold B's rows are exactly production's train and test rows
  (8.6M + 8.6M = 14.7M + 2.5M). Fold A's extraction took 60 min (04:40-05:40) and fold B's
  started at 05:56. Candidate: extract once with all workers, then build each fold's matrices by
  selecting rows from production's. Estimated saving about 30 min of wall-clock and half the
  general-stage database load. Unverified: that a row's features do not depend on which run
  extracts it. Check by comparing rows of `out/cache/experiment/azoth/matrix_3343f038314771e2.npz`
  (fold A) with production's cached matrix from the same night. Does not apply to specialist
  routes, whose vocabularies are discovered per fold.
- **Every extraction task carries the whole feature spec.** `extract_partitioned_from_db`
  puts `spec` in each task tuple (`features.py:8661`). For the general model that is 10 MB per
  task (19 ms to pickle in the parent, 14 ms to unpickle in the worker, against 2 KB without it),
  about 100,000 tasks for production. Workers already get the spec from the pool initializer
  (`_worker_spec`), and `features.py:6978` shows the `spec is None` pattern in another path.
  Observed at 06:05: an extraction parent (pid 28079, fold B) at 96% of one core with its `QueueFeederThread` in
  `ForkingPickler.dumps` in 6 of 8 samples; 7 of 13 sampled workers waiting to receive a task.
  A/B in `/home/t/src/collimator-listing` (`extract_bench.py 50 24`, 252,396 rows, 24 workers,
  beside the nightly): per task 812 and 663 rows/s, per worker 971 and 870 rows/s, so +20% and
  +31%. That slice has heavy rows (about a third of the nightly's rows/s), so the fixed per-task
  cost is a smaller share there than in the nightly. Output equality shown under one exported
  snapshot (`same_snapshot.py 50 16`, 40,000 rows): identical digest and nnz, 1,084 against
  1,544 rows/s (+42%). Without a shared snapshot the digests differ run to run because the live
  database changes.
  Check the other pools that pass `spec` per task (scoring in stages 3, 6 and 7).
- **Production's general fit waited for memory it was allowed to have.** Extraction finished at
  06:39:50; the fit then logged `fit waiting BEFORE allocation: needs 121.4 GiB additional,
  ~100 GiB headroom` every 30 s while the machine was 8-15% busy and the host had 100 GiB
  available. Headroom was the 144 ceiling less the 35-40 GiB fold B's extraction held. With the
  ceiling at 164 (section 3, item 1) the fit would have been admitted at once. Record the total
  wait from the log when it ends. Also at that point the parent bottleneck above was absent
  (parent 16%, workers 71% busy): it depends on how heavy the rows in the current id range are.
- **Measured general-stage timeline, 2026-12-04:** listing 04:00-04:38; production extraction
  04:40-06:40 (17.2M rows, 2 h, sharing the machine with a fold); fold A extraction 04:40-05:40,
  fit 05:40-05:55; fold B extraction 05:56-06:59. Production's fit waited 1,151 s (06:39:50 to
  06:59:01) for fold B's extraction to release memory. Fold B's fit (69.5 GiB) then waits for
  production's (121.4 GiB): together they exceed the 168 GiB cgroup limit, so the two fits run
  one after the other. Compare each fit's `VmHWM` with its reservation to see whether the
  estimates could be tightened enough to overlap them.
- **Each fit starts with a slow single-threaded row gather that the log reports as memory
  pressure.** `train.py:533` (`X[tv_idx]`, then `X[holdout_idx]`) does scipy fancy row indexing
  in shuffled order over the disk-mapped matrix (`matrix_store.py:45`, `np.memmap` of
  `out/cache/matrix-scratch/...`, 42 GiB for production). For production's fit it ran from
  06:59 past 07:03 on one core while the machine was 96% idle, growing about 6 GiB of anonymous
  memory per minute. The nightly logged `PRESSURE ... memory stalls` of 57, 43, 30, 22, 22 and
  61% in consecutive 30 s intervals (and 31% at 05:47 for fold A) with 74 GiB free on the host
  and no cgroup `high`/`max` events. In one 20 s sample the nightly cgroup had 29,700 major
  faults, 5.5 GiB of file pages refaulted and 7.5 GiB scanned, so mapped matrix pages are being
  evicted and read back during the gather. Not explained: why pages are evicted with that much
  memory free (no ancestor cgroup limit binds; one NUMA node; `zone_reclaim_mode=0`).
  Candidates, results unchanged by either: read the mapped arrays into memory before indexing
  (the fit already reserves room for it), or gather with sorted indices and reorder afterwards.
  Measure the gather on its own before choosing.
- **Tested and rejected: more LightGBM threads for a lone fit.** `threads_bench.py` in
  `/home/t/src/collimator-listing`, nightly's general parameters, 30 trees, real matrices, run
  beside the nightly (64 physical cores, 128 hardware threads):

  | Threads | 2.5M rows, s/tree | 1.25M rows, s/tree (two rounds) |
  |---|---|---|
  | 16 | 0.95 | 0.50, 0.72 |
  | 32 | 0.96, 0.70 | 0.37, 0.60 |
  | 64 | 0.91 | 0.48, 0.58 |
  | 96 | 0.58 | 1.69, 1.76 |

  No consistent gain past 32, and 96 was three times slower once the other chain was busy
  (load average 107). The model also differs by thread count (same hash for the same count,
  different across counts), so changing it changes the bundle. Keep 32.
- **Fold B's fit start, sampled every 5 s (07:23:58-07:26:54).** Admitted after waiting 1,472 s
  for production's fit. Memory-stall time grew 38.8 s in the 90 s from 07:24:23 to 07:25:53
  with no reclaim (`pgscan`/`pgsteal` flat) and only 2 major faults; the file was read in during
  the first 25 s (16,000 major faults, 21 GiB). System-wide `compact_stall` rose by about 8,800
  and `thp_fault_fallback` by about 50,000 in that window (transparent huge pages are `always`,
  defrag `madvise`). So for this fit the stall is not disk thrash; huge-page compaction is the
  remaining suspect, unconfirmed because those counters are system-wide. Production's larger
  gather did show refault thrash. Test the gather in isolation with THP on and off.
- **Specialist discovery reads every report for a score floor of 0.** `azoth_specialist_suite.py`
  passes `min_score=data.MIN_SAMPLE_SCORE` (lines 1192 and 1636), which is 0, not `None`.
  `_corpus` switches to `scores="all"` whenever `min_score is not None` (`data.py:846`), so each
  filegroup pass fetches, decompresses and parses every report, benign included, to apply
  `score < 0`, which drops nothing. All 11 production discovery passes on 12-04 logged
  `scores=all`: 1,096 s of pass time in total (07:24-07:31), the largest 416 s for 2.57M rows
  and 308 s for 1.24M. The comment above `MIN_SAMPLE_SCORE` already says only a floor above 0
  should read every report. Fix: treat a floor of 0 or less as no floor. Check first that the
  kept rows are identical (stub and filler drops use reports of unscanned rows in both modes).
- **Discovery runs in threads of one process.** The suite's `discovery_N` threads decode reports
  under the GIL (suite process at 130% CPU, machine 4% busy at 07:35 after fold B's fit ended).
  A second whole-corpus pass (`_eligible_filetypes`, line 463, different arguments from the
  general listing so not shared through the pass cache) had been in one `FETCH` for 11 minutes
  at 07:35. The id-range split in section 1 applies to it directly.
- **Fold B general: fit 07:23:58-07:34:24.** Whole general stage 04:00-07:34 (3 h 34 min).
- **Largest idle stretch so far: the whole nightly waits on one listing in specialist discovery.**
  From 07:35 to at least 08:16 the machine was 96-97% idle. Production's suite sat in
  `_eligible_filetypes` (`azoth_specialist_suite.py:463`, called from `_targets` line 1622 with
  `min_score=None`, `scores="none"`): one `FETCH` cursor open since 07:24, one Python thread at
  97% CPU. Fold A's suite waits on the same pass through the pass-cache lock. It ended at
  08:16:15 after 3,121.6 s. It is NOT the general listing's rows: it reads every partition
  (20,016,183 rows) where the general listing reads train and dev (17,513,095), so it cannot be
  answered from that saved pass. (An earlier version of this entry said it could; that was
  wrong.) Fix: run it in id ranges (section 1; the scratch-tree ranged pass already covers
  unfiltered passes like this one), or derive the eligible file types from a cheaper per-type
  count that does not read reports.

## 5. Status 2026-12-04 afternoon (everything below is uncommitted in this tree)

Applied here and tested (218 tests across the touched areas):

- **General stage:** listing in id ranges; spec once per worker; elastic extraction; one cohort
  extraction shared by production and both folds (`shared_matrix_<key>` under `EXP_CACHE_DIR`).
  At a 3% sample the three general models take about 5 min (11-13 min on 12-03).
- **Memory:** ceiling 164, scope 168G/172G, stop line 4 GiB of host-available memory; extraction
  ledger (`extraction.json` in the fit resource dir) replaces the static halving. First version
  over-booked (77 GiB booked for 40 held); fixed: memory holds 16 per run against 35 in 20 min.
  UNTESTED at full size: 168G + Postgres 40 + ARC 40 is nearly the whole host.
- **Workers exit with their parent** (`worker_guard.exit_with_parent`).
- **Route memory peaks exclude elastic workers** (`archives` 18 GB recorded, was 60, at 3%).
- **Count shards merge through 16 key-range writers** (`vocabulary.RangedMerge`,
  `COLLIMATOR_VOCAB_MERGE_RANGES`, 1 restores the single writer). On 54 real `archives` shards
  (10% sample, 224M keys, 14.9 GiB, counted in 115 s): single writer 581 s, tiered merge 579 s,
  4 ranges 128 s, 8 ranges 97 s, 16 ranges 82 s, identical digest. The single writer was the
  limit on counting at 10% (59,000 rows in 126 s, the last 20,000 in 11 min) and barely visible
  at 3%. Trade-off: an interrupted fold count starts over (nothing durable until the final append).
  *Removed 2026-12-14:* shards now merge token sets, not combinations, and `rust/combinations`
  counts combinations when read (pe 3,000 frozen rows 811 s -> 64 s, identical spec).
- **Fold counts summed in 16 token ranges** (`_qualified_in_ranges`,
  `COLLIMATOR_VOCAB_QUERY_RANGES`): first ranked trigram page 160 s -> 20 s, same page.
- **Whole `archives` vocabulary build at 10%:** 1,674 s -> 610 s. Feature counts 17,597 and
  17,598: the database was being rescanned between the runs (about 1M verdicts/hour rewritten),
  so runs are not on identical inputs; equality was shown on fixed shards.

Tested and rejected:

- **Tiered merge for checkpointed counts:** 220 s against 171 s at 3%, equal at 10%.
- **Overlapping fold B with fold A specialists:** chains are already balanced (24.7 / 23.5 min at 3%).
- **Tuning new pools' first-minute booking:** under a minute, no holds.

Still open:

- Counting at 10% takes about 210 s inside the route against 115 s when shards are only set
  aside; not yet explained (writer threads or database load).
- Scoring stages 3/6 and calibration (7): 12-03 changes (shared decode, recycling, dev+test
  scoring) have never run at full size.
- Fold slices held in memory by the shared matrix (about 18 GB per fold fit at full size).
- Sections 1, 3 and 4 above predate this work; most of their items are done.

Pitfall found: a worktree whose `.venv` is a symlink to this tree's makes `make` re-point the
editable install (`__editable__.collimator-0.1.0.pth`) at the worktree. From 09:09 to 13:20 on
12-04 a bare `.venv/bin/python` here imported `collimator` from `/home/t/src/collimator-perf-run`.
`make` targets were unaffected (the Makefile exports `PYTHONPATH=$(CURDIR)/src`).

### Added 2026-12-04 14:30

- **3% cycle of stages 0-7, rc=0, 42 min 42 s:** stages 0-5 27 min 46 s (31 min 38 s before the
  vocabulary changes), stages 3+6 11 min 8 s, stage 7 3 min 46 s.
- **Ledger bug in scoring, fixed:** scoring reuses one pool for every unit, and each pass booked
  under a new name, so the pool saw its own finished passes as other pools for 30 s. Up to
  521 GiB booked for 42 workers holding 62 GiB; 33 of 41 passes started with 0 workers. Now one
  booking per pool and the observed worker size carries across passes. Stage 6 alone, same
  inputs: 608 s -> 296 s, 1 pass starting at 0.
- **Fold slices of the shared matrix are disk-backed** (`experiment._fold_rows`), exercised by a
  3% general-stage run (6 min, both folds trained).
- **Candidate, not built:** the production models score the test partition in stages 3/6 and
  again in stage 7 (dev+test). Reusing the stage 3/6 test scores would halve stage 7's scoring.

### Added 2026-12-04 15:10: OOF scoring ignored each model's feature settings (fixed here, uncommitted)

Found while testing whether stage 7 could reuse stage 3/6's test-row scores (1% cycle).
`azoth_oof_score.py` (stage 3) and `azoth_oof_score_routes.py` (stage 6, also at HEAD) extracted
features under the process's ambient settings; stage 7 and `azoth_score_deployed.py` replay the
model's recorded `feature_env` (`artifact_features.scoring_feature_env`). Same production model,
same test rows: 44,544 of 89,051 scores differed, 3,317 by more than 0.01 (pdf 201 of 231,
mean 0.38; general 770 of 25,131). Rescoring pdf/html/png by hand: ambient settings reproduce
the stage 6 table exactly, the training settings reproduce stage 7 exactly. Fold-model scores
on train/dev rows in the same tables were extracted the same wrong way, so
`oof_route_scores/**` and `score_table_oof.npz` (triage) from earlier runs are affected.
After the fix: 306 of 89,051 differ, 15 by more than 0.01, concentrated in npm/zip/tar
(stage 7 had run ten minutes earlier on a database being rescanned). Stage 6 at 1%: 134 s
before, 102 s after.

Stage 7 reuse of those test scores is now possible in principle but NOT built: stage 7 scores
under one exported snapshot and records row-version audit fields; spliced scores would come
from an earlier database state.
