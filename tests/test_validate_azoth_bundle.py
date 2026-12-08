"""Tests for the fast-fail structural gates in validate_azoth_bundle.

These run locally before the litmus build + Rust scan, so a corrupt bundle
fails in ~1s instead of minutes into the deploy gate. The load-bearing case is
``_blend_errors``: a learned blend's ``routes`` are paired positionally with a
float ``weights`` vector, and a route-pruner or writer that desyncs them
produces the ``blend routes/weights length mismatch`` the deployed Rust loader
rejects at scan time.
"""

import importlib.util
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))
_SCRIPT = _ROOT / "scripts" / "validate_azoth_bundle.py"
_spec = importlib.util.spec_from_file_location("validate_azoth_bundle", _SCRIPT)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
_blend_errors = _mod._blend_errors


def _policy_with_blend(blend):
    return {
        "routes": {
            "filetypes/crx": {
                "levels": [{"level": 3, "hostile": {"best": {"blend": blend}}}]
            }
        }
    }


def _blend(routes, weights):
    return {"routes": list(routes), "weights": list(weights),
            "intercept": 0.97, "transform": "logit", "threshold": 0.48}


def test_aligned_blend_passes():
    policy = _policy_with_blend(_blend(["general", "filetypes/crx"], [0.27, 1.83]))
    assert _blend_errors(policy) == []


def test_misaligned_blend_flagged():
    policy = _policy_with_blend(_blend(["general"], [0.27, 1.83]))
    errors = _blend_errors(policy)
    assert len(errors) == 1
    assert "routes/weights length mismatch" in errors[0]
    assert "1 routes vs 2 weights" in errors[0]


def test_empty_routes_flagged():
    policy = _policy_with_blend(_blend([], []))
    errors = _blend_errors(policy)
    assert len(errors) == 1
    assert "no routes" in errors[0]


def test_blend_in_candidates_list_is_walked():
    # Blends also live under levels[].hostile.candidates[]; the walk must reach
    # list-nested blends, not just the chosen best.
    policy = {
        "routes": {
            "filetypes/crx": {
                "levels": [{
                    "level": 3,
                    "hostile": {"candidates": [
                        {"blend": _blend(["general", "filetypes/crx"], [0.1, 0.2])},
                        {"blend": _blend(["general"], [0.1, 0.2])},
                    ]},
                }]
            }
        }
    }
    errors = _blend_errors(policy)
    assert len(errors) == 1
    assert "candidates[1]/blend" in errors[0]


def test_no_blends_no_errors():
    policy = {"routes": {"filetypes/crx": {"levels": [
        {"level": 3, "hostile": {"best": {"thresholds": {"general": 0.9}}}}
    ]}}}
    assert _blend_errors(policy) == []


def test_level_policy_requires_calibration_counts():
    policy = {"routes": {"filetypes/whl": {"levels": [
        {"level": 0, "hostile": {"best": {"tp": 1, "fp": 0}}},
        {"level": 25, "hostile": {"best": {"thresholds": {"general": 0.9}}}},
    ]}}}
    assert _mod._level_monotonicity_errors(policy) == [
        "filetypes/whl hostile: L25 missing calibration counts fp, tp",
    ]


def test_trait_path_depth_requires_runtime_support(tmp_path):
    _trait_path_depth_errors = _mod._feature_spec_errors
    route_dir = tmp_path / "filetypes" / "crx"
    route_dir.mkdir(parents=True)
    spec_path = route_dir / "feature_spec.json"

    # Specs that predate the field were built at scan's depth.
    spec_path.write_text('{"feature_names": []}')
    assert _trait_path_depth_errors(tmp_path, "filetypes/crx") == []

    spec_path.write_text('{"feature_names": [], "trait_path_depth": 5}')
    assert _trait_path_depth_errors(tmp_path, "filetypes/crx") == [
        "filetypes/crx: trait_path_depth=5 requires model ABI >=19"
    ]
    spec_path.write_text('{"feature_names": [], "trait_path_depth": 5, "abi_version": 19}')
    assert _trait_path_depth_errors(tmp_path, "filetypes/crx") == []
    for depth in (0, -1, True, "5"):
        spec_path.write_text(json.dumps({"trait_path_depth": depth, "abi_version": 19}))
        assert _trait_path_depth_errors(tmp_path, "filetypes/crx")


def test_median_requires_runtime_spec_version(tmp_path):
    path = tmp_path / "general" / "feature_spec.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"ensemble_aggregation": "median", "version": 23, "abi_version": 20}))
    assert _mod._feature_spec_errors(tmp_path, "general") == ["general: median aggregation requires spec version >= 24"]
    path.write_text(json.dumps({"ensemble_aggregation": "median", "version": 24, "abi_version": 20}))
    assert _mod._feature_spec_errors(tmp_path, "general") == []


def test_package_findings_requires_fixed_layout(tmp_path):
    path = tmp_path / "filegroups" / "npm_package_findings" / "feature_spec.json"
    _mod.FeatureSpec.package_findings().save(path)
    assert _mod._feature_spec_errors(tmp_path, "filegroups/npm_package_findings") == []

    data = json.loads(path.read_text())
    data["feature_names"].reverse()
    path.write_text(json.dumps(data))
    errors = _mod._feature_spec_errors(tmp_path, "filegroups/npm_package_findings")
    assert len(errors) == 1
    assert "ordered v25 bucket layout" in errors[0]


def _curve(**overrides):
    curve = {"schema": "azoth.level_curve.v1", "a_last": 0.0, "a_max": 8.0, "l0_t": 9.0,
             "knots": [[1.0, 8.0], [10.0, 5.0], [100.0, 2.0]], "fallback": {"l0": 0.9999, "sweep": 0.999}}
    return {**curve, **overrides}


def _curve_policy(base=True):
    route = {"filetype": "pe", "levels": [{"level": 0, "hostile": {"best": {"thresholds": {"general": 0.99}}}}]}
    if base:
        route["ladder_base"] = {"l0": {"thresholds": {"general": 0.99}}, "sweep": {"thresholds": {"general": 0.9}}}
    return {"routes": {"filetypes/pe": route}}


def _spec(tmp_path, version):
    path = tmp_path / "general" / "feature_spec.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"version": version}))


def test_a_valid_level_curve_passes(tmp_path):
    _spec(tmp_path, 28)
    assert _mod._level_curve_errors(tmp_path, {"level_curve": _curve()}, _curve_policy(), {"general"}) == []
    assert _mod._level_curve_errors(tmp_path, {}, _curve_policy(base=False), {"general"}) == []


def test_level_curve_defects_are_reported(tmp_path):
    _spec(tmp_path, 28)
    def errors(curve, policy=None):
        return _mod._level_curve_errors(tmp_path, {"level_curve": curve}, policy or _curve_policy(), {"general"})
    assert "schema" in errors(_curve(schema="azoth.level_curve.v0"))[0]
    assert any("descending" in e for e in errors(_curve(knots=[[1.0, 8.0], [10.0, 8.0]])))
    assert any("ascending" in e for e in errors(_curve(knots=[[10.0, 8.0], [1.0, 5.0]])))
    assert any("largest level" in e for e in errors(_curve(knots=[[1.0, 8.0], [70000.0, 5.0]])))
    assert any("l0_t" in e for e in errors(_curve(l0_t=7.0)))
    assert any("fallback" in e for e in errors(_curve(fallback={"l0": float("inf"), "sweep": None})))
    assert any("ladder_base" in e for e in errors(_curve(), _curve_policy(base=False)))


def test_a_level_curve_bundle_needs_stamped_specs(tmp_path):
    _spec(tmp_path, 27)
    assert any("spec version >= 28" in e
               for e in _mod._level_curve_errors(tmp_path, {"level_curve": _curve()}, _curve_policy(), {"general"}))


def test_a_stamped_spec_recovers_its_calibrated_revision(tmp_path):
    import hashlib

    from collimator import ladder
    raw = b'{\n  "version": 20,\n  "abi_version": 20,\n  "feature_names": ["a"]\n}\n'
    route = tmp_path / "general"
    route.mkdir()
    (route / "feature_spec.json").write_bytes(ladder.stamp_spec_version(raw, 28))
    stamp = {"from": 20, "to": 28, "calibrated_spec_revision": hashlib.sha256(raw).hexdigest()}
    (route / ladder.SPEC_STAMP_FILE).write_text(json.dumps(stamp))
    assert ladder.calibrated_spec_revision(route) == hashlib.sha256(raw).hexdigest()
    # Anything beyond the version digits breaks the calibrated identity.
    (route / "feature_spec.json").write_bytes(ladder.stamp_spec_version(raw, 28).replace(b'"a"', b'"b"'))
    import pytest
    with pytest.raises(ValueError, match="beyond"):
        ladder.calibrated_spec_revision(route)


def test_a_leveled_bundle_names_its_default_level():
    path = Path("config.json")
    assert _mod._default_level_errors({}, path) == []  # no levels: nothing to name
    assert _mod._default_level_errors({"level_curve": {}, "default_severity_level": 4000}, path) == []
    for bad in (None, 25.0, True, -1, 70000):
        config = {"levels": [{"level": 0}], "default_severity_level": bad}
        assert "default_severity_level" in _mod._default_level_errors(config, path)[0]
