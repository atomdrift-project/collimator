import json
import sys

import numpy as np

from scripts import level_system_fp as system


def test_stored_floor_study_uses_exact_served_default(tmp_path, monkeypatch):
    config = {"default_severity_level": 333, "level_curve": {
        "per": 100_000_000, "a_last": 0, "a_max": 2, "l0_t": 3,
        "knots": [[1, 2], [1000, -1]], "fallback": {"l0": 0, "sweep": 0},
    }}
    (tmp_path / "config.json").write_text(json.dumps(config))
    (tmp_path / "route_policies.json").write_text('{"routes": {}}')
    np.savez(tmp_path / "score_table.npz", row_ids=[1, 2, 3, 4], labels=[0, 0, 1, 0],
             file_types=["pdf"] * 4, sha_bucket=[0, 0, 0, 255], route_names=["general"],
             logits=[[1.6, -7.0, 4.0, 10.0]])
    monkeypatch.setattr(system, "fetch_floors", lambda *_: {1: None, 2: ("hostile", "crit5"), 3: None})
    path = tmp_path / "floor.json"
    monkeypatch.setattr(sys, "argv", ["level_system_fp", "--azoth-root", str(tmp_path), "--output", str(path)])

    assert system.main() == 0

    output = json.loads(path.read_text())
    assert output["default_level"] == 333
    assert output["with_report"] == {"benign": 2, "malware": 1}
    assert set(output["levels"]) == {"FPR 0", "FPR 333"}
    assert output["levels"]["FPR 0"]["model_fp"] == 0
    assert output["levels"]["FPR 333"]["model_fp"] == 1
    assert output["levels"]["FPR 333"]["with_floor_hostile_fp"] == 2
    assert output["levels"]["FPR 333"]["model_recall"] == 100
