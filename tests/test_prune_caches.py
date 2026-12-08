"""prune_caches.py removes caches older than the current snapshot and keeps the rest."""
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prune_caches.py"


def _make(path: Path, age: float, now: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    os.utime(path, (now - age, now - age))
    return path


def test_prunes_what_predates_the_snapshot_and_keeps_the_rest(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("COLLIMATOR_MATRIX_DISK_DIR", raising=False)
    monkeypatch.delenv("COLLIMATOR_VOCAB_TMPDIR", raising=False)
    now = 2_000_000_000.0
    state = Path("out/nightly/resume")
    snapshot = _make(state / "snapshot", 100, now)
    current = state / "db" / "200"
    _make(current / "prod-general.json", 50, now)
    old_checkpoint = _make(state / "db" / "100" / "shared-vocabulary" / "v.json", 10, now)

    cache = Path("out/cache")
    old_matrix = [_make(cache / f"experiment/azoth/matrix_aa_{part}", 500, now) for part in ("Xtrain", "spec.json")]
    # One file of this key was rewritten after the snapshot, so the whole key stays.
    mixed_matrix = [_make(cache / "experiment/azoth/matrix_bb_Xtrain", 500, now),
                    _make(cache / "experiment/azoth/matrix_bb_spec.json", 50, now)]
    other_cache = _make(cache / "experiment/azoth/corpus_cc.json", 500, now)
    old_scratch = _make(cache / "matrix-scratch/matrix-old/x.npy", 500, now)
    new_scratch = _make(cache / "vocabulary/count-new/x.sqlite", 50, now)
    empty_new = cache / "vocabulary/count-empty"
    empty_new.mkdir()
    os.utime(empty_new, (now - 50, now - 50))
    old_count = _make(cache / "vocabulary/count-old/x.sqlite", 500, now)

    out = subprocess.run([sys.executable, "-I", str(SCRIPT), str(snapshot), str(current)],
                         check=True, capture_output=True, text=True).stdout
    assert "freed" in out

    for gone in [*old_matrix, old_scratch.parent, old_count.parent, old_checkpoint.parents[1]]:
        assert not gone.exists(), gone
    for kept in [*mixed_matrix, other_cache, new_scratch, empty_new, snapshot, current / "prod-general.json"]:
        assert kept.exists(), kept


def test_dry_run_removes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    now = 2_000_000_000.0
    snapshot = _make(Path("out/nightly/resume/snapshot"), 100, now)
    old = _make(Path("out/cache/experiment/azoth/matrix_aa_Xtrain"), 500, now)
    out = subprocess.run([sys.executable, "-I", str(SCRIPT), "--dry-run", str(snapshot),
                          "out/nightly/resume/db/1"], check=True, capture_output=True, text=True).stdout
    assert "would free" in out
    assert old.exists()


def test_a_fresh_run_drops_whatever_could_repeat_old_labels(tmp_path, monkeypatch):
    """The new snapshot id is often the old one, so an earlier attempt's caches would answer."""
    monkeypatch.chdir(tmp_path)
    for name in ("COLLIMATOR_MATRIX_DISK_DIR", "COLLIMATOR_VOCAB_TMPDIR", "COLLIMATOR_CORPUS_PASS_CACHE_DIR"):
        monkeypatch.delenv(name, raising=False)
    now = time.time()
    hour, month = 3600, 30 * 86400
    state = Path("out/nightly/resume")
    snapshot = _make(state / "snapshot", 2 * hour, now)      # the same pin as the earlier attempt
    current = state / "db" / "200"
    receipt = _make(current / "prod-general.json", hour, now)
    cache = Path("out/cache")
    reusable = [_make(cache / path, hour, now) for path in (
        "experiment/azoth/corpus_aa.json", "experiment/azoth/shared_matrix_bb/X.npy",
        "experiment/azoth/vocabulary_cc/v.json", "experiment/azoth/matrix_dd_Xtrain",
        "azoth-route-features/zip-200.matrix.npz", "matrix-scratch/matrix-ee/x.npy",
        "vocabulary/count-ff/x.sqlite")]
    reusable.append(_make(cache / "corpus-passes/corpus-gg.npz", month, now))
    pinned = _make(cache / "experiment/azoth/snapshot_max_id.txt", hour, now)
    research = _make(cache / "experiment/azoth/corpus_old.json", month, now)

    command = [sys.executable, "-I", str(SCRIPT), str(snapshot), str(current)]
    subprocess.run(command, check=True, capture_output=True)
    assert receipt.exists() and all(path.exists() for path in reusable), "a resume keeps them"
    subprocess.run([*command[:3], "--fresh", *command[3:]], check=True, capture_output=True)
    for path in [receipt, *reusable]:
        assert not path.exists(), path
    for path in (snapshot, pinned, research):
        assert path.exists(), path
