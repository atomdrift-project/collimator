import json
import subprocess
import sys

import pytest

from scripts import check_severity_level_sync as sync
from scripts import verify_azoth_litmus_runtime as runtime


@pytest.mark.parametrize("default,expected", [(333, 0), (0, 0), (32767, 0), (True, 1), (None, 1), (32768, 1)])
def test_release_policy_accepts_model_recommendations_not_just_legacy_25(tmp_path, default, expected):
    (tmp_path / "config.json").write_text(json.dumps({"default_severity_level": default}))
    (tmp_path / "src").mkdir()
    (tmp_path / "src/model.rs").write_text("pub const DEFAULT_SEVERITY_LEVEL: u16 = 25;\n")
    args = ["--staged", str(tmp_path), "--litmus-dir", str(tmp_path)]
    assert sync.main(args) == expected
    (tmp_path / "src/model.rs").write_text("pub const DEFAULT_SEVERITY_LEVEL: u16 = 24;\n")
    assert sync.main(args) == 1


@pytest.mark.parametrize("stamp,expected", [
    ({"cutoff": 333}, 0), ({"default_fpr": 333}, 0), ({"cutoff": 25}, 1), ({}, 1),
    ({"cutoff": 333, "effective_fpr": 333}, 1), ({"cutoff": 333, "level": 333}, 1),
])
def test_runtime_verifier_checks_the_actual_scan_stamp(tmp_path, monkeypatch, stamp, expected):
    (tmp_path / "config.json").write_text('{"default_severity_level":333}')
    output = "\n".join(map(json.dumps, [
        {"v": 8, "scan": stamp, "files": 1},
        {"ml": {"mods": [{"rte": "az/native"}]}},
    ]))
    monkeypatch.setattr(runtime.subprocess, "run", lambda *_, **__: subprocess.CompletedProcess([], 0, output, ""))
    monkeypatch.setattr(sys, "argv", ["verify", "--models-dir", str(tmp_path), "--required-model", "az/native"])
    assert runtime.main() == expected
