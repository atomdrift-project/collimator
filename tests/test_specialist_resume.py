"""A rerun reuses only groups finished after the general they were built on."""
import importlib.util
import os
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "azoth_specialist_suite_under_test", Path(__file__).resolve().parents[1] / "scripts" / "azoth_specialist_suite.py")
suite = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(suite)


def _touch(path: Path, when: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    os.utime(path, (when, when))
    return path


def test_a_group_is_current_only_if_finished_after_its_general(tmp_path):
    general = _touch(tmp_path / "general" / "feature_spec.json", 1000)
    done = tmp_path / "filetypes" / "zip"
    assert not suite._finished_since(done, general)               # nothing there yet
    _touch(done / "benchmark.json", 1500)
    assert suite._finished_since(done, general)                    # trained after the general
    _touch(done / "benchmark.json", 900)
    assert not suite._finished_since(done, general)                # left over from an older general
    _touch(done / "benchmark.json", 1000)
    assert suite._finished_since(done, general)                    # same instant counts as current


def test_a_retrained_general_retires_every_older_group(tmp_path):
    general = _touch(tmp_path / "general" / "feature_spec.json", 1000)
    groups = [_touch(tmp_path / "filegroups" / name / "benchmark.json", 1100 + i)
              for i, name in enumerate(("native", "scripts"))]
    assert all(suite._finished_since(g.parent, general) for g in groups)
    os.utime(general, (2000, 2000))
    assert not any(suite._finished_since(g.parent, general) for g in groups)


def test_a_missing_general_never_reuses_anything(tmp_path):
    done = tmp_path / "filetypes" / "zip"
    _touch(done / "benchmark.json", 5000)
    assert not suite._finished_since(done, tmp_path / "general" / "feature_spec.json")


def test_a_filegroup_and_a_filetype_with_the_same_name_keep_separate_slots():
    group = {"kind": "filegroup", "name": "text"}
    kind = {"kind": "filetype", "name": "text"}
    assert suite._slot_key(group) != suite._slot_key(kind)
    results: list = [{"kind": "general"}, None, None]
    slots = {suite._slot_key(group): 1, suite._slot_key(kind): 2}
    results[slots[suite._slot_key(group)]] = {"kind": "filegroup", "name": "text"}
    results[slots[suite._slot_key(kind)]] = {"kind": "filetype", "name": "text"}
    suite._require_every_slot_filled(results, slots)           # both filled: fine


def test_an_unfilled_slot_is_reported_by_name_instead_of_leaving_a_null_in_the_summary():
    import pytest
    slots = {("filegroup", "text"): 1, ("filetype", "text"): 2}
    with pytest.raises(RuntimeError, match="filegroup.*text"):
        suite._require_every_slot_filled([{}, None, {"name": "text"}], slots)
