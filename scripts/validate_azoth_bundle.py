#!/usr/bin/env python3
"""Validate internal references in a deployed Azoth bundle."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# scripts/ isn't on sys.path by default when invoked as a CLI; add the
# package root so `from collimator.bundle import ...` works without an editable
# install during ad-hoc validation.
_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from collimator import bundle, cache_identity, export, model_bounds  # noqa: E402  — late import after sys.path patch
from collimator.features import DEFAULT_TRAIT_PATH_DEPTH, ENSEMBLE_AGGREGATION_SPEC_VERSION, FeatureSpec  # noqa: E402


def _load_json(path: Path) -> dict[str, Any]:
    with open(path) as f:
        data = json.load(
            f,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"non-standard JSON constant {value}"),
            ),
        )
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: expected JSON object")
    return data


def _route_path(root: Path, route: str) -> Path:
    if route == "general":
        return root / "general"
    return root / route


def _route_exists(root: Path, route: str) -> bool:
    route_dir = _route_path(root, route)
    return bundle.has_model(route_dir) and (route_dir / "feature_spec.json").is_file()


def _ensemble_feature_count_errors(root: Path, route: str) -> list[str]:
    """Catch the failure mode where a multi-seed bundle has members with
    different feature counts — e.g. a stale `seed_<S>.txt` from a prior run
    that used a different feature spec lingers next to fresh seeds. The
    runtime detects this when loading the model, but only after the entire
    deploy pipeline has run; checking it here saves ~11 hours.
    """
    route_dir = _route_path(root, route)
    files = bundle.model_files(route_dir)
    if len(files) < 2:
        return []
    counts: dict[Path, int] = {}
    for path in files:
        if path.suffix != ".txt":
            continue
        with open(path) as f:
            for line in f:
                if line.startswith("max_feature_idx="):
                    counts[path] = int(line.split("=", 1)[1].strip()) + 1
                    break
                if line.startswith("Tree="):
                    break
    if len(set(counts.values())) <= 1:
        return []
    detail = ", ".join(f"{p.name}={n}" for p, n in sorted(counts.items()))
    return [f"{route}: ensemble members disagree on feature count ({detail})"]


def _feature_spec_errors(root: Path, route: str) -> list[str]:
    """Require a spec format that the runtime can interpret as intended."""
    path = _route_path(root, route) / "feature_spec.json"
    with path.open() as f:
        spec = json.load(f)
    depth = spec.get("trait_path_depth", DEFAULT_TRAIT_PATH_DEPTH)
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1:
        return [f"{route}: invalid trait_path_depth={depth!r}; expected a positive integer"]
    abi = spec.get("abi_version", 18)
    if depth != DEFAULT_TRAIT_PATH_DEPTH and (
        isinstance(abi, bool) or not isinstance(abi, int) or abi < 19
    ):
        return [f"{route}: trait_path_depth={depth} requires model ABI >=19"]
    aggregation = spec.get("ensemble_aggregation", "mean")
    if aggregation not in ("mean", "median"):
        return [f"{route}: unsupported ensemble aggregation {aggregation!r}"]
    version = spec.get("version")
    if aggregation == "median" and (type(version) is not int or version < ENSEMBLE_AGGREGATION_SPEC_VERSION):
        return [f"{route}: median aggregation requires spec version >= {ENSEMBLE_AGGREGATION_SPEC_VERSION}"]
    package_findings = spec.get("package_findings_v1", False)
    if not isinstance(package_findings, bool):
        return [f"{route}: package_findings_v1 must be a boolean"]
    has_package_shapes = any(isinstance(name, str) and name.startswith("package_shape:")
                             for name in (spec.get("feature_names") or ()))
    if package_findings or has_package_shapes:
        try:
            FeatureSpec.load(path)
        except (KeyError, TypeError, ValueError) as error:
            layout = "package findings" if package_findings else "package shapes"
            return [f"{route}: invalid {layout} feature spec: {error}"]
    return []


def _policy_routes(policy: dict[str, Any]) -> set[str]:
    routes: set[str] = set()
    for route_name, route in policy.get("routes", {}).items():
        if not str(route_name).startswith("filetypes/"):
            raise SystemExit(f"route_policies.json: unexpected route key {route_name!r}")
        for level in route.get("levels", []):
            for severity in ("hostile",):
                best = level.get(severity, {}).get("best", {})
                thresholds = best.get("thresholds", {})
                if not isinstance(thresholds, dict):
                    raise SystemExit(
                        f"route_policies.json: {route_name} L{level.get('level')} {severity} thresholds must be an object",
                    )
                routes.update(str(name) for name in thresholds)
                routes.update(str(name) for name in (best.get("blend") or {}).get("routes", []))
                conjunctions = best.get("conjunctions", [])
                if isinstance(conjunctions, list):
                    for group in conjunctions:
                        if isinstance(group, dict):
                            routes.update(group)
    return routes


def _blend_errors(policy: dict[str, Any]) -> list[str]:
    """Structural check on learned-blend policies: ``routes`` is paired
    positionally with a float ``weights`` vector, so the two must be the same
    length and non-empty. A mismatch means a writer or route-pruner desynced the
    arrays (e.g. dropping a route name without its weight); the deployed Rust
    loader rejects such a blend at scan time, so fail here — one second locally,
    before the litmus build — rather than minutes into the deploy gate."""
    errors: list[str] = []

    def walk(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            if isinstance(obj.get("routes"), list) and isinstance(obj.get("weights"), list):
                routes, weights = obj["routes"], obj["weights"]
                if len(routes) != len(weights):
                    errors.append(
                        f"{path}: blend routes/weights length mismatch "
                        f"({len(routes)} routes vs {len(weights)} weights)"
                    )
                elif not routes:
                    errors.append(f"{path}: blend has no routes")
            for key, val in obj.items():
                walk(val, f"{path}/{key}")
        elif isinstance(obj, list):
            for i, val in enumerate(obj):
                walk(val, f"{path}[{i}]")

    walk(policy.get("routes", {}), "routes")
    return errors


def _conjunction_errors(policy: dict[str, Any]) -> list[str]:
    errors = []
    for name, route in policy.get("routes", {}).items():
        for item in route.get("levels", []):
            for severity in ("hostile", "suspicious"):
                best = (item.get(severity) or {}).get("best") or {}
                groups = best.get("conjunctions", [])
                location = f"{name} L{item['level']} {severity}"
                if groups and best.get("blend"):
                    errors.append(f"{location}: a policy cannot combine a learned blend with conjunctions")
                if not isinstance(groups, list) or any(
                    not isinstance(group, dict) or not group or
                    any(type(value) not in (int, float) or not 0 <= value <= 1 for value in group.values())
                    for group in groups
                ):
                    errors.append(f"{location}: conjunction thresholds must be nonempty and within [0, 1]")
    return errors


def _level_monotonicity_errors(policy: dict[str, Any]) -> list[str]:
    """A route's grid must not fire on more of its slice at a strict level than
    at a looser one.

    litmus reports the LOWEST level at which a file fires and grades
    ``fired_level <= deploy_level`` as hostile, so a policy that fires at a
    strict level is hostile at every deploy level. A grid where the strict
    level reaches further than the loose one therefore inverts the meaning of
    the whole scale. The 2026-08-04 bundle shipped filetypes/odf an L0 general
    threshold of 8.07e-06 and graded benign OpenDocument files hostile.

    ``azoth_route_policy_search`` enforces this by construction
    (``_enforce_level_dominance``); this is the deploy-time gate that the
    bundle on disk actually holds it — including bundles carried forward from
    an earlier run.
    """
    errors: list[str] = []
    for route_key, entry in (policy.get("routes") or {}).items():
        levels = sorted(entry.get("levels") or [], key=lambda item: int(item["level"]))
        for severity in ("hostile",):
            prev = None
            prev_level = None
            for level_item in levels:
                best = (level_item.get(severity) or {}).get("best")
                if not best:
                    continue
                level_no = int(level_item["level"])
                missing = sorted({"tp", "fp"} - best.keys())
                if missing:
                    errors.append(f"{route_key} {severity}: L{level_no} missing calibration counts {', '.join(missing)}")
                    continue
                if prev is not None:
                    for field, label in (("tp", "malware"), ("fp", "benign")):
                        if int(prev[field] or 0) > int(best[field] or 0):
                            errors.append(
                                f"{route_key} {severity}: L{prev_level} fires on more "
                                f"{label} than L{level_no} "
                                f"({field} {prev[field]} > {best[field]})",
                            )
                prev, prev_level = best, level_no
    return errors


def _calibration_errors(root: Path, config: dict, policy: dict) -> list[str]:
    errors = []
    for name, document in (("config.json", config), ("route_policies.json", policy)):
        if document.get("fit_partition") != "dev" or document.get("score_space") != "raw":
            errors.append(f"{name}: calibration must use production raw scores on dev; rebuild calibration")
    if not config.get("score_table_hash") or config.get("score_table_hash") != policy.get("score_table_hash"):
        errors.append("config and route policies must use the same score table")
    records = {item["route"]: item for item in config.get("models", [])}
    for route in {"general"} | set(records) | _policy_routes(policy):
        directory = root / route
        if not _route_exists(root, route):
            continue
        record = records.get(route, {})
        if record.get("model_revision") != cache_identity.model_revision(directory):
            errors.append(f"{route}: model differs from calibration or lacks identity; recalibrate")
        import hashlib
        if record.get("spec_revision") != hashlib.sha256((directory / "feature_spec.json").read_bytes()).hexdigest():
            errors.append(f"{route}: feature spec differs from calibration or lacks identity; recalibrate")
        try:
            cache_identity.require_reserved_dev(directory)
            bounds = model_bounds.probability_bounds(directory)
        except (ValueError, OSError) as exc:
            errors.append(str(exc))
            continue
        if bounds is not None:
            for item in config.get("levels", []):
                threshold = item.get("hostile", {}).get("thresholds", {}).get(route)
                if threshold is not None and bounds[1] < threshold < 1:
                    errors.append(f"{route} L{item['level']}: threshold {threshold:.6g} exceeds model upper bound {bounds[1]:.6g}")
    return errors


def validate(root: Path) -> list[str]:
    config_path = root / "config.json"
    policy_path = root / "route_policies.json"
    config = _load_json(config_path)
    policy = _load_json(policy_path)
    errors: list[str] = []

    if config.get("schema") != "azoth.routed_ensemble.v1":
        errors.append(f"{config_path}: unsupported schema {config.get('schema')!r}")
    if policy.get("schema") != "azoth.route_policy_search.v1":
        errors.append(f"{policy_path}: unsupported schema {policy.get('schema')!r}")
    for check in (bundle.npm_member_pool_files, bundle.npm_source_linked_files):
        try:
            check(root, config)
        except ValueError as error:
            errors.append(str(error))

    if not _route_exists(root, "general"):
        errors.append("general route is missing model file or feature_spec.json")

    configured_routes = {str(item.get("route")) for item in config.get("models", [])}
    configured_routes.discard("None")
    configured_routes.add("general")
    policy_routes = _policy_routes(policy)

    for route in sorted(configured_routes | policy_routes):
        if not _route_exists(root, route):
            errors.append(f"{route}: referenced but missing model file or feature_spec.json")
        else:
            errors.extend(_ensemble_feature_count_errors(root, route))
            errors.extend(_feature_spec_errors(root, route))
            # Degenerate routes must never ship: they carry no signal and
            # (being .txt-only constant predictors) can't even export to ONNX.
            # Calibration drops them upstream; this is the hard deploy gate.
            if export.route_model_is_degenerate(_route_path(root, route)):
                errors.append(f"{route}: constant-predictor model must not be deployed")
            # ONNX-only deploy: litmus no longer loads .txt/.json. Any native
            # dump in the staged bundle means a seed has no .onnx sibling.
            native = sorted(
                p.name
                for p in bundle.model_files(_route_path(root, route))
                if p.suffix != ".onnx"
            )
            if native:
                errors.append(f"{route}: non-ONNX model(s) {native} must not be deployed")

    for route_name, route in policy.get("routes", {}).items():
        filetype = str(route.get("filetype", ""))
        expected = f"filetypes/{filetype}"
        if route_name != expected:
            errors.append(f"{route_name}: filetype field {filetype!r} does not match route key")
        group = route.get("filegroup")
        if group is not None:
            mapped = config.get("filetype_to_group", {}).get(filetype)
            if mapped != group:
                errors.append(
                    f"{route_name}: filegroup {group!r} does not match config mapping {mapped!r}",
                )

    errors.extend(_calibration_errors(root, config, policy))
    errors.extend(_blend_errors(policy))
    errors.extend(_conjunction_errors(policy))
    errors.extend(_level_monotonicity_errors(policy))

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", default=Path("out/models/azoth"))
    args = parser.parse_args()

    errors = validate(args.root)
    if errors:
        for error in errors:
            print(f"error: {error}")
        return 1
    print(f"azoth bundle ok: {args.root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
