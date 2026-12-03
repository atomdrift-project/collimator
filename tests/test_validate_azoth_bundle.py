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
