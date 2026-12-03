"""prune_caches.py removes caches older than the current snapshot and keeps the rest."""
import os
import subprocess
import sys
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
