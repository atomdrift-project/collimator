import json

import pytest

from scripts.level_package_fp import summarize


def _write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def test_package_study_keeps_member_rollup_and_dependency_effect_separate(tmp_path):
    a, b, missing, member, unknown = (c * 64 for c in "abcmu")
    scan = {"engine": "scan", "ruleset": "rules", "default_fpr": 333, "max_fpr": 1000}
    def root(sha, verdict):
        return {"sha256": sha, "verdict": verdict, "ml": {"model": "v28.test"}, "report": "digest"}
    full = _write(tmp_path / "full", [
        {"v": 8, "files": 3, "scan": scan},
        root(a, {"class": "hostile", "in": member}),
        {"sha256": member, "verdict": {"class": "hostile"}},
        {"sha256": unknown},
        {"file": "cleave report"},
        {"decision": "unavailable"},
        {"v": 8, "files": 1, "scan": scan}, root(b, {"class": "benign"}), {"file": "cleave report"},
    ])
    def compact(sha, severity, **opts):
        return {"sha256": sha, "decision": "block" if severity == "hostile" else "allow", "severity": severity,
                "engine_version": "scan", "traits_version": "rules", "default_fpr": 333, "max_fpr": 1000,
                "effective_fpr": 333, **opts}
    baseline = _write(tmp_path / "off", [compact(b, "benign"), compact(a, "hostile")])
    dependencies = _write(tmp_path / "on", [compact(a, "hostile"), compact(b, "hostile")])

    result = summarize({a, b, missing}, full, baseline, dependencies)

    assert result["excluded"] == {"incomplete_capture": 1}
    assert result["packages"]["baseline_hostile_fraction"] == .5
    assert result["packages"]["with_dependencies_hostile_fraction"] == 1
    assert result["packages_by_listed_member_count"]["1–10"]["member_decided_hostile"] == 1
    assert result["packages_by_listed_member_count"]["0"]["newly_hostile_with_dependencies"] == 1
    assert result["members"] == {"listed": 2, "directly_observed": 1, "hostile": 1,
                                 "missing_or_inherited": 1, "observed_hostile_fraction": 1}

    _write(dependencies, [compact(a, "hostile"), compact(b, "hostile", effective_fpr=25)])
    with pytest.raises(ValueError, match="at its default"):
        summarize({a, b}, full, baseline, dependencies)
