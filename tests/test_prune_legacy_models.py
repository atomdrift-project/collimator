"""prune_legacy_models.py removes only legacy model data and keeps what a run still reads."""
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prune_legacy_models.py"
CURRENT, OLD = "20000000000", "10000000000"


def _file(path: Path, age_days: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 10)
    stamp = os.stat(path).st_mtime - age_days * 86400
    for aged in (path, path.parent):  # a directory is as old as its newest entry
        os.utime(aged, (stamp, stamp))
    return path


def _matrix(cache: Path, route: str, snapshot: str, key: str = "aa-bb") -> list[Path]:
    return [_file(cache / f"{route}-{snapshot}-{key}.{ext}") for ext in ("matrix.npz", "meta.json")]


def _tree(root: Path) -> dict[str, Path]:
    models, cache = root / "out/models", root / "out/cache/azoth-route-features"
    runs = models / "azoth-runs"
    _file(runs / "live/config.json")
    _file(runs / "built/config.json")
    _file(runs / "old/config.json", 30)
    _file(runs / "legacy-1/config.json", 30)
    (models / "azoth").symlink_to("azoth-runs/live")
    _file(models / "azoth-last-built/info").write_text(f"source: {runs / 'built'}\n")
    for kept in ("azoth.oof-fold-a", "azoth.oof-fold-b", "azoth_low_water_mark"):
        _file(models / kept / "x", 400)
    _file(models / "azoth.js-repro/x", 12)
    _file(models / "fresh-experiment/x", 1)
    _file(runs / "live/filegroups/general_oct26/model.txt")
    _file(runs / "live/filegroups/keep_me/model.txt")
    _file(models / "azoth.oof-fold-a/filegroups/general_previous/model.txt")
    summary = json.dumps({"results": [{"name": "general", "kind": "general"},
                                      {"name": "keep_me", "kind": "filegroup"}]})
    (runs / "live/specialists.json").write_text(summary)
    (models / "azoth.oof-fold-a/specialists.json").write_text(summary)
    state = root / "out/nightly/resume"
    state.mkdir(parents=True)
    (state / "snapshot").write_text(f"abc {CURRENT}\n")
    return {
        "current": _matrix(cache, "filetypes_elf", CURRENT)[0],
        "dead": _matrix(cache, "filetypes_elf", OLD)[0],
        "dead_meta": _matrix(cache, "filetypes_elf", OLD)[1],
        "retired_now": _matrix(cache, "filegroups_general_oct26", CURRENT)[0],
        "retired_old": _matrix(cache, "filegroups_general_previous", OLD)[0],
    }


def _run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=root, capture_output=True, text=True)


def test_dry_run_reports_and_changes_nothing(tmp_path):
    files = _tree(tmp_path)
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "would rm superseded run: out/models/azoth-runs/old" in result.stdout
    assert all(p.exists() for p in files.values())
    assert (tmp_path / "out/models/azoth-runs/old").exists()


def test_apply_removes_legacy_data_and_keeps_the_rest(tmp_path):
    files = _tree(tmp_path)
    models = tmp_path / "out/models"
    result = _run(tmp_path, "--apply")
    assert result.returncode == 0, result.stderr

    gone = [models / "azoth-runs/old", models / "azoth-runs/legacy-1", models / "azoth.js-repro",
            models / "azoth-runs/live/filegroups/general_oct26",
            models / "azoth.oof-fold-a/filegroups/general_previous",
            files["dead"], files["dead_meta"], files["retired_now"], files["retired_old"]]
    assert [p for p in gone if p.exists()] == []

    kept = [models / "azoth-runs/live", models / "azoth-runs/built", models / "azoth-last-built",
            models / "azoth.oof-fold-a", models / "azoth.oof-fold-b", models / "azoth_low_water_mark",
            models / "fresh-experiment", models / "azoth-runs/live/filegroups/keep_me", files["current"]]
    assert [p for p in kept if not p.exists()] == []
    assert (models / "azoth").is_symlink() and (models / "azoth").resolve().name == "live"


def test_snapshot_override_decides_which_matrices_are_dead(tmp_path):
    files = _tree(tmp_path)
    _run(tmp_path, "--apply", "--snapshot", OLD)
    assert files["dead"].exists() and not files["current"].exists()


def test_refuses_while_a_nightly_holds_its_lock(tmp_path):
    files = _tree(tmp_path)
    lock = tmp_path / "out/nightly.lock"
    lock.write_text("")
    with open(lock) as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = _run(tmp_path, "--apply")
    assert result.returncode == 1 and "out/nightly.lock is held" in result.stderr
    assert all(p.exists() for p in files.values())
    assert (tmp_path / "out/models/azoth-runs/old").exists()


def test_a_path_a_process_has_open_is_kept(tmp_path):
    files = _tree(tmp_path)
    with open(files["dead"]):
        # The test process itself holds the file; the script reads /proc for every process.
        result = _run(tmp_path, "--apply")
    assert result.returncode == 0, result.stderr
    # A matrix goes as a whole: its open file keeps the sibling too.
    assert files["dead"].exists() and files["dead_meta"].exists()
    assert not (tmp_path / "out/models/azoth-runs/old").exists()
    assert "dead matrix (in use, kept)" in result.stdout


def test_between_runs_the_last_completed_snapshot_decides(tmp_path):
    # A successful nightly renames snapshot to last-completed-snapshot.
    files = _tree(tmp_path)
    state = tmp_path / "out/nightly/resume"
    (state / "snapshot").rename(state / "last-completed-snapshot")
    result = _run(tmp_path, "--apply")
    assert result.returncode == 0, result.stderr
    assert files["current"].exists() and not files["dead"].exists()


def test_without_any_snapshot_it_refuses_instead_of_guessing(tmp_path):
    files = _tree(tmp_path)
    (tmp_path / "out/nightly/resume/snapshot").unlink()
    result = _run(tmp_path, "--apply")
    assert result.returncode == 1 and "pass --snapshot" in result.stderr
    assert "Traceback" not in result.stderr
    assert all(p.exists() for p in files.values())
