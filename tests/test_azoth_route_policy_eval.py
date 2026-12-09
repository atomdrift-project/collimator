"""Held-out policy evaluation includes retained OR and blend components."""

import json
import sys

import numpy as np
import pytest

from scripts import azoth_route_policy_eval as evaluate
from scripts import azoth_policy_global_metrics as global_metrics
from scripts import check_azoth_regression as publish
from scripts.compute_routed_metrics import compute_per_filetype_metrics
from collimator import ladder


@pytest.mark.parametrize("blend", [False, True])
def test_cli_evaluates_retained_components_in_saved_policy(tmp_path, monkeypatch, blend):
    route = "filegroups/retained"
    decision = ({"blend": {"routes": [route], "weights": [1.0],
                            "intercept": 0.0, "threshold": 0.5}}
                if blend else {"thresholds": {route: 0.5}})
    policy = tmp_path / "route_policies.json"
    policy.write_text(json.dumps({"routes": {"filetypes/elf": {
        "filetype": "elf", "models": ["general"],
        "levels": [{"level": 0, "hostile": {"best": decision}}],
    }}}))
    scores = tmp_path / "scores.npz"
    np.savez(scores, row_ids=np.arange(3), sha_bucket=np.zeros(3, dtype=np.int8),
             labels=np.array([0, 1, 1]), file_types=np.array(["elf"] * 3),
             file_groups=np.array(["native"] * 3),
             route_names=np.array(["general", route, "filegroups/unrelated"]),
             logits=np.array([[.1, .1, .1], [.1, .9, .9], [.9, .9, .9]], dtype=np.float32))
    output = tmp_path / "eval.json"
    monkeypatch.setattr(sys, "argv", ["evaluate", "--score-table", str(scores),
        "--route-policies", str(policy), "--output-json", str(output),
        "--output-md", str(tmp_path / "eval.md")])

    assert evaluate.main() == 0

    entry = json.loads(output.read_text())["filetypes"]["elf"]
    actual = entry["deployed_or_by_level"]["L0_hostile"]
    assert actual["tp"] == 2
    assert actual["fp"] == 0
    assert route in actual["active_routes"]
    assert "filegroups/unrelated" not in entry["slice_metrics"]["routes"]


def test_curve_reports_and_gate_match_served_fallback_on_a_benign_only_slice(tmp_path, monkeypatch):
    config = {
        "default_severity_level": 333,  # not a row of the legacy grid
        "levels": [{"level": 25, "hostile": {"thresholds": {"general": 99}, "target_per_million": .25}}],
        "level_curve": {
            "schema": ladder.CURVE_SCHEMA, "per": ladder.PER, "a_last": 0, "a_max": 2, "l0_t": 3,
            "knots": [[1, 2], [1000, -1], [10000, -4]],
            "fallback": {"l0": None, "sweep": 0},
        },
    }
    policies = {"routes": {"filetypes/zip": {
        "filetype": "zip",
        "levels": [{"level": 25, "hostile": {"best": {"thresholds": {"general": 99}}}}],
        "ladder_base": {"l0": {"thresholds": {"general": 0}}, "sweep": {}},
    }}}
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config))
    policy_path = tmp_path / "route_policies.json"
    policy_path.write_text(json.dumps(policies))
    scores = tmp_path / "scores.npz"
    np.savez(scores, row_ids=np.arange(5), sha_bucket=np.array([0, 0, 0, 0, 255]),
             labels=np.array([1, 0, 0, 0, 0]), file_types=np.array(["whl", "whl", "other", "other", "other"]),
             file_groups=np.array(["archive", "archive", "", "", ""]),
             route_names=np.array(["general", "filegroups/archive"]),
             logits=np.array([[4., -4., -10., -10., 10.], [0., 0., 4., 3., 10.]], dtype=np.float32))
    # The max phase-2 shift in the file is 2, not the calibration tool's 8.
    # These fallback scores fire at the served default under either route.
    output = tmp_path / "route_policy_eval_oof.json"
    monkeypatch.setattr(sys, "argv", ["evaluate", "--score-table", str(scores),
        "--config", str(config_path), "--route-policies", str(policy_path),
        "--output-json", str(output), "--output-md", str(tmp_path / "eval.md")])
    assert evaluate.main() == 0
    report = json.loads(output.read_text())
    payload = report["filetypes"]
    assert report["rows"] == 4
    assert payload["whl"]["deployed_or_by_level"]["L0_hostile"]["tp"] == 1
    assert payload["whl"]["deployed_or_summary"]["decision_source"] == "filetype_base"
    fallback = payload["other"]["deployed_or_summary"]
    assert (fallback["decision_source"], fallback["fp"], fallback["recall"]) == ("general_fallback", 2, None)
    assert publish._pool(report, 333) == publish.Pooled(tp=1, fp=2, malware=1, benign=3)
    publish._check_curve_report(tmp_path, report)
    authored = compute_per_filetype_metrics(scores, policy_path, with_ci=False)
    assert authored["operating_level"] == 333
    assert authored["served_curve_sha256"] == report["served_curve_sha256"]
    assert (authored["all_files"]["ensemble"]["tp"], authored["all_files"]["ensemble"]["fp"]) == (1, 2)
    incomplete = json.loads(output.read_text())
    del incomplete["filetypes"]["other"]["deployed_or_by_level"]["L333_hostile"]
    assert publish._pool(incomplete, 333) is None

    result_path = tmp_path / "global.json"
    monkeypatch.setattr(sys, "argv", ["global", "--score-table", str(scores),
        "--config", str(config_path), "--policy", str(policy_path), "--fail-on-budget",
        "--output", str(result_path), "--markdown", str(tmp_path / "global.md")])
    assert global_metrics.main() == 1
    result = json.loads(result_path.read_text())
    assert result["served_curve_sha256"] == report["served_curve_sha256"]
    assert result["operating_level"] == 333
    assert result["budget_gate_level"] == 333
    by_level = {entry["level"]: entry["hostile"] for entry in result["levels"]}
    assert by_level[333]["budget_gated"]
    assert by_level[333]["fp"] == 2
    assert by_level[333]["exceeded_routes"] == ["filetypes/other"]
    assert by_level[0]["target_per_100M"] == 0.5
    assert by_level[0]["budget"] == 0

    # Staging strips diagnostics, but changing a fallback cut invalidates the report.
    policies["routes"]["filetypes/zip"]["levels"][0]["hostile"]["candidates"] = [{"diagnostic": True}]
    policy_path.write_text(json.dumps(policies))
    publish._check_curve_report(tmp_path, report)
    config["level_curve"]["fallback"]["sweep"] = 100
    config_path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="does not match"):
        publish._check_curve_report(tmp_path, report)
    assert publish.main(["--staged", str(tmp_path), "--deployed", str(tmp_path / "no-incumbent")]) == 2


def test_publish_gate_needs_review_before_comparing_different_units(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("AZOTH_ALLOW_REGRESSION", raising=False)
    for name, units in (("staged", 100_000_000), ("deployed", 10_000_000)):
        root = tmp_path / name
        root.mkdir()
        config = {"default_severity_level": 25, "level_curve": {"per": units}}
        policies = {"routes": {}}
        report = {"decision_rule": "served_curve", "default_level": 25, "partition": "test",
                  "served_curve_sha256": ladder.curve_identity(config, policies)}
        (root / "config.json").write_text(json.dumps(config))
        (root / "route_policies.json").write_text(json.dumps(policies))
        (root / publish.EVAL_FILE).write_text(json.dumps(report))
    assert publish.main(["--staged", str(tmp_path / "staged"), "--deployed", str(tmp_path / "deployed")]) == 2
    assert "not on the same scale" in capsys.readouterr().err
