#!/usr/bin/env python3
"""Validate an already-trained Autocollie candidate with the normal Azoth gates."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from collimator import bundle, cache_identity, data, filegroups, model_config


REPO = Path(__file__).resolve().parents[1]
ROUTE_NAME = re.compile(r"[a-z0-9][a-z0-9_.+\-]*")
EVAL_FILE = "route_policy_eval_oof.json"
INPUT_FILES = (
    "feature_spec.json", "training_provenance.json", "training_config.json", "benchmark.json",
    "calibration_scores.npz", "threshold_scores.npz",
)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read_candidate(repo: Path, key: str, root: Path, expected_revision: str, scope_path: Path | None):
    # Resolve the target from the keyed history rather than user-supplied route paths.
    run = json.loads((repo / "out/experiments/azoth/runs" / (key + ".json")).read_text())
    if run.get("experiment_key") != key:
        raise ValueError(f"run record does not match {key}")
    summary = json.loads((root / "specialists.json").read_text())
    scopes = filegroups.load_scoped_filegroup_routes(scope_path) if scope_path is not None else {}
    by_route = {}
    for filetype, routes in scopes.items():
        for route in routes:
            by_route.setdefault(route, []).append(filetype)

    directories = {}
    target = run.get("route")
    for row in summary["results"]:
        kind, name = row["kind"], row["name"]
        if kind == name == "general":
            route = "general"
        elif kind in {"filetype", "filegroup"} and ROUTE_NAME.fullmatch(name):
            route = f"{kind}s/{name}"
        else:
            raise ValueError(f"invalid staged summary entry {kind}/{name}")
        if route in directories or route.endswith("_frozen"):
            raise ValueError(f"duplicate or frozen route in staged inputs: {route}")
        directory = root / route
        cache_identity.require_reserved_dev(directory)
        if any(path.suffix != ".onnx" for path in bundle.model_files(directory)):
            raise ValueError(f"{route} requires an ONNX ensemble")
        if kind == "filegroup" and name not in filegroups.TRAINED_GROUPS:
            if route not in by_route:
                raise ValueError(f"{route} requires an explicit scoped filegroup registry")
            expected_types = set(data.expand_route_filetypes(tuple(by_route[route])))
            if set(row.get("file_types", ())) != expected_types:
                raise ValueError(f"{route} summary filetypes disagree with the scoped registry")
        directories[route] = directory

    if target not in directories or "general" not in directories:
        raise ValueError(f"staged inputs must include General and the target {target!r}")
    if unknown := by_route.keys() - directories.keys():
        raise ValueError(f"scope registry refers to unstaged models: {', '.join(sorted(unknown))}")
    if cache_identity.model_revision(directories[target]) != expected_revision:
        raise ValueError(f"source weights for {target} do not match the requested revision")
    return target, summary, directories, scopes


def copy_inputs(root: Path, summary: dict, directories: dict, scopes: dict,
                reuse_scores_from: Path | None = None) -> None:
    ordered_routes = list(directories)
    rows = []
    for route, row in zip(ordered_routes, summary["results"], strict=True):
        directory = directories[route]
        target = root / route
        target.mkdir(parents=True)
        # Copy rather than symlink, so validation can safely rewrite its inputs.
        filenames = [directory / name for name in INPUT_FILES]
        filenames.extend(bundle.model_files(directory))
        if route == "general" and directory / "model.txt" not in filenames:
            filenames.append(directory / "model.txt")
        for source in filenames:
            if source.is_file():
                dest = target / source.relative_to(directory)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
        if reuse_scores_from is not None:
            reference = reuse_scores_from / route
            spec = reference / "feature_spec.json"
            if (spec.is_file() and bundle.has_model(reference)
                    and cache_identity.model_revision(reference) == cache_identity.model_revision(target)
                    and sha256(spec) == sha256(target / "feature_spec.json")):
                filename = "threshold_scores.npz" if route == "general" else "calibration_scores.npz"
                cached = reference / filename
                # The normal threshold and calibration gates check cache identity,
                # corpus, and snapshot before accepting these copied files.
                if cached.is_file() and not (target / filename).exists():
                    shutil.copy2(cached, target / filename)
        rows.append(row | {"output_dir": str(target)})
    bundle.atomic_write_json(root / "specialists.json", summary | {"output_root": str(root), "results": rows})
    if scopes:
        bundle.atomic_write_json(root / "scoped-filegroups.json", scopes)


def revision(directory: Path) -> tuple[str, str]:
    return cache_identity.model_revision(directory), sha256(directory / "feature_spec.json")


def json_document(path: Path) -> dict:
    return json.loads(path.read_text()) if path.is_file() else {}


def read_promotion_run(repo: Path, key: str, target: Path) -> dict:
    runs = repo / "out/experiments/azoth/runs"
    run = json_document(runs / f"{key}.json")
    model_revision, spec_revision = revision(target)
    provenance = json_document(runs / f"{key}_training_provenance.json")
    if (provenance.get("model_revision") != model_revision or provenance.get("spec_revision") != spec_revision):
        raise ValueError("the run's saved provenance must match the staged model and feature specification")
    return run


def rebase_companions(directories: dict, route: str, deployed: Path, trained: Path, ledger: dict) -> None:
    for name, directory in directories.items():
        if name == route:
            continue
        staged = revision(directory)
        current = revision(trained / name)
        if staged == current:
            continue
        prior = ledger.get("routes", {}).get(name, {})
        if (prior.get("source") != "autocollie_staged_validation"
                or (prior.get("model_revision"), prior.get("feature_spec_sha256")) != current
                or staged != revision(deployed / name)):
            raise ValueError(f"staged companion {name} differs from the current trained model")
        directories[name] = trained / name


def accepted_config(repo: Path, root: Path, run: dict, receipt: dict) -> dict:
    route, key = receipt["route"], receipt["experiment_key"]
    configs = repo / "model-configs"
    spec = run["experiment_spec"]
    config = {
        "schema": model_config.SCHEMA, "route": route, "experiment_key": key,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "train_config": run["train_config"] | {"seed": spec["seed"], "learner": run["learner"]},
        "feature_env": dict(run["feature_env"]), "ensemble_seeds": run["ensemble_seeds"],
        "min_malware_training_score": spec["filters"]["min_malware_training_score"],
        "provenance": {"source": "autocollie_staged_validation", "validation": str(root),
                       "model_revision": receipt["model_revision"]},
    }
    if route == "general":
        # The 24-tree training settings only describe the continuation. OOF
        # builds must still train their independent General seed from scratch.
        incumbent = json_document(model_config.config_path(configs, route))
        for field in ("train_config", "feature_env", "ensemble_seeds", "min_malware_training_score"):
            config[field] = incumbent[field]
        config["provenance"]["continuation_run"] = f"out/experiments/azoth/runs/{key}.json"
        directory = root / route
        filenames = ("model.txt", "model.onnx", "feature_spec.json", "training_provenance.json")
        config["production_bundle"] = {"experiment_key": key, "directory": str(directory.relative_to(repo)),
                                       "sha256": {name: sha256(directory / name) for name in filenames}}
    env = config["feature_env"]
    for name in ("COLLIMATOR_ALLOWED_FEATURES_FILE", "COLLIMATOR_FEATURE_SPEC_FILE"):
        if env.get(name):
            path = (repo / env[name]).resolve()
            if path.is_relative_to(repo):
                env[name] = str(path.relative_to(repo))
    if env.get("COLLIMATOR_FEATURE_SPEC_FILE"):
        model_config.feature_spec_digest(env | {"COLLIMATOR_FEATURE_SPEC_FILE": str(repo / env["COLLIMATOR_FEATURE_SPEC_FILE"])})
    model_config.as_run(config)
    return config


def preserve_general_artifact(repo: Path, config: dict) -> None:
    if (pin := config.get("production_bundle")) is None:
        return
    source = repo / pin["directory"]
    parent = repo / "out/autocollie/accepted-artifacts/general"
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / config["provenance"]["model_revision"]
    # Nightly cleans the current trained bundle before building a new one.
    if not target.is_dir():
        with tempfile.TemporaryDirectory(prefix="copy-", dir=parent) as temporary:
            pending = Path(temporary)
            for name, expected in pin["sha256"].items():
                shutil.copy2(source / name, pending / name)
                if sha256(pending / name) != expected:
                    raise ValueError(f"General artifact changed while preserving {name}")
            pending.rename(target)
    if any(sha256(target / name) != expected for name, expected in pin["sha256"].items()):
        raise ValueError("preserved General artifact does not match the validated weights")
    pin["directory"] = str(target.relative_to(repo))


def publish_staged(repo: Path, root: Path, link: Path, trained: Path, config: dict, scopes: dict,
                   ledger: dict, receipt: dict, input_hashes: dict[Path, str | None]) -> None:
    route, key = config["route"], config["experiment_key"]
    configs = repo / "model-configs"
    config_path = model_config.config_path(configs, route)
    scope_path = configs / "scoped-filegroups.json"
    with (repo / "out/autocollie/baseline-promotion.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if link.resolve() != trained or any(file_hash(path) != expected for path, expected in input_hashes.items()):
            raise ValueError("trained baseline or nightly configuration changed during validation")
        preserve_general_artifact(repo, config)
        current_scopes = json_document(scope_path)
        for filetype, routes in scopes.items():
            if route in routes and route not in current_scopes.get(filetype, ()):
                current_scopes.setdefault(filetype, []).append(route)
        for name in json_document(ledger_path(trained)).get("routes", {}):
            snapshot = trained / name / "accepted_config.json"
            if snapshot.is_file() and (root / name).is_dir():
                shutil.copy2(snapshot, root / name / snapshot.name)
        bundle.atomic_write_json(root / route / "accepted_config.json", config)
        ledger.setdefault("schema", "autocollie.promoted_baselines.v1")
        ledger.setdefault("routes", {})[route] = {
            "route": route, "promote_key": key, "full_train_key": key, "updated_at": config["updated_at"],
            "candidate_root": str(root), "configuration_only": True, "source": "autocollie_staged_validation",
            "model_revision": receipt["model_revision"], "feature_spec_sha256": sha256(root / route / "feature_spec.json"),
        }
        bundle.atomic_write_json(ledger_path(root), ledger)
        # Restore config files on a failed publish; the trained pointer changes
        # only after the bundle and the nightly recipes are ready.
        originals = {p: p.read_bytes() if p.is_file() else None for p in (config_path, scope_path)}
        try:
            model_config.save(configs, config)
            if current_scopes != json_document(scope_path):
                bundle.atomic_write_json(scope_path, current_scopes)
            subprocess.run([sys.executable, str(repo / "scripts/azoth_publish_run.py"), str(root),
                            "--link", str(link)], cwd=repo, check=True)
        except Exception:
            for path, original in originals.items():
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    bundle.atomic_write_json(path, json.loads(original))
            raise


def file_hash(path: Path) -> str | None:
    return sha256(path) if path.is_file() else None


def ledger_path(root: Path) -> Path:
    return root / ".autocollie/promoted_baselines.json"


def event(repo: Path, receipt: dict, event_type: str, **payload) -> None:
    record = {"ts": datetime.now(timezone.utc).isoformat(), "cycle_id": receipt["cycle_id"],
              "route": receipt["route"], "type": event_type,
              "payload": {"key": receipt["experiment_key"], **payload}}
    fd = os.open(repo / "out/autocollie/events.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, (json.dumps(record) + "\n").encode())
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", required=True)
    parser.add_argument("--staged-root", required=True, type=Path)
    parser.add_argument("--model-revision", required=True)
    parser.add_argument("--scope-registry", type=Path)
    parser.add_argument("--reuse-scores-from", type=Path,
                        help="Seed the isolated copy with eligible score caches from a previous validation.")
    parser.add_argument("--snapshot-max-id", type=int)
    parser.add_argument("--baseline", type=Path, default=REPO.parent / "azoth")
    parser.add_argument("--db", required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--promote-root", type=Path,
                        help="Publish an improving candidate to this local trained baseline after validation.")
    parser.add_argument("--baseline-config-sha256",
                        help="Require the deployed baseline to match this config digest.")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{16}", args.key) or not re.fullmatch(r"[a-f0-9]{64}", args.model_revision):
        parser.error("a 16-hex experiment key and a SHA-256 model revision are required")
    if args.workers < 1 or (not args.check_only and (args.snapshot_max_id is None or args.snapshot_max_id < 1)):
        parser.error("positive workers and, for full validation, a pinned snapshot max ID are required")

    source = args.staged_root.resolve()
    scope_path = args.scope_registry or source / "scoped-filegroups.json"
    if args.scope_registry is None and not scope_path.is_file():
        scope_path = None
    deployed = args.baseline.resolve()
    trained_link = args.promote_root.absolute() if args.promote_root else None
    baseline = trained_link.resolve() if trained_link else deployed
    model_baseline = baseline
    input_hashes = {}
    ledger, run = {}, {}
    try:
        route, summary, directories, scopes = read_candidate(REPO, args.key, source, args.model_revision, scope_path)
        if trained_link:
            if baseline == deployed or trained_link == deployed:
                raise ValueError("promotion needs a local trained baseline separate from the deployed bundle")
            if args.baseline_config_sha256 and sha256(deployed / "config.json") != args.baseline_config_sha256:
                raise ValueError("deployed config differs from the pinned baseline")
            trained_config = json_document(baseline / "config.json")
            eligible = {row["route"] for row in trained_config["models"] if not row["route"].endswith("_frozen")}
            if eligible != directories.keys():
                raise ValueError("promotion requires all eligible routes in the trained baseline")
            evaluation = json_document(baseline / EVAL_FILE)
            levels = {level for row in evaluation.get("filetypes", {}).values()
                      for level in row.get("deployed_or_by_level", {})}
            if evaluation.get("partition") != "test" or not {"L0_hostile", "L25_hostile"} <= levels:
                raise ValueError("trained baseline has no L0/L25 regression report")
            ledger = json_document(ledger_path(baseline))
            run = read_promotion_run(REPO, args.key, directories[route])
            # A training workspace can hold intermediate model files even when
            # its manifests still describe the published bundle. In that case
            # use the published companion artifacts the reports actually scored.
            if all(file_hash(baseline / name) == file_hash(deployed / name) for name in ("config.json", EVAL_FILE)):
                model_baseline = deployed
            rebase_companions(directories, route, deployed, model_baseline, ledger)
            config_root = REPO / "model-configs"
            input_hashes = {path: file_hash(path) for path in (
                deployed / "config.json", deployed / "route_policies.json", baseline / "config.json",
                baseline / EVAL_FILE, ledger_path(baseline),
                model_config.config_path(config_root, route), config_root / "scoped-filegroups.json",
            )}
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"staged candidate {args.key}: {exc}\n")

    subprocess.run([sys.executable, str(REPO / "scripts/azoth_calibrate_ensemble.py"), "--db", args.db,
                    "--azoth-root", str(source), "--summary", str(source / "specialists.json"),
                    "--general-scores", str(source / "general/threshold_scores.npz"), "--check-inputs-only"],
                   cwd=REPO, check=True)
    print(f"Staged input check passed for {route} ({args.key}) across {len(directories)} models.", flush=True)
    if trained_link:
        print(f"Promotion enabled for {route} through the standard Azoth gates.", flush=True)
    if args.check_only:
        return 0

    baseline_hash = sha256(baseline / "config.json")
    parent = REPO / "out/autocollie/staged-validation"
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=f"{args.key}-", dir=parent))
    reuse = args.reuse_scores_from.resolve() if args.reuse_scores_from else (baseline if trained_link else None)
    copy_inputs(root, summary, directories, scopes, reuse_scores_from=reuse)
    read_candidate(REPO, args.key, root, args.model_revision, root / "scoped-filegroups.json" if scopes else None)
    input_revision = revision(root / route)
    args_for_make = ["make", "azoth-validate", f"AZOTH_ROOT={root}", f"AZOTH_DEPLOY_DIR={model_baseline}",
                     f"DB={args.db}", f"THRESHOLD_MAX_ID={args.snapshot_max_id}", "AZOTH_SCORE_PARTITIONS=dev test",
                     f"WORKERS={args.workers}", f"AZOTH_CALIBRATE_WORKERS={args.workers}",
                     "AZOTH_CALIBRATE_PARALLELISM=1", "AZOTH_SKIP_LITMUS_VALIDATE=0"]
    if trained_link:
        args_for_make.extend([f"AZOTH_PREVIOUS_BUNDLE={model_baseline}", "AZOTH_ALLOW_REGRESSION=0"])
    args_for_make.append(f"AZOTH_SCOPED_FILEGROUP_ROUTES={root / 'scoped-filegroups.json' if scopes else ''}")
    receipt = {"experiment_key": args.key, "route": route, "model_revision": args.model_revision,
               "source": str(source), "baseline": str(baseline), "baseline_config_sha256": baseline_hash,
               "reuse_scores_from": str(reuse) if reuse else None, "snapshot_max_id": args.snapshot_max_id,
               "status": "validating", "cycle_id": root.name}
    if trained_link:
        config = accepted_config(REPO, root, run, receipt)
        event(REPO, receipt, "cycle-start", mode="promote", candidate_root=str(root))
    bundle.atomic_write_json(root / "autocollie-staged-validation.json", receipt)
    log_path = root / "validate.log"
    print(f"Running Azoth validation in {root}. Log: {log_path}", flush=True)
    with log_path.open("x") as log:
        result = subprocess.run(args_for_make, cwd=REPO, stdout=log, stderr=subprocess.STDOUT, check=False)
    status = "failed" if result.returncode else "passed"
    if result.returncode == 0 and (file_hash(baseline / "config.json") != baseline_hash
                                   or revision(root / route) != input_revision):
        status = "inputs-changed"
    if status == "passed" and trained_link:
        try:
            publish_staged(REPO, root, trained_link, baseline, config, scopes, ledger, receipt, input_hashes)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"Promotion failed for {route}: {exc}", file=sys.stderr)
            status = "promotion-failed"
        else:
            status = "promoted"
            event(REPO, receipt, "promote-baseline-published", baseline_azoth_root=str(trained_link),
                  candidate_root=str(root), baseline_metrics=str(ledger_path(trained_link)))
    bundle.atomic_write_json(root / "autocollie-staged-validation.json",
                             receipt | {"status": status, "validation_exit_status": result.returncode})
    print(f"Staged validation {status} for {route} ({args.key}).", flush=True)
    if trained_link:
        event(REPO, receipt, "cycle-complete", mode="promote",
              verdict="pass" if status == "promoted" else "rejected", candidate_root=str(root), status=status)
    return result.returncode or int(status not in {"passed", "promoted"})


if __name__ == "__main__":
    raise SystemExit(main())
