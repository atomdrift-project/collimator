#!/usr/bin/env bash
#
# Production training with OOF diagnostics — trains, scores, calibrates,
# gates and deploys the Azoth bundle. This is what `make azoth-publish-train`
# (and therefore `make nightly`) runs.
#
# ---------------------------------------------------------------- scheduling
#
# The work is six trainings plus three scoring/deploy stages. Run strictly
# back-to-back (what the old inlined publish-train recipe did) that measured
# ~11h on galadriel, 7h29m of which was the six trainings idling 126 of 128
# cores between LightGBM phases:
#
#   fold-A general 61m -> fold-A spec 52m -> fold-B general 56m ->
#   fold-B spec 54m -> prod general 138m -> prod spec 103m ->
#   oof-merge-general 43m -> oof-route-scores 84m -> deploy ~90m
#
# Instead we run TWO DEPENDENCY CHAINS concurrently. The chains are the natural
# fault lines: fold specialists need only their own fold's general, and the
# prod bundle needs only itself, so nothing in one chain waits on the other.
#
#   chain prod:  prod general (138m) ------------> prod specialists (103m)
#   chain fold:  fold-A gen (61m) -> fold-B gen (56m) -> fold-A spec (52m)
#                                                     -> fold-B spec (54m)
#
# Critical path becomes max(241m, 223m) = ~4h instead of 7h29m. The two chains
# are also deliberately BALANCED (241 vs 223) — that is why the folds are
# serialised against each other rather than fanned out three ways. A 3-way fan
# would not finish sooner (chain prod still gates at 241m) but would put three
# concurrent trainings on the box, and memory, not CPU, is the binding
# constraint here. **Never more than two heavy trainings are resident.**
#
# Then the two scoring stages, which are independent of each other (the general
# merge needs only the fold generals; the route merge needs the specialists),
# run as a pair: max(84m, 43m) = 84m instead of 127m. Total ~7h.
#
# The azoth-prefill-specialist-features stage is NOT part of this flow. It was
# meant to extract the train+dev union once and seed both folds' matrices, but
# its cache key is the sha256 of the general feature_spec.json it is pointed at
# (--general-dir, the PROD general by Makefile default), while a fresh fold
# specialist training looks up with its OWN fold general's spec — two different
# files, so the prefilled entries could never be hit. It was serial work on the
# critical path producing unusable entries. The make target still exists; making
# it actually pay would mean teaching it to write per-fold spec keys.
#
# ------------------------------------------------------------------- memory
#
# Concurrency here is bounded by RAM, not cores, and every OOM this pipeline
# has had came from processes that each measured the whole box and assumed it
# was theirs. Both admission clamps include reclaimable ZFS ARC in available RAM:
#
#   * collimator's DB-fetch worker clamp (features.clamp_workers_to_available_ram)
#   * the specialist suite's fit admission (azoth_specialist_suite.py), which
#     packs fits into its RAM budget by each route's peak memory measured last
#     run (out/cache/fit-mem/), assuming 28 GB for a route never measured
#
# Two concurrent chains would each see the full free RAM and each admit a full
# budget — a 2x over-commit of the same bytes. So the parallel section exports
# COLLIMATOR_MEM_SHARES / AZOTH_CONCURRENT_SUITES = the number of concurrent
# consumers, and both clamps divide their headroom by it. The concurrent
# admissions then sum to what one sequential run would have taken, which is the
# operating point those per-fit estimates were calibrated against. A live
# memory-shares file releases the split as soon as either training chain exits;
# existing trainers and fetchers re-read it at each admission check.
#
# Fit allocations also share atomic reservations across chains. Extraction
# streams matrices to disk-backed arrays so idle inputs can be reclaimed.
# MEM_LOG records available RAM including ARC and cgroup pressure every 30s;
# the low-water mark is printed at the end.
#
# ------------------------------------------------------------------- stages
#
#   0. prod general      -> out/models/azoth/
#   1. fold-A general    -> out/models/azoth.oof-fold-a/
#   2. fold-B general    -> out/models/azoth.oof-fold-b/
#   3. azoth-oof-merge-general   43m  honest OOF general probs ->
#                                     out/models/azoth/oof_route_scores/general/threshold_scores.npz
#   4. fold-A specialists, and the prod specialists (the prod chain's
#      specialist step is gated here, not at stage 0, so STOP_STAGE=2 means
#      "generals only" in both chains)
#   5. fold-B specialists
#   6. azoth-oof-route-scores    84m  honest OOF specialist probs ->
#                                     out/models/azoth/oof_route_scores/
#   7. azoth-deploy              ~90m calibrate (--partition all, OOF route
#                                     scores) + diagnostics + policy search +
#                                     routed metrics + regression gate + litmus
#                                     validate + mirror into the deploy dir
#   8. (removed)                 per-route SHAP; nothing deployed reads it
#   9. headline numbers          reads the eval JSON stage 7 already wrote
#
# Stages 0-2 and 4-5 are scheduled by the chains above, not in numeric order;
# the numbers are resume points, not an execution order. START_STAGE/STOP_STAGE
# still gate each step individually.
#
# Usage:
#   scripts/azoth_oof_pipeline.sh
#   START_STAGE=4 scripts/azoth_oof_pipeline.sh   # resume after general OOF
#   START_STAGE=7 scripts/azoth_oof_pipeline.sh   # everything's trained,
#                                                 # just calibrate + deploy
#   STOP_STAGE=6 scripts/azoth_oof_pipeline.sh    # build OOF assets but
#                                                 # don't touch the deploy
#   PARALLEL_CHAINS=0 scripts/azoth_oof_pipeline.sh   # old sequential order
#   PIPELINE_PART=publish scripts/azoth_oof_pipeline.sh       # stages 0, 4 (prod), 7, 9
#   PIPELINE_PART=diagnostics scripts/azoth_oof_pipeline.sh   # stages 1, 2, 4-5 (folds), 3, 6
#
# PIPELINE_PART splits the run so the bundle ships first: nothing deployed reads
# the fold models or their scores (calibration refuses OOF scores), only the
# triage table does. nightly.sh runs publish, pushes the bundle, then runs
# diagnostics. Each part runs its one training chain alone on the whole box.
# The name has no AZOTH_/COLLIMATOR_ prefix on purpose: the stage receipts
# fingerprint those, and choosing a part must not rerun finished stages.
#
# With a pinned THRESHOLD_MAX_ID, completed training/scoring stages resume
# automatically after their input and artifact hashes have been checked.
# START_STAGE/STOP_STAGE remain explicit overrides. Deployment gates rerun.

set -uo pipefail

cd "$(dirname "$0")/.."
source scripts/azoth_resources.sh

START_STAGE=${START_STAGE:-0}
STOP_STAGE=${STOP_STAGE:-99}
PIPELINE_PART=${PIPELINE_PART:-all}
case $PIPELINE_PART in
    all|publish|diagnostics) ;;
    *) echo "ERROR: PIPELINE_PART must be all, publish or diagnostics (got $PIPELINE_PART)"; exit 2 ;;
esac

OUT_ROOT=${OUT_ROOT:-out/models}
AZOTH_ROOT=${AZOTH_ROOT:-${OUT_ROOT}/azoth}
FOLD_A_ROOT=${OUT_ROOT}/azoth.oof-fold-a
FOLD_B_ROOT=${OUT_ROOT}/azoth.oof-fold-b
OOF_ROUTE_SCORES_DIR=${AZOTH_ROOT}/oof_route_scores

EVAL_OUT_MD=${AZOTH_ROOT}/route_policy_eval_oof.md
EVAL_OUT_JSON=${AZOTH_ROOT}/route_policy_eval_oof.json

NUM_STAGES=10  # stages 0..9

MEM_LOG=${MEM_LOG:-out/pipeline-mem.log}
# One reservation ledger for every fit/fetcher in this run; isolate independent
# pipelines. Scratch matrices use disk, never the small /tmp tmpfs.
mkdir -p out
RESOURCE_DIR=$(mktemp -d out/fit-resources-XXXXXX) || exit 1
export COLLIMATOR_FIT_RESOURCE_DIR="$RESOURCE_DIR"
export COLLIMATOR_MATRIX_DISK_DIR=${COLLIMATOR_MATRIX_DISK_DIR:-out/cache/matrix-scratch}
# A bounded build runner can only grow to its hard limit. Unknown/unbounded
# competitors retain the conservative reserve inside fit_resources.
export COLLIMATOR_FIT_BOUNDED_CGROUPS=${COLLIMATOR_FIT_BOUNDED_CGROUPS-/sys/fs/cgroup/system.slice/actions.runner.werewolf-linux.linux-amd64.service}

# Raw counts are reusable only for identical selected rows, labels and feature
# settings. Fold vocabularies still select exclusively from their training fold.
if [[ ${AZOTH_SHARED_VOCAB:-1} == 0 ]]; then
    unset COLLIMATOR_SHARED_VOCAB_DIR
elif [[ ${THRESHOLD_MAX_ID:-} =~ ^[1-9][0-9]*$ ]]; then
    export COLLIMATOR_SHARED_VOCAB_DIR=${COLLIMATOR_SHARED_VOCAB_DIR:-${AZOTH_CHECKPOINT_DIR:-out/cache/azoth-pipeline/$THRESHOLD_MAX_ID}/shared-vocabulary}
    echo "[pipeline] sharing fold discovery counts: $COLLIMATOR_SHARED_VOCAB_DIR"
fi

timed_stage() {
    local key=$1
    shift
    if [[ -n ${COLLIMATOR_TIMING_DIR:-} ]]; then
        .venv/bin/python scripts/profile_stage.py "$key" "$@"
    else
        "$@"
    fi
}

checkpoint_stage() {
    local key=$1
    shift
    if [[ ${THRESHOLD_MAX_ID:-} =~ ^[1-9][0-9]*$ && ${AZOTH_PIPELINE_RESUME:-1} != 0 ]]; then
        python3 scripts/azoth_checkpoint.py \
            --state-dir "${AZOTH_CHECKPOINT_DIR:-out/cache/azoth-pipeline/$THRESHOLD_MAX_ID}" \
            --stage "$key" "$@"
    else
        while [[ $1 != -- ]]; do shift; done
        shift
        timed_stage "$key" "$@"
    fi
}

stage_active() {
    local n=$1
    (( n >= START_STAGE && n <= STOP_STAGE )) || return 1
    case $PIPELINE_PART in
        publish) [[ " 0 4 7 9 " == *" $n "* ]] ;;
        diagnostics) [[ " 1 2 3 4 5 6 " == *" $n "* ]] ;;
        *) return 0 ;;
    esac
}

banner() {
    local n=$1 name=$2
    echo
    echo "================================================================"
    echo "[$n/$NUM_STAGES] $name"
    echo "================================================================"
}

skipped() {
    echo "[$1/$NUM_STAGES] SKIP (outside START_STAGE=$START_STAGE..STOP_STAGE=$STOP_STAGE): $2"
}

require_dir() {
    local label=$1 path=$2 stage=$3
    if [[ ! -d "$path" ]]; then
        echo "ERROR: ${label} missing at ${path}."
        echo "       Earlier stage ${stage} didn't complete. Resume with START_STAGE=${stage}."
        exit 2
    fi
}

require_file() {
    local label=$1 path=$2 stage=$3
    if [[ ! -f "$path" ]]; then
        echo "ERROR: ${label} missing at ${path}."
        echo "       Earlier stage ${stage} didn't complete. Resume with START_STAGE=${stage}."
        exit 2
    fi
}

# Sample available RAM including reclaimable ARC for the life of the run.
# We have repeatedly guessed at per-fit memory (28 GB/fit, 2 GB/worker) without
# ever recording what the box actually did. The low-water mark from sampling
# once a minute is the evidence for the next tuning decision. Killed via EXIT.
MEM_WATCH_PID=""
start_mem_watch() {
    [[ -r /proc/meminfo ]] || return 0
    mkdir -p "$(dirname "$MEM_LOG")"
    echo "# $(date +%F' '%T) pipeline start (MemTotal $(awk '/^MemTotal:/ {printf "%.0f", $2/1024/1024}' /proc/meminfo) GiB; available includes reclaimable ZFS ARC)" >> "$MEM_LOG"
    python3 -u src/collimator/memory.py --watch --log-file "$MEM_LOG" &
    MEM_WATCH_PID=$!
}
report_mem_watch() {
    [[ -n "$MEM_WATCH_PID" ]] || return 0
    kill "$MEM_WATCH_PID" 2>/dev/null
    wait "$MEM_WATCH_PID" 2>/dev/null
    MEM_WATCH_PID=""
    local low
    # MEM_LOG is append-only across runs; reset at each "pipeline start" marker
    # so this is this run's minimum, not the all-time one.
    low=$(awk -F'mem_available_gb=' '/pipeline start/ { min = "" } /mem_available_gb=/ { split($2, a, " "); if (min == "" || a[1] < min) min = a[1] } END { print min }' "$MEM_LOG")
    [[ -n "$low" ]] && echo "[pipeline] available RAM (including ZFS ARC) low-water mark: ${low} GiB (full trace: $MEM_LOG)"
}

# Chains (and the backgrounded stage 3) run as background jobs; a failure or an
# interrupt must not leave them orphaned to keep training for hours against a
# run that is already dead. Killing just the job's PID is not enough: that is a
# bash subshell, and the make -> python training under it gets reparented to
# init and runs on (2026-09-24: a Ctrl-C left both generals training, and their
# orphaned nightly.sh held out/nightly.lock so the systemd unit no-op'd). Async
# jobs also ignore SIGINT in a non-interactive shell, so the terminal's Ctrl-C
# never reaches them either. So each job is launched in its own process group
# (bg_group) and cleanup signals the whole group. A snapshot of the process tree
# is not enough: a Ctrl-C one second after launch beat the trainers' fork and
# missed them (2026-09-24 16:21). Processes spawned later inherit the group.
bg_group() {
    set -m
    "$@" &
    BG_PID=$!
    set +m
}
CHAIN_PIDS=()
cleanup() {
    local pid
    for pid in "${CHAIN_PIDS[@]:-}" "${STAGE3_PID:-}"; do
        [[ -n "$pid" ]] && kill -TERM -- -"$pid" 2>/dev/null
    done
    [[ -n "$MEM_WATCH_PID" ]] && kill "$MEM_WATCH_PID" 2>/dev/null
    return 0
}
trap cleanup EXIT
# Exit on a signal instead of returning into an interrupted `wait`, which would
# otherwise be misreported as "a training chain failed". EXIT then runs cleanup.
trap 'echo "[pipeline] interrupted — stopping any running chains."; exit 130' INT TERM

# Default the parallel chains on hosts with enough cores to absorb two
# concurrent trainings (>=32). Smaller boxes stay sequential: at 16 cores the
# per-LightGBM thread budget is already thin and halving it costs more than the
# overlap wins. GPU users should set PARALLEL_CHAINS=0 explicitly — device
# memory, not host RAM, is the binding constraint there and it is not shared out
# by the clamps below. PARALLEL_FOLDS is the pre-2026-08 name; still honoured.
REQUESTED_PARALLEL_CHAINS=${PARALLEL_CHAINS:-${PARALLEL_FOLDS:-auto}}
if [[ $PIPELINE_PART != all ]]; then
    PARALLEL_CHAINS=0
    echo "[pipeline] PIPELINE_PART=$PIPELINE_PART: one training chain on the whole box"
elif [[ -z "${PARALLEL_CHAINS:-}" ]]; then
    if [[ -n "${PARALLEL_FOLDS:-}" ]]; then
        PARALLEL_CHAINS=$PARALLEL_FOLDS
        echo "[pipeline] PARALLEL_CHAINS=$PARALLEL_CHAINS (from legacy PARALLEL_FOLDS)"
    elif (( $(nproc) >= 32 )); then
        PARALLEL_CHAINS=1
        echo "[pipeline] PARALLEL_CHAINS=1 (auto, $(nproc) cores)"
    else
        PARALLEL_CHAINS=0
        echo "[pipeline] PARALLEL_CHAINS=0 (auto, $(nproc) cores — below 32-core threshold)"
    fi
fi

# CPU capacity is necessary but not sufficient. Never begin heavy work below
# the single-training budget; use both chains only when RAM covers both.
if (( START_STAGE <= 7 && STOP_STAGE >= 0 )); then
    wait_for_azoth_memory "${AZOTH_SINGLE_MIN_AVAILABLE_GB:-96}" || exit 1
fi
if [[ "$PARALLEL_CHAINS" = 1 ]] && ! azoth_parallel_memory_ok; then
    echo "[pipeline] RAM below parallel budget; using one training chain at a time"
    PARALLEL_CHAINS=0
fi

NPROC=$(nproc)
CONCURRENCY=1
PAR_ARGS=()
set_memory_shares() {
    local temporary="$RESOURCE_DIR/memory-shares.$BASHPID"
    printf '%s\n' "$1" > "$temporary" && mv "$temporary" "$RESOURCE_DIR/memory-shares"
}
run_training_chain() {
    local status=0
    trap 'set_memory_shares 1' EXIT
    "$@" || status=$?
    # The survivor must see the released share inside its existing processes,
    # including when its sibling failed after finishing its children.
    set_memory_shares 1 || return 1
    trap - EXIT
    echo "[pipeline] $1 finished (status=$status); remaining chain has full memory headroom"
    return "$status"
}
GENERAL_THREADS=${AZOTH_GENERAL_THREADS:-32}
[[ $GENERAL_THREADS =~ ^[1-9][0-9]*$ ]] || { echo "ERROR: AZOTH_GENERAL_THREADS must be a positive integer"; exit 1; }
(( GENERAL_THREADS > NPROC )) && GENERAL_THREADS=$NPROC

# Training fidelity for the three generals. A publish run is full-corpus by
# definition — the whole point of k=2 OOF is the benign tail that sampling
# discards — so make azoth-publish-train hands the _FULL values down here and
# they are passed on each general's command line, out-ranking any
# DEPLOY_TRAIN_SAMPLES a caller left in the environment. Run standalone these
# are unset and the Makefile's own defaults (which already resolve to _FULL)
# apply.
FIDELITY_ARGS=()
[[ -n "${PUBLISH_TRAIN_SAMPLES:-}" ]] && FIDELITY_ARGS+=("DEPLOY_TRAIN_SAMPLES=$PUBLISH_TRAIN_SAMPLES")
[[ -n "${PUBLISH_MAX_TEST_SAMPLES:-}" ]] && FIDELITY_ARGS+=("DEPLOY_MAX_TEST_SAMPLES=$PUBLISH_MAX_TEST_SAMPLES")

# Split the box while both chains are active.
#
#   COLLIMATOR_MEM_SHARES   halves the DB-fetch worker headroom (features.py)
#   AZOTH_CONCURRENT_SUITES halves the specialist parallelism headroom AND its
#                           per-fit thread/extract-worker budgets (the suite
#                           already read this for threads; it now also divides
#                           the memory admission, which is what was
#                           double-booked before)
#   COLLIMATOR_NUM_THREADS  uses the measured general-fit default (32 threads),
#                           capped at half the cores when chains overlap;
#                           AZOTH_GENERAL_THREADS overrides the default
#   WORKERS                 halves the REQUESTED DB-fetch parallelism, not just
#                           its ceiling. The clamps above only bind when the
#                           request exceeds them, so two chains asking for the
#                           nightly's WORKERS=24 would have run 48 concurrent
#                           postgres backends — more than the sequential run
#                           this is replacing, on a box whose OOM history is
#                           all fetch-worker memory. Halving keeps host-wide
#                           fetch concurrency identical to the proven-safe
#                           operating point; the wall-clock win comes from
#                           overlapping a fit-bound chain with an extract-bound
#                           one, not from more fetchers.
#
# Passed as make command-line assignments (not env) so they beat both the
# Makefile's `?=` defaults and anything inherited via MAKEFLAGS.
#
# Two, not three: the chain layout above never runs more than two heavy
# trainings at once, so a /3 split would leave a third of the RAM unused for
# the entire run.
if [[ "$PARALLEL_CHAINS" = "1" ]]; then
    CONCURRENCY=2
    export COLLIMATOR_MEM_SHARES=$CONCURRENCY
    export AZOTH_CONCURRENT_SUITES=$CONCURRENCY
    export COLLIMATOR_NUM_THREADS=$(( NPROC / CONCURRENCY ))
    # General fitting has a measured thread sweet spot. Keep it explicit so
    # make's EXP_LGBM_THREADS default cannot silently override the log.
    (( GENERAL_THREADS > COLLIMATOR_NUM_THREADS )) && GENERAL_THREADS=$COLLIMATOR_NUM_THREADS
    export COLLIMATOR_NUM_THREADS=$GENERAL_THREADS
    CHAIN_WORKERS=$(( ${WORKERS:-$NPROC} / CONCURRENCY ))
    (( CHAIN_WORKERS < 1 )) && CHAIN_WORKERS=1
    PAR_ARGS=("WORKERS=$CHAIN_WORKERS" "EXP_LGBM_THREADS=$GENERAL_THREADS")
    echo "[pipeline] 2 concurrent chains: COLLIMATOR_MEM_SHARES=2, AZOTH_CONCURRENT_SUITES=2," \
         "COLLIMATOR_NUM_THREADS=${COLLIMATOR_NUM_THREADS}, WORKERS=${CHAIN_WORKERS}/chain" \
         "(nproc=${NPROC}, requested WORKERS=${WORKERS:-$NPROC})"
    echo "[pipeline] available RAM (including ZFS ARC) at start: $(mem_avail_gb) GiB"
fi
set_memory_shares "$CONCURRENCY" || exit 1
FIDELITY_ARGS+=("EXP_LGBM_THREADS=$GENERAL_THREADS")
# A part's one chain gets the general-fit thread count for its specialists too: with
# the suite's default of 4 fits at once that is 4 x 32 = all 128 cores, where make's
# EXP_LGBM_THREADS=8 default would run 16 small fits with 6 fetchers each.
[[ $PIPELINE_PART != all ]] && PAR_ARGS=("EXP_LGBM_THREADS=$GENERAL_THREADS")

# Undo the split for stages that run alone — they should have the whole box.
unsplit_resources() {
    set_memory_shares 1 || return 1
    export COLLIMATOR_MEM_SHARES=1
    export AZOTH_CONCURRENT_SUITES=1
    unset COLLIMATOR_NUM_THREADS
    PAR_ARGS=()
}

start_mem_watch

# A file's presence alone never skips training: checkpoint_stage checks the
# pinned snapshot, configuration, source code, dependencies, and output hashes.
#
# The one disk check that remains is a resume guard: stage 6 NEEDS the prod
# specialists summary (azoth_oof_score_routes.py reads the route -> file_type
# map from it and scores test rows with the prod models), so a resume that
# jumped past the training stages has to train them rather than die on a
# missing-file traceback after hours of stages 1-5.
prod_specialists_ready() {
    [[ -f "${AZOTH_ROOT}/specialists.json" ]]
}

# ------------------------------------------------------------------ chain prod
# prod general -> prod specialists. The long pole (241m), so it starts first and
# everything else is sized to finish inside it.
chain_prod() {
    if stage_active 0; then
        banner 0 "Train PROD GENERAL (no fold exclusion -> ${AZOTH_ROOT})"
        time checkpoint_stage prod-general --output "${AZOTH_ROOT}/general" -- \
            make azoth-general AZOTH_GENERAL_SKIP_RESCORE=1 "${PAR_ARGS[@]}" "${FIDELITY_ARGS[@]}" || return 1
    else
        skipped 0 "prod general training"
    fi

    # The prod chain's specialist step is the third specialist training, so it is
    # gated with stages 4/5 rather than with stage 0 — STOP_STAGE=2 means "just
    # the generals" and must not train specialists in either chain.
    #
    # The second clause is a resume guard: stage 6 NEEDS the prod specialists
    # summary (azoth_oof_score_routes.py reads the route -> file_type map from it
    # and scores test rows with the prod models), so a resume that jumped past
    # the training stages trains them now rather than dying on a missing-file
    # traceback after hours of stages 1-5.
    #
    # SKIP_EXISTING=1 resumes a stage that stopped partway: a group is reused only
    # if its benchmark.json is newer than this general (azoth_specialist_suite
    # _finished_since), so a publish never ships specialists left over from a
    # previous run's general, yet a restart does not repeat hours of finished work.
    if stage_active 4 || stage_active 5 || { stage_active 6 && ! prod_specialists_ready; }; then
        banner 4 "Train PROD SPECIALISTS (-> ${AZOTH_ROOT}/{filegroups,filetypes}/)"
        require_dir "prod general bundle" "${AZOTH_ROOT}/general" 0
        time checkpoint_stage prod-specialists --input "${AZOTH_ROOT}/general" --output "$AZOTH_ROOT" -- \
            make azoth-specialists AZOTH_SPECIALIST_SKIP_EXISTING=1 "${PAR_ARGS[@]}" || return 1
    else
        skipped 4 "prod specialist training"
    fi
    return 0
}

# ------------------------------------------------------------------ chain fold
# fold-A general -> fold-B general -> fold-A spec -> fold-B spec (223m). The two
# folds are serialised against each other on purpose; see the header.
chain_fold() {
    if stage_active 1; then
        banner 1 "Train fold-A GENERAL (EXP_OOF_FOLD_EXCLUDE=0 -> ${FOLD_A_ROOT})"
        time checkpoint_stage fold-a-general --output "${FOLD_A_ROOT}/general" -- \
            make azoth-general-fold-a "${PAR_ARGS[@]}" "${FIDELITY_ARGS[@]}" || return 1
    else
        skipped 1 "fold-A general training"
    fi

    if stage_active 2; then
        banner 2 "Train fold-B GENERAL (EXP_OOF_FOLD_EXCLUDE=1 -> ${FOLD_B_ROOT})"
        time checkpoint_stage fold-b-general --output "${FOLD_B_ROOT}/general" -- \
            make azoth-general-fold-b "${PAR_ARGS[@]}" "${FIDELITY_ARGS[@]}" || return 1
    else
        skipped 2 "fold-B general training"
    fi

    if stage_active 4; then
        banner 4 "Train fold-A specialists (-> ${FOLD_A_ROOT}/{filegroups,filetypes}/)"
        require_dir "fold-A general bundle" "${FOLD_A_ROOT}/general" 1
        time checkpoint_stage fold-a-specialists --input "${FOLD_A_ROOT}/general" --output "$FOLD_A_ROOT" -- \
            make azoth-specialists-fold-a "${PAR_ARGS[@]}" || return 1
    else
        skipped 4 "fold-A specialist training"
    fi

    if stage_active 5; then
        banner 5 "Train fold-B specialists (-> ${FOLD_B_ROOT}/{filegroups,filetypes}/)"
        require_dir "fold-B general bundle" "${FOLD_B_ROOT}/general" 2
        time checkpoint_stage fold-b-specialists --input "${FOLD_B_ROOT}/general" --output "$FOLD_B_ROOT" -- \
            make azoth-specialists-fold-b "${PAR_ARGS[@]}" || return 1
    else
        skipped 5 "fold-B specialist training"
    fi
    return 0
}

# ------------------------------------------------------------- run the chains
if stage_active 0 || stage_active 1 || stage_active 2 || stage_active 4 || stage_active 5; then
    if [[ "$PARALLEL_CHAINS" = "1" ]]; then
        echo
        echo "================================================================"
        echo "TRAINING: chain prod (general -> specialists) || chain fold"
        echo "          (fold-A gen -> fold-B gen -> fold-A spec -> fold-B spec)"
        echo "          2 concurrent trainings, RAM split 2 ways"
        echo "================================================================"
        # Flush each line: block-buffered prefixes can hide progress for minutes
        # and interleave fragments when both chains finally flush together.
        bg_group run_training_chain chain_prod > >(sed -u 's/^/[prod] /') 2>&1
        PID_PROD=$BG_PID
        bg_group run_training_chain chain_fold > >(sed -u 's/^/[fold] /') 2>&1
        PID_FOLD=$BG_PID
        CHAIN_PIDS=("$PID_PROD" "$PID_FOLD")
        CHAIN_FAIL=0
        # Both chains are waited on even after one fails, deliberately. Every
        # training checkpoints to its own bundle dir, so letting the survivor
        # finish means the resume (START_STAGE=N) skips its stages outright
        # instead of repeating hours of work that had already succeeded.
        wait "$PID_PROD" || CHAIN_FAIL=1
        wait "$PID_FOLD" || CHAIN_FAIL=1
        CHAIN_PIDS=()
        if (( CHAIN_FAIL )); then
            echo "ERROR: a training chain failed (see the [prod] / [fold] lines above)."
            report_mem_watch
            exit 1
        fi
    else
        if [[ $PIPELINE_PART != diagnostics ]]; then chain_prod || { report_mem_watch; exit 1; }; fi
        if [[ $PIPELINE_PART != publish ]]; then chain_fold || { report_mem_watch; exit 1; }; fi
    fi
    echo "[pipeline] trainings complete; available RAM (including ZFS ARC) now $(mem_avail_gb) GiB"
fi

# ------------------------------------------------------------- scoring stages
# Stage 3 (general merge, 43m) and stage 6 (route merge, 84m) have no dependency
# on each other: 3 reads the two fold GENERALS, 6 reads the fold and prod
# SPECIALISTS. Both are extraction/DB-bound rather than fit-bound, so running
# the pair costs one 84m window instead of 127m sequential. Still only two
# concurrent consumers, so the same 2-way RAM split applies.
#
# PARALLEL_CHAINS=0 runs them back-to-back instead. That mode exists to be the
# low-memory fallback, and pairing them there would overlap two full-worker
# extractions with no split to pay for it — the opposite of what the setting
# asks for.
STAGE3_PID=""
STAGE3_LOG=""
# Reconsider after training: scoring can use both chains even if training had
# to start serially, or fall back if other host workloads have grown.
if stage_active 3 || stage_active 6; then
    unsplit_resources
    wait_for_azoth_memory "${AZOTH_SINGLE_MIN_AVAILABLE_GB:-96}" || exit 1
    if (( NPROC >= 32 )) && [[ ${PARALLEL_FOLDS:-1} != 0 ]] && azoth_parallel_memory_ok; then
        # Respect an explicit sequential request (saved before auto selection).
        if [[ $REQUESTED_PARALLEL_CHAINS != 0 ]]; then
            PARALLEL_CHAINS=1
            export COLLIMATOR_MEM_SHARES=2 AZOTH_CONCURRENT_SUITES=2
            set_memory_shares 2 || exit 1
            export COLLIMATOR_NUM_THREADS=$(( NPROC / 2 ))
            CHAIN_WORKERS=$(( ${WORKERS:-$NPROC} / 2 ))
            (( CHAIN_WORKERS < 1 )) && CHAIN_WORKERS=1
            PAR_ARGS=("WORKERS=$CHAIN_WORKERS")
        fi
    else
        PARALLEL_CHAINS=0
    fi
fi
# Stages 3 and 6 run one after the other, each with the whole scoring budget. Side by
# side (2026-12-05) their idle pool workers held ~140 GiB between them, worker admission
# sat at 0-1 for hours, and stage 3 died of Postgres connection timeouts under 65-78%
# memory stalls; alone, stage 3 took 66 min at 24 workers (12-06). With bounded streaming
# fetches (iter_cleave_result_batches) and connections released during CPU extraction
# (65-80% of worker time is Python extraction, so ~20 of 64 workers touch Postgres at once
# — under the ~36-connection fetch knee and max_connections=100), 64 workers saturates
# more of the 128-core host while live memory admission caps archive peaks cleanly.
# AZOTH_OOF_SCORING_CONCURRENT=1 restores the overlap below.
SCORING_WORKERS=${AZOTH_OOF_SCORING_WORKERS:-64}
[[ $SCORING_WORKERS =~ ^[1-9][0-9]*$ ]] || { echo "ERROR: AZOTH_OOF_SCORING_WORKERS must be a positive integer"; exit 1; }
if [[ ${AZOTH_OOF_SCORING_CONCURRENT:-0} != 1 ]] && { stage_active 3 || stage_active 6; }; then
    PARALLEL_CHAINS=0
    unsplit_resources
    PAR_ARGS=("WORKERS=$SCORING_WORKERS")
fi
STAGE6_ARGS=("${PAR_ARGS[@]}")
if [[ "$PARALLEL_CHAINS" = "1" ]] && stage_active 3; then
    # The pool is sized for the whole budget and each process shares it by the live share
    # count (COLLIMATOR_SPLIT_WORKERS_BY_SHARES): half while stage 3 runs beside it, all of
    # it once stage 3 releases the share. A fixed split left 24 of 48 slots idle for the
    # last 2.5 h of the 2026-12-02 merge. Measured on zip (40k rows), fetch throughput rose
    # almost linearly to 36 workers and fell by a third at 64, so 48 is the ceiling, not more.
    STAGE6_WORKERS=$SCORING_WORKERS
    (( STAGE6_WORKERS < CHAIN_WORKERS )) && STAGE6_WORKERS=$CHAIN_WORKERS
    STAGE6_ARGS=("WORKERS=$STAGE6_WORKERS" "COLLIMATOR_SPLIT_WORKERS_BY_SHARES=1")
fi
if stage_active 3; then
    banner 3 "Merge OOF general predictions -> ${OOF_ROUTE_SCORES_DIR}/general/threshold_scores.npz"
    require_dir "fold-A general bundle" "${FOLD_A_ROOT}/general" 1
    require_dir "fold-B general bundle" "${FOLD_B_ROOT}/general" 2
    if [[ "$PARALLEL_CHAINS" = "1" ]]; then
        # Logged to a file rather than interleaved: two concurrent scoring
        # stages both emit per-batch progress and the mix is unreadable.
        STAGE3_LOG=$(mktemp -t azoth-oof-merge-general.XXXXXX.log)
        echo "[3] running concurrently with stage 6; streaming to ${STAGE3_LOG}, reaped before stage 7"
        set -m   # own process group, so cleanup can stop the whole merge (see bg_group)
        (
            status=0
            time checkpoint_stage general-scores --input "${FOLD_A_ROOT}/general" \
                --input "${FOLD_B_ROOT}/general" --output "${OOF_ROUTE_SCORES_DIR}/general" -- \
                make azoth-oof-merge-general "${PAR_ARGS[@]}" || status=$?
            # Stage 6 is still scoring: release the split to it right away
            # (its fetch-worker clamp re-reads the live share count).
            set_memory_shares 1 || true
            exit "$status"
        ) > "$STAGE3_LOG" 2>&1 &
        STAGE3_PID=$!
        set +m
    else
        time checkpoint_stage general-scores --input "${FOLD_A_ROOT}/general" \
            --input "${FOLD_B_ROOT}/general" --output "${OOF_ROUTE_SCORES_DIR}/general" -- \
            make azoth-oof-merge-general "${PAR_ARGS[@]}" || { report_mem_watch; exit 1; }
    fi
else
    skipped 3 "OOF general merge"
fi

if stage_active 6; then
    banner 6 "Merge OOF route scores -> ${OOF_ROUTE_SCORES_DIR}"
    require_file "fold-A specialists summary" "${FOLD_A_ROOT}/specialists.json" 4
    require_file "fold-B specialists summary" "${FOLD_B_ROOT}/specialists.json" 5
    require_file "prod specialists summary" "${AZOTH_ROOT}/specialists.json" 0
    time checkpoint_stage route-scores --input "$AZOTH_ROOT" \
        --input "$FOLD_A_ROOT" --input "$FOLD_B_ROOT" --output "$OOF_ROUTE_SCORES_DIR" -- \
        make azoth-oof-route-scores "${STAGE6_ARGS[@]}" || { report_mem_watch; exit 1; }
else
    skipped 6 "OOF route-score merge"
fi

if [[ -n "$STAGE3_PID" ]]; then
    echo
    echo "Reaping backgrounded stage 3 (OOF general merge)..."
    if wait "$STAGE3_PID"; then
        echo "[3] OOF general merge succeeded; log tail:"
        tail -20 "$STAGE3_LOG"
    else
        echo "ERROR: backgrounded stage 3 (OOF general merge) failed; log:"
        cat "$STAGE3_LOG"
        rm -f "$STAGE3_LOG"
        report_mem_watch
        exit 1
    fi
    rm -f "$STAGE3_LOG"
fi

# ------------------------------------------------------------- deploy stages
# Everything below this point runs alone, so hand the whole box back: the split
# above would otherwise leave half the RAM and half the cores idle through the
# longest single stage in the run (calibrate re-extracts every route).
unsplit_resources

# azoth-deploy is the whole publish tail: calibrate (--partition all over the
# OOF outputs are diagnostics of the fold models. Publication regenerates raw
# scores from the production ensembles, fits on dev and reports on test.
if stage_active 7; then
    if [[ ${AZOTH_STAGE_ONLY:-0} == 1 && ${AZOTH_VALIDATE_ONLY:-0} == 1 ]]; then
        echo "AZOTH_STAGE_ONLY and AZOTH_VALIDATE_ONLY select different endpoints" >&2
        exit 2
    fi
    wait_for_azoth_memory "${AZOTH_SINGLE_MIN_AVAILABLE_GB:-96}" || exit 1
    deploy_target=azoth-deploy
    if [[ ${AZOTH_VALIDATE_ONLY:-0} == 1 ]]; then
        deploy_target=azoth-validate
    fi
    banner 7 "Calibrate production ensembles on dev + gate ($deploy_target)"
    # Production calibration reads the production ensembles; OOF diagnostics
    # are independent and need not exist when resuming publication at stage 7.
    # The tail runs alone. At 2 routes x 16 workers, calibrate used a quarter of
    # the cores (2026-11-05: load ~28 on 128, 2h+). Four concurrent routes peak
    # near 80 GiB (two peaked at 39) and 64 fetchers stay well under postgres's
    # 100 connections.
    # Publication rescoring every route is deliberate. NIGHTLY_REUSE_SCORES=1 resumes a
    # failed stage 7 of the same pinned snapshot with the route scores it already finished.
    # It is not AZOTH_REFRESH_SCORES itself because AZOTH_* variables are part of the
    # stage receipts' fingerprint, and changing one would rerun and wipe finished stages.
    if [[ ${NIGHTLY_REUSE_SCORES:-0} == 1 ]]; then refresh_scores=0; else refresh_scores=${AZOTH_REFRESH_SCORES:-1}; fi
    time timed_stage validation make "$deploy_target" \
        AZOTH_CALIBRATE_PARALLELISM=${AZOTH_PUBLISH_CALIBRATE_PARALLELISM:-4} \
        AZOTH_CALIBRATE_WORKERS=${AZOTH_PUBLISH_CALIBRATE_WORKERS:-64} \
        AZOTH_THRESHOLD_WORKERS=${AZOTH_PUBLISH_THRESHOLD_WORKERS:-64} \
        AZOTH_CALIBRATE_PARTITION=dev \
        AZOTH_USE_OOF_ROUTE_SCORES=0 \
        AZOTH_REFRESH_SCORES=$refresh_scores || { report_mem_watch; exit 1; }
else
    skipped 7 "azoth-deploy"
fi

# (Stage 8, per-route SHAP, was removed: only an unused `ascan --extra` aid read it, and the scanner
# treats a missing shap_importance.json as optional.)

if stage_active 9 && [[ -f "$EVAL_OUT_JSON" ]]; then
    banner 9 "Headline numbers (from the eval stage 7 wrote)"
    .venv/bin/python -c "
import json, math
d = json.load(open('$EVAL_OUT_JSON'))
total_mal = caught = total_fp = 0
for ft, info in d['filetypes'].items():
    s = info.get('deployed_or_summary') or {}
    if not s: continue
    r = s.get('recall')
    if r is None or (isinstance(r, float) and math.isnan(r)): continue
    mal = info['malware']
    total_mal += mal
    caught += int(r * mal)
    total_fp += int(s.get('fp', 0))
if total_mal:
    print(f'  L9 hostile (default summary): {caught}/{total_mal} = {100*caught/total_mal:.2f}%  test_fp={total_fp}')
print(f'  Full eval report: $EVAL_OUT_MD')
"
fi

report_mem_watch
echo
echo "================================================================"
echo "Done."
echo "================================================================"
