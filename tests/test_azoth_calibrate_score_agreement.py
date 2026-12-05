import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from azoth_calibrate_score_agreement import calibrate_fresh


def test_fresh_agreement_obeys_benign_limits_in_each_view():
    rows = np.arange(5)
    labels = np.array([0, 0, 1, 1, 1])
    stored = {"new": np.array([0.9, 0.5, 0.8, 0.95, 0.2]),
              "anchor": np.array([0.2, 0.3, 0.95, 0.1, 0.1]),
              "base": np.zeros(5)}
    second = {**stored, "anchor": np.array([0.55, 0.3, 0.95, 0.1, 0.1])}
    fresh = {"new": np.array([0.85, 0.9, 0.8, 0.97]),
             "anchor": np.array([0.2, np.nan, 0.9, 0.0])}
    result = calibrate_fresh([(rows, labels, stored), (rows, labels, second)],
                             (rows[:4], labels[:4], fresh), rows[:4], np.array([], dtype=int),
                             {"thresholds": {"base": 0.5}}, "new", ("anchor",))

    assert result["addition"]["thresholds"]["new"] == np.nextafter(np.float32(0.9), np.float32(np.inf))
    [gate] = result["addition"]["conjunctions"]
    assert gate["anchor"] > second["anchor"][0]
    assert result["fresh_calibration"] == {"tp": 2, "fp": 0, "added_tp": 2, "added_fp": 0}
    assert all(view["calibration"] == result["fresh_calibration"] for view in result["snapshots"])

    with pytest.raises(ValueError, match="selected development IDs"):
        calibrate_fresh([(rows, labels, stored)], (rows[:4], labels[:4], fresh), rows[:3],
                        np.array([], dtype=int), {"thresholds": {"base": 0.5}}, "new", ("anchor",))
