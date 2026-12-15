#!/usr/bin/env bash
#
# nightly.sh — unattended Azoth pipeline, split into two preemptible jobs.
#
#   nightly.sh train       repin -> azoth-publish-train PIPELINE_PART=publish (trains,
#                          regression-gates, and on success deploys the bundle into
#                          ../azoth via the $XDG_DATA_HOME/atomdrift/scan/models/azoth
#                          symlink) -> commit & push the azoth bundle (only if the
#                          deploy actually happened) -> azoth-oof-diagnostics (fold
#                          models for the triage table) -> hand the box back to the sweep.
#
#   nightly.sh autocollie  indefinite shuffled autocollie walk over every known
#                          route (general + all filegroups + all filetypes),
#                          until the next train preempts it.
#
# Why two jobs instead of one script that does both in sequence: a full
# publish-train runs 8-34h (the 2026-07-21 run took ~34h end to end), so a
# single daily unit routinely overran its own next firing and the flock made
# whole nights no-op. Splitting lets the sweep use every hour the train isn't.
#
# The two must never run concurrently — a full-corpus train peaks near 38G and
# an autocollie experiment alongside it is what drove the 2026-07-06/07/08
# OOMs. They don't lock against each other (a lock would just make the sweep
# skip whole days again); instead `train` *stops the sweep unit* before it
# starts any work, and *starts it again* when it's done. The sweep is therefore
# a best-effort idle-time filler: it gets every hour the train doesn't want and
# loses whichever experiment is in flight when the next train fires. systemd
# tears down the whole cgroup, so autocollie's python children die with it —
# the binary installs no SIGTERM handler of its own and doesn't need one.
#
# Run under systemd:
#   systemctl --user start azoth-nightly     (train; scheduled by make install-nightly)
#   systemctl --user start azoth-autocollie  (sweep; normally started by the train)
# or by hand via `make nightly` / `make nightly-sweep`.
#
# Output is written, line-timestamped, to out/nightly/<start-time>-<mode>.log
# (latest.log / latest-sweep.log symlinks; view with `make nightly-logs` /
# `make nightly-sweep-logs`) and also reaches journald via the service's stdout.
#
# Env overrides: NIGHTLY_EXPERIMENTS (default 12, minimum 12), NIGHTLY_PASSES (default 0 =
# loop until preempted), NIGHTLY_ALLOW_REGRESSION=1 (bypass the deploy
# regression gate), NIGHTLY_WORKERS (default 96 train / 24 sweep; caps DB-fetch
# parallelism — see the WORKERS export below), NIGHTLY_MEM_CEILING_GB (default
# 140; admission ceiling), NIGHTLY_OOM_SCORE_ADJ (default 0), NIGHTLY_FRESH=1
# (new snapshot, and drop caches that could repeat earlier labels),
# NIGHTLY_CANDIDATE_ONLY=1 (preserve a validated bundle without deploying or pushing),
# NIGHTLY_ELASTIC_WORKERS=1 (let extraction pools grow; off by default),
# NIGHTLY_OOF=0 (skip the fold models and out-of-fold scores after the publish).
# AZOTH_SINGLE_MIN_AVAILABLE_GB=96 / AZOTH_PARALLEL_MIN_AVAILABLE_GB=144
# reserve host RAM before starting; AZOTH_MEMORY_WAIT_SECONDS=21600 bounds
# deferral. Installed units additionally enforce RAM/swap limits.
set -uo pipefail

# Bash otherwise reads later commands from disk after each long-running stage.
# A checkout update during training can shift that read offset into another
# command. Load this invocation completely before starting any work.
if [[ -n ${BASH_SOURCE[0]:-} ]]; then
  export NIGHTLY_REPO_ROOT="$(dirname "$(dirname "$(realpath "${BASH_SOURCE[0]}")")")"
  script=$(cat -- "${BASH_SOURCE[0]}") || exit 1
  exec bash -c "$script" "${BASH_SOURCE[0]}" "$@"
fi

mode="${1:-train}"
case "$mode" in
  train|autocollie) ;;
  *) echo "usage: ${0##*/} [train|autocollie]" >&2; exit 2 ;;
esac

SWEEP_UNIT="azoth-autocollie.service"

export HOME="${HOME:-/home/t}"
# The deploy writes to $XDG_DATA_HOME/atomdrift/scan/models/azoth, a symlink to
# ../azoth. XDG_DATA_HOME is empty in a service/non-login shell, so pin it to the
# XDG default or the deploy resolves to /atomdrift/... and fails.
export XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
export PATH="/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin:$PATH"
export LANG="${LANG:-C.UTF-8}"

cd "$NIGHTLY_REPO_ROOT" || exit 1   # collimator/
azoth="$(dirname "$PWD")/azoth"

# Manual runs need the same hard boundary as the installed service. Re-enter
# in a dedicated scope before taking locks or starting loggers. Fail before
# doing work if a user manager is unavailable; an explicit opt-out is intended
# for other supervisors that already impose a memory limit.
if [[ ${NIGHTLY_MEMORY_SCOPE:-1} != 0 && ${NIGHTLY_IN_SCOPE:-0} != 1 ]] &&
   ! rg -q '/azoth-(nightly|autocollie)\.service$' /proc/self/cgroup; then
  hard_limit=$([ "$mode" = train ] && echo 160G || echo 64G)
  soft_limit=$([ "$mode" = train ] && echo 156G || echo 48G)
  echo "nightly($mode): entering memory scope (high=$soft_limit, max=$hard_limit)"
  exec systemd-run --user --scope --collect --quiet \
    --unit="azoth-${mode}-manual-$$" \
    --property="MemoryHigh=$soft_limit" --property="MemoryMax=$hard_limit" \
    --property=MemorySwapMax=8G --property=OOMPolicy=kill \
    env NIGHTLY_IN_SCOPE=1 bash "$PWD/scripts/nightly.sh" "$mode"
fi

# One run at a time *per mode*. Redundant with systemd for the scheduled run,
# but guards a manual `make nightly` colliding with an in-progress scheduled
# one. The two modes take different locks on purpose: the train holds its lock
# for its whole life and starts the sweep as its last act, so a shared lock
# would deadlock the hand-off. Train-vs-sweep exclusion is the stop/start
# below, not this flock. The train deliberately keeps the pre-split lock path
# so it still excludes a run started from an older copy of this script.
mkdir -p out
case "$mode" in
  train)      lock=out/nightly.lock ;;
  autocollie) lock=out/nightly-autocollie.lock ;;
esac
exec 9>"$lock"
flock -n 9 || { echo "another '$mode' run is active ($lock) — exiting."; exit 0; }

# Adjust before spawning *any* loggers: changing the parent later does not
# update existing children. October's OOMs killed gawk/tee and broke stdout.
if [ "$mode" = train ]; then
  oom_adj="${NIGHTLY_OOM_SCORE_ADJ-0}"
  if doas -n choom -n "$oom_adj" -p $$ >/dev/null; then
    echo "nightly($mode): oom_score_adj $oom_adj (inherited by loggers and training)"
  else
    echo "nightly($mode): could not set oom_score_adj $oom_adj"
  fi
fi

# Keep our own timestamped log. journald is not durable enough for a multi-hour
# run on this box: the journal is capped at SystemMaxUse=4G and the
# hopper/atomscan cluster churns through that in hours, so the run's entries
# get vacuumed before morning (and an unclean shutdown loses the tail — both
# bit us on 2026-07-16, leaving no record of an 11h run). The per-line
# timestamps are what make phase-timing post-mortems possible.
mkdir -p out/nightly
nightly_log="out/nightly/$(date +%F-%H%M%S)-$mode.log"
case "$mode" in
  train)      ln -sfn "$(basename "$nightly_log")" out/nightly/latest.log ;;
  autocollie) ln -sfn "$(basename "$nightly_log")" out/nightly/latest-sweep.log ;;
esac
find out/nightly -name '*.log' -type f -mtime +60 -delete
exec > >(exec 9>&-; gawk '{ print strftime("%F %T"), $0; fflush() }' | tee -a "$nightly_log") 2>&1
echo "nightly($mode): logging to $nightly_log"
echo "nightly($mode): oom_score_adj $(cat /proc/$$/oom_score_adj)"

# Housekeeping: drop route-feature matrices older than AZOTH_KEEP_CACHE_DAYS.
# Both modes prune, because the sweep is what actually fills the disk — it runs
# for every idle hour and never goes through azoth-full-train, where the
# Makefile already chains azoth-prune-feature-cache after a publish. Entries are
# keyed route+max_id+spec_hash+rows_hash with max_id = live max(id) at run time,
# so each run mints a ~20G generation that can never be hit again; unpruned this
# reached 1003G / 52 generations by 2026-09-02 and took the box to 98% full.
# Pruning here (before any work) is safe mid-flight: generations are disjoint by
# filename and a running stage only ever touches today's. Delegated to the
# Makefile so the retention policy has one definition. Never fatal — a failed
# prune is a disk-space problem, not a reason to skip the night's training.
echo "== prune feature cache =="
make azoth-prune-feature-cache || echo "nightly($mode): feature-cache prune failed — continuing."

# Experiment-cache matrices (~36G each, content-hashed) were never pruned and
# reached ~970G. Same policy: safe mid-flight, never fatal.
echo "== prune experiment cache =="
make azoth-prune-experiment-cache || echo "nightly($mode): experiment-cache prune failed — continuing."

[ -n "${NIGHTLY_ALLOW_REGRESSION:-}" ] && export AZOTH_ALLOW_REGRESSION=1

# Cap parallelism for the unattended run. The retrain's vocabulary pass
# (collimator experiment --workers, driven by EXP_WORKERS which defaults from
# WORKERS) is the memory hot spot, but not because the python side is large:
# the killed worker on the 2026-07-08 run held only ~11G RSS. Each of the N
# fetch workers opens its own postgres backend, so worker count is really a
# multiplier on *concurrent DB memory* — 32 workers on the full-corpus final
# train (~1.67M rows, ~2x a fold slice) drove a global OOM (CONSTRAINT_NONE,
# not a cgroup cap) while galadriel was also running atomscan (~35G) and the
# hopper cluster. The 2026-07-06 run OOM'd at full core count (~7min in); the
# 2026-07-07 run at 32 cleared both OOF folds but died on the final full train.
# 24 is a middle ground (2026-07-17, 16 made the run too slow): still under the
# 32 that OOM'd, and the mem-aware worker clamp (COLLIMATOR_MEM_AWARE_WORKERS,
# on by default) sheds workers under memory pressure — drop back to 16 if a
# full train OOMs again. WORKERS is the knob to set (not EXP_WORKERS):
# azoth-general re-forwards `--set EXP_WORKERS=$(WORKERS)` into the inner
# sub-make, so an EXP_WORKERS cap alone would be overridden. Override with
# NIGHTLY_WORKERS; unset it (NIGHTLY_WORKERS=) to fall back to the Makefile
# default of nproc. Applies to the sweep too — `make autocollie` threads
# WORKERS into its per-experiment --make-args.
#
# This is a HOST-WIDE budget, not a per-training one. The train runs one
# training chain at a time (publish, then diagnostics), and its specialist suite
# splits the budget over the fits it runs at once (4 x 24). 48 left the big
# routes at 6 fetchers each for 7-10 h (archives, pe, native, 2026-12-09) with
# ~80% of the cores idle. 96 plus hopper's own connections stays under
# postgres's max_connections (200 since 2026-12-14). The sweep runs one
# experiment at a time, so it keeps 24. The mem-aware worker clamp still
# lowers either when RAM is short.
default_workers=$([ "$mode" = train ] && echo 96 || echo 24)
if [ -n "${NIGHTLY_WORKERS-$default_workers}" ]; then
  export WORKERS="${NIGHTLY_WORKERS-$default_workers}"
  echo "nightly($mode): capping WORKERS=$WORKERS (DB-fetch parallelism)"
fi

# Bound pass-1 vocabulary memory (the phase the full-train OOM'd in) by pruning
# singleton n-grams every N merged batches. Off by default in collimator so
# ad-hoc/autocollie runs stay bit-reproducible; the *train* opts in because the
# full-corpus vocab is where the dicts blow up. Near-lossless (all min_freqs
# >= 5). Deliberately NOT applied to the sweep: autocollie compares experiment
# results across runs, so its feature vocab has to stay bit-reproducible with
# ad-hoc runs (before the train/sweep split this export leaked into the sweep).
# Set NIGHTLY_VOCAB_PRUNE_EVERY explicitly to force it either way. The
# mem-aware worker clamp (COLLIMATOR_MEM_AWARE_WORKERS) is on by default in
# collimator — no export needed; tune its headroom via COLLIMATOR_MEM_RESERVE_GB.
if [ "$mode" = train ] || [ -n "${NIGHTLY_VOCAB_PRUNE_EVERY:-}" ]; then
  export COLLIMATOR_VOCAB_PRUNE_EVERY="${NIGHTLY_VOCAB_PRUNE_EVERY-200}"
  [ -n "$COLLIMATOR_VOCAB_PRUNE_EVERY" ] && \
    echo "nightly($mode): vocab singleton-prune every $COLLIMATOR_VOCAB_PRUNE_EVERY batches"
fi

# The most RAM this run may hold. Every memory-aware admission (DB-fetch
# workers, specialist fits) stops launching work as the run's cgroup nears it,
# on top of leaving each clamp's reserve free for the rest of the host.
# PostgreSQL and ZFS usage is already included in measured host availability.
# Keep a small allowance for further host growth; callers can override it.
export COLLIMATOR_MEM_RESERVE_GB="${COLLIMATOR_MEM_RESERVE_GB:-2}"
echo "nightly($mode): host memory reserve $COLLIMATOR_MEM_RESERVE_GB GiB"
# The train ceiling sits 16 GiB under MemoryHigh (156G) and 20 GiB under
# MemoryMax (160G): this host runs with 0 B swap, so MemoryHigh cannot page out
# anonymous RSS once exceeded, and 4 GiB of headroom (152G) did not absorb
# in-flight batch bursts on 2026-12-09.
default_ceiling=$([ "$mode" = train ] && echo 140 || echo 48)
export COLLIMATOR_MEM_CEILING_GB="${NIGHTLY_MEM_CEILING_GB-$default_ceiling}"
echo "nightly($mode): memory ceiling ${COLLIMATOR_MEM_CEILING_GB:-none} GB"
# Admission stops while the kernel has less than this immediately available
# (not counting the ZFS cache, which shrinks slowly), and ram_headroom_gb tapers
# ARC credit smoothly between 2x and 1x this floor. Stopping at 16 GiB keeps
# host MemAvailable out of single digits while in-flight workers finish.
default_min_available=$([ "$mode" = train ] && echo 16 || echo 4)
export COLLIMATOR_MEM_MIN_AVAILABLE_GB="${COLLIMATOR_MEM_MIN_AVAILABLE_GB:-$default_min_available}"
# One switch for elastic extraction pools (collimator.elastic_workers), off unless
# NIGHTLY_ELASTIC_WORKERS=1: at full size grown pools kept their memory after being
# cut and stalled both chains (2026-12-05). The specialist suite turns them on by
# itself, so off has to be said to it too.
if [ "$mode" = train ]; then
  if [ "${NIGHTLY_ELASTIC_WORKERS:-0}" = 1 ]; then
    export AZOTH_ELASTIC_WORKERS=1 COLLIMATOR_ELASTIC_WORKERS=1
    export COLLIMATOR_ELASTIC_WORKERS_DSN="${DB:-postgres://hopper@localhost:5432/hopper}"
    echo "nightly($mode): elastic extraction workers on"
  else
    export AZOTH_ELASTIC_WORKERS=0
    unset COLLIMATOR_ELASTIC_WORKERS
    echo "nightly($mode): elastic extraction workers off"
  fi
fi

rc=0
source scripts/azoth_resources.sh

# ---------------------------------------------------------------- sweep mode
if [ "$mode" = autocollie ]; then
  experiments="${NIGHTLY_EXPERIMENTS:-12}"
  if [[ ! $experiments =~ ^[1-9][0-9]*$ ]] || [ "$experiments" -lt 12 ]; then
    echo "nightly(autocollie): NIGHTLY_EXPERIMENTS must be an integer of at least 12" >&2
    exit 1
  fi
  wait_for_azoth_memory "${AZOTH_SINGLE_MIN_AVAILABLE_GB:-96}" || exit 1
  passes="${NIGHTLY_PASSES:-0}"
  # Each pass runs the routes with the most malware to win per hour (autocollie --low-hanging-fruit).
  # NIGHTLY_LOW_HANGING_FRUIT=0 walks every route in random order instead; a uniform walk spent most of
  # its time on routes that were saturated or too small to resolve a gain.
  order=(LOW_HANGING_FRUIT=1)
  scope="low-hanging fruit"
  if [[ ${NIGHTLY_LOW_HANGING_FRUIT:-1} == 0 ]]; then
    order=(SHUFFLE_ROUTES=1)
    scope="every route"
  fi
  # A cycle asks the same corpus question once per training budget and again for every proposal that
  # changes the profile: 13.5 minutes each on filegroups/archives (2026-12-13). Within a sweep pass the
  # pin is fixed, so the first answer serves the rest (collimator.data, pruned after 3 days).
  export COLLIMATOR_CORPUS_PASS_CACHE_DIR="${COLLIMATOR_CORPUS_PASS_CACHE_DIR:-out/cache/corpus-passes}"
  echo "== autocollie sweep ($scope, $experiments experiment(s) each," \
       "$([ "$passes" = 0 ] && echo 'looping until preempted' || echo "$passes pass(es)")) =="
  make autocollie "${order[@]}" PASSES="$passes" \
    EXPERIMENTS="$experiments" || rc=1
  exit "$rc"
fi

# ---------------------------------------------------------------- train mode
# Take the box back from the sweep before touching anything. `stop` is a
# no-op-and-exit-0 when the unit is already inactive; it only fails when the
# unit isn't installed or there's no user manager, which is survivable.
# Report the last sweep's health: a sweep whose cycles all fail is broken, not idle (2026-12-06..11).
if [ -f out/nightly/latest-sweep.log ]; then
  cycles=$(grep -c 'cycle start' out/nightly/latest-sweep.log || true)
  failed=$(grep -c 'route cycle failed' out/nightly/latest-sweep.log || true)
  if (( cycles >= 5 && failed * 10 >= cycles * 9 )); then
    echo "WARNING: last autocollie sweep failed $failed of $cycles route cycles — it is not tuning anything:"
    grep 'route cycle failed' out/nightly/latest-sweep.log | tail -1 | sed 's/^/  /'
  else
    echo "last autocollie sweep: $failed of $cycles route cycles failed"
  fi
fi
echo "== preempt sweep =="
if systemctl --user stop "$SWEEP_UNIT" 2>/dev/null; then
  echo "stopped $SWEEP_UNIT (whole cgroup, incl. any in-flight experiment)."
else
  echo "no $SWEEP_UNIT to stop (not installed, or no --user manager) — continuing."
fi

# Restore idle-time experiments after ordinary errors. On termination let
# systemd finish killing the training cgroup before any sweep is restarted.
handoff_sweep() {
  local status=$?
  trap - EXIT
  echo "== hand off to sweep =="
  if systemctl --user start --no-block "$SWEEP_UNIT" 2>/dev/null; then
    echo "started $SWEEP_UNIT (runs until the next train preempts it)."
  else
    echo "ERROR: could not start $SWEEP_UNIT; install with make install-nightly"
    status=1
  fi
  exit "$status"
}
trap handoff_sweep EXIT
trap 'trap - EXIT; exit 143' TERM
trap 'trap - EXIT; exit 130' INT

wait_for_azoth_memory "${AZOTH_SINGLE_MIN_AVAILABLE_GB:-96}" || exit 1

echo "== repin =="
# One snapshot for the whole run. Left unset, every stage (experiment, each
# specialist suite, OOF merges, calibrate) re-queried max(id) on its own:
# 2026-09-13 trained and scored on five different snapshots, dropped "drifted"
# OOF rows, and no cache key ever matched across stages.
# Retried with exponential backoff + jitter (<= ~2 min) so a DB blip at 20:00
# doesn't cost the run its single snapshot.
snapshot=""
state_dir="${NIGHTLY_STATE_DIR:-out/nightly/resume}"
mkdir -p "$state_dir" || exit 1
db_identity=$(printf '%s' "${DB:-postgres://hopper@localhost:5432/hopper}" | sha256sum | cut -d' ' -f1)
if [[ ${NIGHTLY_FRESH:-0} != 1 && -f "$state_dir/snapshot" ]]; then
  read -r saved_db saved_snapshot < "$state_dir/snapshot" || exit 1
  if [[ $saved_db = "$db_identity" ]]; then
    snapshot=$saved_snapshot
    [[ $snapshot =~ ^[1-9][0-9]*$ ]] || { echo "ERROR: invalid recovery snapshot in $state_dir"; exit 1; }
    echo "[resume] continuing unfinished nightly snapshot max_id=$snapshot"
  fi
fi
for attempt in 1 2 3 4 5 6; do
  [[ -n "$snapshot" ]] && break
  snapshot=$(.venv/bin/python -c 'import sys; from collimator import data; print(data.snapshot_max_id(sys.argv[1]))' \
    "${DB:-postgres://hopper@localhost:5432/hopper}") && [[ $snapshot =~ ^[1-9][0-9]*$ ]] && break
  snapshot=""
  (( attempt < 6 )) || break
  delay=$(( (1 << attempt) + RANDOM % (1 << attempt) ))
  echo "snapshot query failed (attempt $attempt/6); retrying in ${delay}s"
  sleep "$delay"
done
if [ -n "$snapshot" ]; then
  # Written only when the snapshot changes: its mtime is when this snapshot was
  # taken, which prune_caches.py uses as the line between live and dead caches.
  new_snapshot=0
  if [[ ! -f $state_dir/snapshot || $(<"$state_dir/snapshot") != "$db_identity $snapshot" ]]; then
    printf '%s %s\n' "$db_identity" "$snapshot" > "$state_dir/snapshot.tmp" || exit 1
    mv "$state_dir/snapshot.tmp" "$state_dir/snapshot" || exit 1
    new_snapshot=1
  fi
  make repin PIN_TO="$snapshot" || exit 1
  # Training extracts rows with collimator-extract-rows (rust/extract-rows, which
  # compiles scan's serving extractor from ../scan as it stands when a snapshot is
  # first trained). A resume keeps that build, so every route of one snapshot is
  # extracted alike. Without a build, rows are extracted in Python: slower, and the
  # same features.
  if [[ $new_snapshot == 1 || ! -x rust/target/release/collimator-extract-rows ]]; then
    echo "== build collimator-extract-rows (rust/extract-rows, scan from ../scan) =="
    if ! (cd rust && cargo build --release --quiet -p collimator-extract-rows); then
      echo "nightly($mode): collimator-extract-rows did not build — using the previous build, else Python extraction."
    fi
  fi
  # The one stage that reads hopper: a local copy, at this pin, of every labeled file,
  # every file inside them and their reports (collimator.mirror). Every stage after
  # it reads the copy, which data.py opens as any SQLite hopper database: corpus
  # passes and report fetches then run at local-disk speed on every core, not one
  # PostgreSQL read at a time. A resume keeps its pin's copy; a fresh run copies
  # again, since labels moved. A store of a resumed pin is kept with its mirror.
  # The DB identity, the pin and the elastic-worker DSN
  # above stay on hopper itself. NIGHTLY_MIRROR=0 trains on hopper directly.
  if [[ ${NIGHTLY_MIRROR:-1} == 1 ]]; then
    echo "== mirror hopper at max_id=$snapshot =="
    # --documents: every file parsed once into the mirror's document store, which
    # extraction then reads in place of reports (rust/extract-rows documents.rs).
    mirror_args=(--prune --documents)
    if [[ ${NIGHTLY_FRESH:-0} == 1 ]]; then mirror_args+=(--rebuild); fi
    if ! mirror=$(.venv/bin/python -m collimator.mirror --db "${DB:-postgres://hopper@localhost:5432/hopper}" \
         --max-id "$snapshot" --dir "$PWD/${NIGHTLY_MIRROR_DIR:-out/mirror}" "${mirror_args[@]}"); then
      echo "ERROR: could not mirror hopper at max_id=$snapshot; refusing to train (NIGHTLY_MIRROR=0 reads hopper)"
      exit 1
    fi
    export DB="$mirror"
    echo "nightly($mode): stages read the mirror $DB"
  fi
  export THRESHOLD_MAX_ID="$snapshot"
  export AZOTH_CHECKPOINT_DIR="$state_dir/$db_identity/$snapshot"
  # Matrices, scratch and checkpoints of earlier snapshots can never be read
  # again, and left alone they filled the disk (922 GB on 2026-11-27). The
  # sweep is stopped, so nothing but this run writes caches. Never fatal.
  echo "== prune caches of earlier snapshots =="
  prune_args=()
  if [[ ${NIGHTLY_FRESH:-0} == 1 ]]; then
    echo "nightly($mode): fresh run: dropping caches that could repeat earlier labels"
    prune_args=(--fresh)
  fi
  if ! .venv/bin/python scripts/prune_caches.py ${prune_args[@]+"${prune_args[@]}"} \
       "$state_dir/snapshot" "$AZOTH_CHECKPOINT_DIR"; then
    if [[ ${NIGHTLY_FRESH:-0} == 1 ]]; then
      echo "ERROR: could not clear earlier caches; a fresh run would reuse old labels"
      exit 1
    fi
    echo "nightly($mode): cache prune failed — continuing."
  fi
  # Every stage that asks the same pinned corpus question (the three specialist
  # suites repeat ~44 passes over ~64M rows each) reads the first answer. Passes are
  # keyed by pin and filters, saved only when complete, and pruned after 3 days.
  export COLLIMATOR_CORPUS_PASS_CACHE_DIR="${COLLIMATOR_CORPUS_PASS_CACHE_DIR:-out/cache/corpus-passes}"
  echo "snapshot for this run: max_id=$snapshot"
  # The pin bounds row selection, not the lifetime of live corpus contents.
  # Completed stages validate their configuration and artifact dependencies;
  # partial-work recovery validates its own selected inputs.
  echo "[resume] using pinned max_id; completed stages check configuration and artifacts"
else
  echo "ERROR: could not resolve a consistent snapshot; refusing to train"
  exit 1
fi

# CPU, worker memory and Postgres connections every 30s beside the log, so a slow
# stage can be told apart from an idle one afterwards. Read-only; ends with this shell.
.venv/bin/python scripts/utilization_sampler.py "${nightly_log%.log}-util.tsv" 30 $$ &

train_args=()
if [[ ${NIGHTLY_CANDIDATE_ONLY:-0} == 1 ]]; then
  train_args+=(AZOTH_STAGE_ONLY=1)
fi
# The bundle ships first; the fold models behind the triage table follow
# (diagnostics, below). A resume after a failed diagnostics part skips the
# publish of this snapshot rather than repeat hours of calibration.
published="$AZOTH_CHECKPOINT_DIR/published"
if [[ -f $published ]]; then
  echo "[resume] snapshot max_id=$snapshot already published; skipping azoth-publish-train"
elif [[ ${NIGHTLY_CANDIDATE_ONLY:-0} == 1 || ${AZOTH_STAGE_ONLY:-0} == 1 || ${AZOTH_VALIDATE_ONLY:-0} == 1 ]]; then
  echo "== azoth-publish-train (no deployment) =="
  if ! make azoth-publish-train PIPELINE_PART=publish "${train_args[@]}"; then
    rc=1
  fi
else
  echo "== azoth-publish-train (trains + gated deploy into $azoth) =="
  if make azoth-publish-train PIPELINE_PART=publish; then
    echo "== commit + push =="
    git -C "$azoth" add -A || exit 1
    if git -C "$azoth" diff --cached --quiet; then
      echo "azoth bundle unchanged — nothing to push."
    else
      git -C "$azoth" commit -m "nightly: azoth model update $(date +%F)" \
        && git -C "$azoth" push origin HEAD || rc=1
    fi
    # Only a resume shortcut: failing to record it just means a resume publishes again.
    if (( rc == 0 )); then mkdir -p "$AZOTH_CHECKPOINT_DIR" && date -Is > "$published"; fi
  else
    rc=1
    echo "azoth-publish-train did not deploy. Full detail is above or in azoth-nightly.service."
    if [ -f out/models/azoth-last-built/info ]; then
      echo "Last staged bundle is preserved (survives the next train's clean):"
      sed 's/^/  /' out/models/azoth-last-built/info
    fi
  fi
fi

# Hopper's leverage queue: the files whose triage most moves the default FPR of the
# build just made, ranked from the ladder's cross-fitted margins and posted to hopper
# (replacing its ranking). Runs whether or not the build deployed: the labels feed the
# next train. Never fatal. NIGHTLY_LEVERAGE_FEED=0 skips it.
if [[ ${NIGHTLY_LEVERAGE_FEED:-1} == 1 ]]; then
  echo "== leverage feed to hopper =="
  make leverage-feed || echo "nightly($mode): leverage feed failed — continuing."
fi

# Autocollie's route cohorts: each route's dev rows with this build's scores and the false positives the
# shipped decision spends on it at the default and the next stricter rung. Screens are judged on them, so
# they follow the build just made. Never fatal. NIGHTLY_COHORTS=0 skips it.
if [[ ${NIGHTLY_COHORTS:-1} == 1 ]]; then
  echo "== autocollie cohorts =="
  make autocollie-cohorts || echo "nightly($mode): autocollie cohorts failed — screens keep the previous ones."
fi

# The fold models and out-of-fold scores behind the triage table, after the bundle
# shipped. A failure leaves the snapshot unfinished, so the next start resumes
# here from the stage receipts. NIGHTLY_OOF=0 skips it.
if (( rc == 0 )) && [[ ${NIGHTLY_OOF:-1} == 1 ]]; then
  echo "== azoth-oof-diagnostics (fold models for the triage table) =="
  make azoth-oof-diagnostics || rc=1
fi

if (( rc == 0 )); then
  mv "$state_dir/snapshot" "$state_dir/last-completed-snapshot" || exit 1
fi
exit "$rc"
