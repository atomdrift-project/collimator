"""Exercise unattended scheduling without a database or model training."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_sweep_passes_resolved_baseline_to_candidate_cloning(tmp_path):
    baseline = tmp_path / "run"
    baseline.mkdir()
    alias = tmp_path / "azoth"
    alias.symlink_to(baseline, target_is_directory=True)
    result = subprocess.run(
        ["make", "-n", "-o", "venv", "-o", "check-db", "-o", "autocollie-build",
         "autocollie", "ROUTES=filetypes/chrome_manifest", f"AZOTH_ROOT={alias}"],
        cwd=ROOT, text=True, capture_output=True, timeout=10, check=True,
    )
    assert f"--baseline-azoth-root {baseline}" in result.stdout
    assert f"--baseline-azoth-root {alias}" not in result.stdout


def _bash_version() -> tuple[int, int]:
    out = subprocess.run(
        ["bash", "-c", 'echo "${BASH_VERSINFO[0]} ${BASH_VERSINFO[1]}"'],
        capture_output=True, text=True, check=False,
    ).stdout.split()
    return (int(out[0]), int(out[1])) if len(out) == 2 else (0, 0)


# The training scripts expand arrays that may be empty under `set -u`, which
# bash only allows from 4.4 on (macOS ships 3.2). nightly.sh serializes runs
# with flock(1) from util-linux. Both are present on the Linux training hosts.
needs_bash_4_4 = pytest.mark.skipif(
    _bash_version() < (4, 4), reason="needs bash >= 4.4 (empty arrays under set -u)"
)
needs_flock = pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock(1)")


@pytest.fixture
def shell_env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    memory = tmp_path / "available"
    memory.write_text("200\n")
    events = tmp_path / "events"
    stubs = {
        "nproc": "echo 128\n",
        "python3": """case "$1" in
  */src/collimator/memory.py) cat "$TEST_MEMORY" ;;
  *) exec /usr/bin/python3 "$@" ;;
esac
""",
        "awk": """case "$*" in
  */proc/meminfo*) read -r available < "$TEST_MEMORY"; printf '%s' "$available" ;;
  *) exec /usr/bin/awk "$@" ;;
esac
""",
        "make": """printf 'start %s\\n' "$1" >> "$TEST_EVENTS"
[[ -n ${TEST_MAKE_ARGS:-} ]] && printf '%s\\n' "$*" >> "$TEST_MAKE_ARGS"
if [[ ${TEST_REWRITE_NIGHTLY:-0} == 1 && $1 == azoth-publish-train ]]; then
    printf '#!/bin/bash\\nexit 97\\n' > scripts/nightly.sh
fi
sleep 0.1
printf 'end %s\\n' "$1" >> "$TEST_EVENTS"
if [[ ${TEST_MEMORY_SWITCH_TARGET:-} == "$1" ]]; then
    printf '%s\\n' "$TEST_MEMORY_AFTER" > "$TEST_MEMORY"
fi
if [[ ${TEST_CREATE_ARTIFACTS:-0} == 1 ]]; then
    case "$1" in
      azoth-general) root="$AZOTH_ROOT" ;;
      azoth-general-fold-a) root="$OUT_ROOT/azoth.oof-fold-a" ;;
      azoth-general-fold-b) root="$OUT_ROOT/azoth.oof-fold-b" ;;
      *) root="" ;;
    esac
    if [[ -n "$root" ]]; then
        mkdir -p "$root/general"
        echo "$1" > "$root/general/model.txt"
    fi
fi
if [[ ${TEST_FAIL_TARGET:-} == "$1" ]]; then exit 1; fi
""",
        "systemctl": "exit 0\n",
        "loginctl": "echo Linger=yes\n",
    }
    for name, body in stubs.items():
        executable = bindir / name
        executable.write_text("#!/bin/bash\n" + body)
        executable.chmod(0o755)
    env = dict(os.environ)
    for name in (
        "PARALLEL_CHAINS", "PARALLEL_FOLDS", "MAKEFLAGS", "START_STAGE", "STOP_STAGE",
        "COLLIMATOR_NUM_THREADS", "COLLIMATOR_MEM_SHARES", "AZOTH_CONCURRENT_SUITES",
    ):
        env.pop(name, None)
    env.update(
        PATH=f"{bindir}:/usr/bin:/bin",
        TEST_MEMORY=str(memory),
        TEST_EVENTS=str(events),
        MEM_LOG=str(tmp_path / "memory.log"),
        AZOTH_MEMORY_WAIT_SECONDS="0",
        START_STAGE="0",
        STOP_STAGE="2",
        WORKERS="48",
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        NIGHTLY_MEMORY_SCOPE="0",
    )
    return env, memory, events


@needs_bash_4_4
def test_pipeline_keeps_successful_generals_when_another_stage_fails(shell_env, tmp_path):
    env, _, events = shell_env
    env.update(
        THRESHOLD_MAX_ID="123", OUT_ROOT=str(tmp_path / "models"),
        AZOTH_ROOT=str(tmp_path / "models/azoth"),
        AZOTH_CHECKPOINT_DIR=str(tmp_path / "checkpoints"),
        TEST_CREATE_ARTIFACTS="1", TEST_FAIL_TARGET="azoth-general-fold-b",
    )
    first = run_pipeline(env)
    assert first.returncode != 0, first.stdout + first.stderr
    events.write_text("")
    env.pop("TEST_FAIL_TARGET")
    # Rebudgeting to a sequential run must still recover completed stages.
    env["PARALLEL_CHAINS"] = "0"
    second = run_pipeline(env)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "prod-general: completed" in second.stdout
    assert "fold-a-general: completed" in second.stdout
    assert events.read_text().splitlines() == [
        "start azoth-general-fold-b", "end azoth-general-fold-b",
    ]


def run_pipeline(env):
    return subprocess.run(
        ["bash", "scripts/azoth_oof_pipeline.sh"], cwd=ROOT, env=env,
        text=True, capture_output=True, timeout=10,
    )


@pytest.mark.parametrize("target", ["azoth-specialists", "azoth-specialists-fold-a", "azoth-specialists-fold-b"])
def test_specialist_make_targets_forward_thread_budget(target):
    result = subprocess.run(
        ["make", "-n", "-o", "venv", "-o", "check-db", target, "EXP_LGBM_THREADS=3"],
        cwd=ROOT, text=True, capture_output=True, timeout=10, check=True,
    )
    assert "--lgbm-threads 3" in result.stdout


@pytest.mark.parametrize("invalid", [False, True])
def test_publish_train_checks_and_snapshots_script(tmp_path, invalid):
    (tmp_path / "Makefile").write_text((ROOT / "Makefile").read_text())
    pipeline = tmp_path / "scripts/azoth_oof_pipeline.sh"
    pipeline.parent.mkdir()
    # Force a later file read in ordinary Bash execution, after the script
    # replaces its own file. The Make target must keep executing the original.
    body = (
        'printf "started\\n"\n'
        'printf "broken )\\n" > "$0"\n'
        + "# padding\n" * 2000
        + 'printf "finished %s %s %s\\n" "$WORKERS" '
        '"$PUBLISH_TRAIN_SAMPLES" "$PUBLISH_MAX_TEST_SAMPLES"\n'
    )
    pipeline.write_text(body + ("broken )\n" if invalid else ""))
    result = subprocess.run(
        ["make", "-o", "venv", "-o", "check-db", "azoth-publish-train", "AZOTH_AUTOCOLLIE_RUNS_DIR=",
         "WORKERS=48", "DEPLOY_TRAIN_SAMPLES_FULL=0", "DEPLOY_MAX_TEST_SAMPLES_FULL=0"],
        cwd=tmp_path, text=True, capture_output=True, timeout=10,
    )
    if invalid:
        assert result.returncode != 0
        assert "started" not in result.stdout
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "finished 48 0 0" in result.stdout
        assert pipeline.read_text() == "broken )\n"


@needs_bash_4_4
def test_parallel_training_when_ram_available(shell_env):
    env, _, events = shell_env
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = events.read_text().splitlines()
    assert lines.index("start azoth-general-fold-a") < lines.index("end azoth-general")
    assert "WORKERS=24/chain" in result.stdout


@needs_bash_4_4
@pytest.mark.parametrize("explicit", [None, "0", "1"])
def test_serial_training_under_memory_pressure(shell_env, explicit):
    env, memory, events = shell_env
    memory.write_text("110\n")
    if explicit is not None:
        env["PARALLEL_CHAINS"] = explicit
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = events.read_text().splitlines()
    assert lines.index("end azoth-general") < lines.index("start azoth-general-fold-a")


def test_low_memory_does_not_launch_training(shell_env):
    env, memory, events = shell_env
    memory.write_text("33\n")
    result = run_pipeline(env)
    assert result.returncode != 0
    assert "memory admission timed out" in result.stderr
    assert not events.exists()


@needs_bash_4_4
def test_parallel_failure_does_not_publish(shell_env):
    env, _, events = shell_env
    env["TEST_FAIL_TARGET"] = "azoth-general"
    result = run_pipeline(env)
    assert result.returncode != 0
    assert "training chain failed" in result.stdout
    assert "end azoth-general-fold-b" in events.read_text()
    assert "azoth-deploy" not in events.read_text()


@needs_bash_4_4
@pytest.mark.parametrize('first,fail', [('prod', False), ('fold', False), ('fold', True)])
def test_surviving_chain_reclaims_share(shell_env, first, fail):
    env, _, _ = shell_env
    stub = Path(env['PATH'].split(':')[0]) / 'make'
    stub.write_text('''#!/bin/bash
case "$1" in
  azoth-general) chain=prod ;;
  azoth-general-fold-a) chain=fold ;;
  *) exit 0 ;;
esac
if [[ $chain == "$TEST_FIRST_CHAIN" ]]; then
    [[ $(cat "$COLLIMATOR_FIT_RESOURCE_DIR/memory-shares") == 2 ]] || exit 81
    touch "$TEST_EVENTS.ready"
    [[ ${TEST_CHAIN_FAIL:-0} == 0 ]] || exit 7
else
    for ((i=0; i<100; i++)); do
        if [[ -f "$TEST_EVENTS.ready" && $(cat "$COLLIMATOR_FIT_RESOURCE_DIR/memory-shares") == 1 ]]; then
            echo reclaimed >> "$TEST_EVENTS"
            exit 0
        fi
        sleep 0.02
    done
    exit 82
fi
''')
    env.update(TEST_FIRST_CHAIN=first, TEST_CHAIN_FAIL='1' if fail else '0')
    result = run_pipeline(env)
    assert result.returncode == (1 if fail else 0), result.stdout + result.stderr
    assert Path(env['TEST_EVENTS']).read_text().strip() == 'reclaimed'


@needs_bash_4_4
@pytest.mark.parametrize("before,after", [(110, 200), (200, 110)])
def test_scoring_rechecks_memory(shell_env, tmp_path, before, after):
    env, memory, events = shell_env
    memory.write_text(f"{before}\n")
    models = tmp_path / "models"
    for name in ("azoth", "azoth.oof-fold-a", "azoth.oof-fold-b"):
        bundle = models / name
        (bundle / "general").mkdir(parents=True)
        (bundle / "specialists.json").write_text("{}\n")
    env.update(
        OUT_ROOT=str(models), STOP_STAGE="6",
        TEST_MEMORY_SWITCH_TARGET="azoth-specialists-fold-b",
        TEST_MEMORY_AFTER=str(after), AZOTH_OOF_SCORING_CONCURRENT="1",
    )
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = events.read_text().splitlines()
    overlaps = (
        lines.index("start azoth-oof-route-scores")
        < lines.index("end azoth-oof-merge-general")
    )
    assert overlaps == (after == 200)


@needs_bash_4_4
def _scoring_bundles(tmp_path):
    models = tmp_path / "models"
    for name in ("azoth", "azoth.oof-fold-a", "azoth.oof-fold-b"):
        bundle = models / name
        (bundle / "general").mkdir(parents=True)
        (bundle / "specialists.json").write_text("{}\n")
    return models


@needs_bash_4_4
def test_scoring_stages_run_one_after_the_other_with_the_whole_budget(shell_env, tmp_path):
    env, memory, events = shell_env
    memory.write_text("200\n")
    args = tmp_path / "make-args"
    env.update(
        OUT_ROOT=str(_scoring_bundles(tmp_path)), START_STAGE="3", STOP_STAGE="6",
        TEST_MAKE_ARGS=str(args),
    )
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = events.read_text().splitlines()
    # Side by side, their idle pool workers starved each other of memory (2026-12-05).
    assert lines.index("end azoth-oof-merge-general") < lines.index("start azoth-oof-route-scores")
    calls = {line.split()[0]: line.split()[1:] for line in args.read_text().splitlines()}
    assert "WORKERS=64" in calls["azoth-oof-merge-general"]
    assert "WORKERS=64" in calls["azoth-oof-route-scores"]
    assert "COLLIMATOR_SPLIT_WORKERS_BY_SHARES=1" not in calls["azoth-oof-route-scores"]


@needs_bash_4_4
def test_route_scoring_gets_the_rest_of_the_scoring_budget(shell_env, tmp_path):
    env, _, _ = shell_env
    models = _scoring_bundles(tmp_path)
    args = tmp_path / "make-args"
    env.update(
        OUT_ROOT=str(models), START_STAGE="3", STOP_STAGE="6", TEST_MAKE_ARGS=str(args),
        AZOTH_OOF_SCORING_CONCURRENT="1",
    )
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = {line.split()[0]: line.split()[1:] for line in args.read_text().splitlines()}
    # WORKERS=48: stage 3 keeps its half. Stage 6 gets a pool of the whole scoring budget
    # (64) and splits it by the live share count, taking all 64 once stage 3 finishes.
    assert "WORKERS=24" in calls["azoth-oof-merge-general"]
    assert "WORKERS=64" in calls["azoth-oof-route-scores"]
    assert "COLLIMATOR_SPLIT_WORKERS_BY_SHARES=1" in calls["azoth-oof-route-scores"]


@pytest.mark.parametrize("validate_only", [False, True])
def test_publication_runs_gates_without_corpus_checksum(shell_env, tmp_path, validate_only):
    env, _, events = shell_env
    models = tmp_path / "models"
    env.update(
        OUT_ROOT=str(models), AZOTH_ROOT=str(models / "azoth"),
        START_STAGE="7", STOP_STAGE="7", THRESHOLD_MAX_ID="123",
        # Old service environments must not re-enable a database-wide check.
        AZOTH_DATA_REVISION="obsolete-checksum",
        DB="postgres://unreachable.invalid/corpus",
        AZOTH_VALIDATE_ONLY="1" if validate_only else "0",
    )
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    target = "azoth-validate" if validate_only else "azoth-deploy"
    assert events.read_text().splitlines() == [f"start {target}", f"end {target}"]


def test_stage_only_preserves_exact_candidate_without_touching_deploy(tmp_path):
    candidate, deploy, saved = (tmp_path / name for name in ("candidate", "deploy", "saved"))
    candidate.mkdir()
    deploy.mkdir()
    config = '{"default_severity_level": 333}\n'
    (candidate / "config.json").write_text(config)
    (deploy / "config.json").write_text("incumbent\n")
    for name in ("route_diagnostics", "slice_metrics", "route_policies", "global_policy_metrics"):
        (candidate / f"{name}.md").write_text("report\n")
    stage = tmp_path / "stage"
    stage.write_text('''#!/bin/bash
case "$1" in
  scripts/stage_azoth_runtime_bundle.py) cp "$2/config.json" "$3/config.json" ;;
  scripts/validate_azoth_bundle.py) test -f "$2/config.json" ;;
  *) echo "unexpected deployment step: $1"; exit 90 ;;
esac
''')
    stage.chmod(0o755)
    result = subprocess.run(
        ["make", "-o", "venv", "azoth-ship-bundle", "AZOTH_STAGE_ONLY=1", f"PYTHON={stage}",
         f"AZOTH_ROOT={candidate}", f"AZOTH_DEPLOY_DIR={deploy}", f"AZOTH_LAST_BUILT_DIR={saved}"],
        cwd=ROOT, text=True, capture_output=True, timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "deployment and release checks not run" in result.stdout
    assert (saved / "bundle/config.json").read_text() == config
    assert (deploy / "config.json").read_text() == "incumbent\n"


def test_publication_calibrates_with_the_whole_box(shell_env, tmp_path):
    env, _, _ = shell_env
    models = tmp_path / "models"
    args = tmp_path / "make-args"
    env.update(
        OUT_ROOT=str(models), AZOTH_ROOT=str(models / "azoth"),
        START_STAGE="7", STOP_STAGE="7", THRESHOLD_MAX_ID="123",
        TEST_MAKE_ARGS=str(args),
    )
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    deploy = args.read_text().split()
    assert "AZOTH_CALIBRATE_PARALLELISM=4" in deploy
    assert "AZOTH_CALIBRATE_WORKERS=64" in deploy
    assert "AZOTH_THRESHOLD_WORKERS=64" in deploy

    args.unlink()
    env.update(AZOTH_PUBLISH_CALIBRATE_PARALLELISM="2", AZOTH_PUBLISH_CALIBRATE_WORKERS="32")
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    deploy = args.read_text().split()
    assert "AZOTH_CALIBRATE_PARALLELISM=2" in deploy
    assert "AZOTH_CALIBRATE_WORKERS=32" in deploy


def test_admission_waits_and_recovers(shell_env):
    env, _, _ = shell_env
    result = subprocess.run(
        ["bash", "-c", """source scripts/azoth_resources.sh
mock_memory=33
mem_avail_gb() { echo "$mock_memory"; }
sleep() { mock_memory=110; }
AZOTH_MEMORY_WAIT_SECONDS=60 wait_for_azoth_memory 96
"""], cwd=ROOT, env=env, text=True, capture_output=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert "waiting: 33" in result.stdout
    assert "admitted: 110" in result.stdout


def test_reinstall_preserves_schedule_and_sets_limits(shell_env):
    env, _, _ = shell_env
    units = Path(env["XDG_CONFIG_HOME"]) / "systemd/user"
    units.mkdir(parents=True)
    schedule = "OnCalendar=Sun *-*-* 20:00:00\nOnCalendar=Wed *-*-* 20:00:00\n"
    (units / "azoth-nightly.timer").write_text("[Timer]\n" + schedule)
    env.pop("NIGHTLY_ONCALENDAR", None)
    result = subprocess.run(
        ["bash", "scripts/install_nightly.sh"], cwd=ROOT, env=env,
        text=True, capture_output=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert schedule in (units / "azoth-nightly.timer").read_text()
    train = (units / "azoth-nightly.service").read_text()
    assert "MemoryHigh=156G" in train
    assert "MemoryMax=160G" in train
    assert "MemorySwapMax=16G" in train
    assert "OOMPolicy=stop" in train
    assert "Restart=on-abnormal" in train
    assert "StartLimitBurst=2" in train
    assert "MemoryMax=64G" in (units / "azoth-autocollie.service").read_text()


@needs_flock
@pytest.mark.parametrize("snapshot", ["123456", "invalid"])
def test_nightly_logger_protection_and_snapshot_gate(shell_env, tmp_path, snapshot):
    env, _, events = shell_env
    sandbox = tmp_path / "checkout"
    scripts = sandbox / "scripts"
    scripts.mkdir(parents=True)
    for name in ("nightly.sh", "azoth_resources.sh"):
        content = (ROOT / "scripts" / name).read_text()
        # Keep the harness's isolated tools ahead of the service PATH bootstrap.
        content = content.replace(
            'export PATH="/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin:$PATH"',
            'export PATH="$PATH"',
        )
        (scripts / name).write_text(content)
    memory_helper = sandbox / "src/collimator/memory.py"
    memory_helper.parent.mkdir(parents=True)
    memory_helper.write_text((ROOT / "src/collimator/memory.py").read_text())
    python = sandbox / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    # Any database-wide preflight is an error: only the max-ID query is allowed.
    def pin_query(value):
        return (
            '#!/bin/bash\n'
            'if [[ $1 == scripts/prune_caches.py ]]; then echo "prune $*" >> "$TEST_EVENTS"; '
            'exit "${TEST_PRUNE_RC:-0}"; fi\n'
            'if [[ $1 == -m && $2 == collimator.mirror ]]; then echo "mirror $*" >> "$TEST_EVENTS"; '
            'echo "$PWD/out/mirror/hopper.mirror.sqlite"; exit 0; fi\n'
            '[[ "$2" == *"data.snapshot_max_id("* ]] || exit 97\n'
            'echo pin-query >> "$TEST_EVENTS"\n'
            f'echo {value}\n'
        )

    python.write_text(pin_query(snapshot))
    python.chmod(0o755)
    bindir = Path(env["PATH"].split(":")[0])
    for name, body in {
        "doas": "echo protect >> \"$TEST_EVENTS\"\n",
        "gawk": "echo logger >> \"$TEST_EVENTS\"\nexec /usr/bin/awk \"$@\"\n",
        "sleep": "exit 0\n",
        "systemctl": 'printf "systemctl %s\\n" "$*" >> "$TEST_EVENTS"\n',
    }.items():
        tool = bindir / name
        tool.write_text("#!/bin/bash\n" + body)
        tool.chmod(0o755)
    # Fail training deliberately: no Git writes or model publication in this test.
    env["TEST_FAIL_TARGET"] = "azoth-publish-train"
    original_script = (scripts / 'nightly.sh').read_text()
    env['TEST_REWRITE_NIGHTLY'] = '1'
    result = subprocess.run(
        ["bash", str(scripts / "nightly.sh"), "train"], cwd=sandbox, env=env,
        text=True, capture_output=True, timeout=10,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    if snapshot != 'invalid':
        assert (scripts / 'nightly.sh').read_text() == '#!/bin/bash\nexit 97\n'
    (scripts / 'nightly.sh').write_text(original_script)
    env.pop('TEST_REWRITE_NIGHTLY')
    lines = events.read_text().splitlines()
    assert lines.index("protect") < lines.index("logger")
    assert "systemctl --user start --no-block azoth-autocollie.service" in lines
    if snapshot == "invalid":
        assert "start azoth-publish-train" not in lines
        assert "start repin" not in lines
    else:
        assert "start repin" in lines
        assert "start azoth-publish-train" in lines
        assert lines.count("pin-query") == 1
        # One stage reads hopper: the copy of this pin, made before training, old pins pruned.
        mirrored = [line for line in lines if line.startswith("mirror ")]
        assert len(mirrored) == 1 and "--max-id 123456" in mirrored[0] and "--prune" in mirrored[0]
        assert "--documents" in mirrored[0]
        assert lines.index(mirrored[0]) < lines.index("start azoth-publish-train")
        # The retry keeps the old snapshot even if ingestion has advanced.
        python.write_text(pin_query("999999"))
        retried = subprocess.run(
            ["bash", str(scripts / "nightly.sh"), "train"], cwd=sandbox, env=env,
            text=True, capture_output=True, timeout=10,
        )
        assert retried.returncode != 0
        assert "continuing unfinished nightly snapshot max_id=123456" in retried.stdout
        assert events.read_text().splitlines().count("pin-query") == 1
        assert events.read_text().splitlines().count("start azoth-publish-train") == 2
        assert (sandbox / "out/nightly/resume/snapshot").read_text().endswith(" 123456\n")
        env["NIGHTLY_FRESH"] = "1"
        fresh = subprocess.run(
            ["bash", str(scripts / "nightly.sh"), "train"], cwd=sandbox, env=env,
            text=True, capture_output=True, timeout=10,
        )
        assert "snapshot for this run: max_id=999999" in fresh.stdout
        assert "fresh run: dropping caches that could repeat earlier labels" in fresh.stdout
        assert "elastic extraction workers off" in fresh.stdout
        pruned = [line for line in events.read_text().splitlines() if line.startswith("prune ")]
        assert ["--fresh" in line for line in pruned] == [False, False, True]
        assert events.read_text().splitlines().count("pin-query") == 2
        # A fresh run that cannot clear old labels must not train on them.
        env["TEST_PRUNE_RC"] = "1"
        refused = subprocess.run(
            ["bash", str(scripts / "nightly.sh"), "train"], cwd=sandbox, env=env,
            text=True, capture_output=True, timeout=10,
        )
        assert refused.returncode != 0 and "would reuse old labels" in refused.stdout
        assert events.read_text().splitlines().count("start azoth-publish-train") == 3
        env.pop("TEST_PRUNE_RC")

        # A successful candidate build must neither commit nor push anything.
        git = bindir / "git"
        git.write_text('#!/bin/bash\necho git-called >> "$TEST_EVENTS"\nexit 87\n')
        git.chmod(0o755)
        env.pop("TEST_FAIL_TARGET")
        env.update(NIGHTLY_CANDIDATE_ONLY="1", TEST_MAKE_ARGS=str(tmp_path / "args"))
        candidate = subprocess.run(
            ["bash", str(scripts / "nightly.sh"), "train"], cwd=sandbox, env=env,
            text=True, capture_output=True, timeout=10,
        )
        assert candidate.returncode == 0, candidate.stdout + candidate.stderr
        calls = (tmp_path / "args").read_text().splitlines()
        assert "azoth-publish-train PIPELINE_PART=publish AZOTH_STAGE_ONLY=1" in calls
        # The triage table's fold models follow the publish, never precede it.
        assert calls.index("azoth-oof-diagnostics") > calls.index(
            "azoth-publish-train PIPELINE_PART=publish AZOTH_STAGE_ONLY=1")
        assert "git-called" not in events.read_text()
        db_identity, pinned = (sandbox / "out/nightly/resume/last-completed-snapshot").read_text().split()
        checkpoint = sandbox / "out/nightly/resume" / db_identity / pinned
        assert not (checkpoint / "published").exists()

        # A snapshot already shipped resumes at the diagnostics; a failure there leaves it unfinished.
        checkpoint.mkdir(parents=True, exist_ok=True)
        (checkpoint / "published").write_text("shipped\n")
        (tmp_path / "args").write_text("")
        env.update(TEST_FAIL_TARGET="azoth-oof-diagnostics")
        resumed = subprocess.run(
            ["bash", str(scripts / "nightly.sh"), "train"], cwd=sandbox, env=env,
            text=True, capture_output=True, timeout=10,
        )
        assert resumed.returncode == 1, resumed.stdout + resumed.stderr
        assert "already published; skipping azoth-publish-train" in resumed.stdout
        calls = (tmp_path / "args").read_text().splitlines()
        assert not any(call.startswith("azoth-publish-train") for call in calls)
        assert "azoth-oof-diagnostics" in calls
        assert (sandbox / "out/nightly/resume/snapshot").exists()
        env.pop("TEST_FAIL_TARGET")

        # Scope setup happens before any training or lock acquisition.
        scope = bindir / "systemd-run"
        scope.write_text('#!/bin/bash\nprintf "%s\\n" "$*" > "$TEST_EVENTS"\n')
        scope.chmod(0o755)
        env["NIGHTLY_MEMORY_SCOPE"] = "1"
        scoped = subprocess.run(
            ["bash", str(scripts / "nightly.sh"), "train"], cwd=sandbox, env=env,
            text=True, capture_output=True, timeout=10,
        )
        assert scoped.returncode == 0, scoped.stderr
        assert "MemoryMax=160G" in events.read_text()
        assert "OOMPolicy=kill" in events.read_text()
        assert "NIGHTLY_IN_SCOPE=1" in events.read_text()


@needs_bash_4_4
def test_publish_part_trains_and_ships_only_the_production_bundle(shell_env, tmp_path):
    env, _, events = shell_env
    env.update(START_STAGE="0", STOP_STAGE="7", PIPELINE_PART="publish",
               OUT_ROOT=str(tmp_path / "models"), AZOTH_ROOT=str(tmp_path / "models/azoth"),
               TEST_CREATE_ARTIFACTS="1", TEST_MAKE_ARGS=str(tmp_path / "args"))
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    started = [line.split()[1] for line in events.read_text().splitlines() if line.startswith("start")]
    assert started == ["azoth-general", "azoth-specialists", "azoth-deploy"]
    assert "one training chain on the whole box" in result.stdout
    specialists = next(line for line in (tmp_path / "args").read_text().splitlines()
                       if line.startswith("azoth-specialists"))
    assert "EXP_LGBM_THREADS=32" in specialists


@needs_bash_4_4
def test_diagnostics_part_trains_folds_and_scores_without_deploying(shell_env, tmp_path):
    env, _, events = shell_env
    root = tmp_path / "models"
    env.update(START_STAGE="0", STOP_STAGE="9", PIPELINE_PART="diagnostics",
               OUT_ROOT=str(root), AZOTH_ROOT=str(root / "azoth"), TEST_CREATE_ARTIFACTS="1")
    for bundle in ("azoth", "azoth.oof-fold-a", "azoth.oof-fold-b"):
        (root / bundle).mkdir(parents=True)
        (root / bundle / "specialists.json").write_text("{}")
    result = run_pipeline(env)
    assert result.returncode == 0, result.stdout + result.stderr
    started = [line.split()[1] for line in events.read_text().splitlines() if line.startswith("start")]
    assert started == [
        "azoth-general-fold-a", "azoth-general-fold-b", "azoth-specialists-fold-a",
        "azoth-specialists-fold-b", "azoth-oof-merge-general", "azoth-oof-route-scores",
    ]


@needs_bash_4_4
def test_parts_resume_the_stages_an_earlier_run_finished(shell_env, tmp_path):
    env, _, events = shell_env
    env.update(THRESHOLD_MAX_ID="123", OUT_ROOT=str(tmp_path / "models"),
               AZOTH_ROOT=str(tmp_path / "models/azoth"),
               AZOTH_CHECKPOINT_DIR=str(tmp_path / "checkpoints"), TEST_CREATE_ARTIFACTS="1")
    first = run_pipeline(env)  # stages 0-2 in the old two-chain layout
    assert first.returncode == 0, first.stdout + first.stderr
    for part in ("publish", "diagnostics"):
        events.write_text("")
        env["PIPELINE_PART"] = part
        again = run_pipeline(env)
        assert again.returncode == 0, again.stdout + again.stderr
        assert events.read_text() == "", (part, again.stdout)
        assert "rerunning" not in again.stdout


def test_unknown_pipeline_part_is_refused(shell_env):
    env, _, events = shell_env
    env["PIPELINE_PART"] = "folds"
    result = run_pipeline(env)
    assert result.returncode == 2
    assert "PIPELINE_PART must be" in result.stdout
    assert not events.exists() or events.read_text() == ""
