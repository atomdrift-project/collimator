import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from azoth_calibrate_stable_or import calibrate


def test_shared_budget_counts_different_benign_packages_across_snapshots():
    earlier = {"general": np.array([.96, .10, .97, .995, .5], dtype=np.float32)}
    later = {"general": np.array([.10, .99, .97, .98, .999], dtype=np.float32)}
    labels = np.array([0, 0, 1, 1, 0])
    fit = np.array([True, True, True, True, False])

    result = calibrate([earlier, later], labels, fit, fp_budget=1)

    assert result["shared"]["calibration"] == {"tp": 2, "fp": 1, "malware": 2, "benign": 2}
    assert result["shared"]["other_dev"]["fp"] == 1
    assert [row["calibration"]["fp"] for row in result["snapshots"]] == [0, 1]


def test_missing_snapshot_scores_never_hide_a_false_positive():
    earlier = {"general": np.array([.98, .99, .80], dtype=np.float32)}
    later = {"general": np.array([np.nan, np.nan, .80], dtype=np.float32)}
    labels = np.array([0, 1, 1])

    result = calibrate([earlier, later], labels, np.ones(3, dtype=bool), fp_budget=0)

    assert result["shared"]["full_dev"]["fp"] == 0
    assert result["shared"]["full_dev"]["tp"] == 0
    assert result["decision"]["thresholds"]["general"] > float(earlier["general"][0])
    with pytest.raises(ValueError, match="same model routes"):
        calibrate([earlier, {"wheel": later["general"]}], labels, np.ones(3, dtype=bool), fp_budget=0)
