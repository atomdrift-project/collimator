#!/usr/bin/env python3
"""Resume completed stages when the pin, configuration and artifacts match.

A receipt records completed work, not a cache of today's live database. Rows
below the pin may subsequently change without discarding a finished model.
Partial-work caches validate their own inputs; publication gates always rerun.

Editing Python, shell or the Makefile never invalidates a receipt: a nightly runs
for a day, and a finished model is not discarded because someone fixed a bug
elsewhere. When a change really alters what a finished stage would learn, bump
the number in PIPELINE_VERSION (repo root) and every receipt reruns. Receipts
written before versions existed count as version 1.
"""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess


def retired_routes():
    """Auxiliary routes named in retired-auxiliaries.json (repo root), e.g. 'filegroups/general_oct26'."""
    try:
        document = json.loads((Path(__file__).resolve().parents[1] / "retired-auxiliaries.json").read_text())
    except OSError:
        return frozenset()
    return frozenset(document["routes"])


def by_product(path):
    """Files later stages write into a finished stage's directory.

    Calibration adds calibration_scores.npz to every route, a threshold_scores.npz
    beside the general model, and rows for retained auxiliaries to specialists.json.
    None of that changes the trained models, so it must not make a receipt look
    stale: a rerun stage wipes its output directory. OOF score files are the real
    output of the merge stages and stay hashed. Retired auxiliaries are ignored too,
    so retiring one never invalidates the stages that finished with it present.
    """
    path = Path(path)
    # A retired auxiliary was carried into the bundle, not trained by the stage.
    retired = any("/".join(path.parts[i:i + 2]) in retired_routes() for i in range(len(path.parts) - 1))
    return (retired or path.name in ("calibration_scores.npz", "specialists.json")
            or (path.suffix == ".npz" and "oof_route_scores" not in path.parts))


def relevant(recorded):
    """A receipt's recorded manifest without by-products (older receipts hashed them)."""
    return {key: value for key, value in recorded.items() if not by_product(key)}


def manifest(paths):
    result = {}
    for value in paths:
        root = Path(value)
        if not root.exists():
            raise FileNotFoundError(root)
        files = [root] if root.is_file() else sorted(
            path for path in root.rglob("*") if path.is_file()
            and "oof_route_scores" not in path.relative_to(root).parts[:-1]
            and not by_product(path) and (
                path.suffix in (".onnx", ".txt") or path.name in (
                    "feature_spec.json", "training_provenance.json",
                    "threshold_scores.npz", "threshold_scores.meta.json",
                ) or path.suffix == ".npz"
            )
        )
        if not files:
            raise ValueError(f"no completed artifacts in {root}")
        for path in files:
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
            result[str(path)] = digest.hexdigest()
    return result


def pipeline_version(root):
    """The operator-controlled number that stands in for 'the code changed'."""
    try:
        return (root / "PIPELINE_VERSION").read_text().split()[0]
    except (OSError, IndexError):
        return "unversioned"


def fingerprint(command, inputs):
    root = Path(__file__).resolve().parents[1]
    # Per-model defaults are read inside the trainer, not passed on its command
    # line. Include their file pins too: a resumed nightly must not skip a stage
    # after an operator/autocollie changes the accepted settings or allowlist.
    config_paths = set((root / "model-configs").rglob("*.json"))
    for path in list(config_paths):
        document = json.loads(path.read_text())
        if document.get("retired_at"):
            continue
        for key in ('COLLIMATOR_ALLOWED_FEATURES_FILE', 'COLLIMATOR_FEATURE_SPEC_FILE'):
            pin = document.get('feature_env', {}).get(key)
            if pin:
                pinned_file = Path(pin)
                config_paths.add(pinned_file if pinned_file.is_absolute() else root / pinned_file)
    configuration = {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        for path in sorted(config_paths)
    }
    # Resource reductions must allow recovery. Training/feature settings must
    # invalidate earlier stages rather than silently reuse different models.
    environment = {
        key: value for key, value in os.environ.items()
        if (key == "DB" or key == "THRESHOLD_MAX_ID"
            or key.startswith(("EXP_", "AZOTH_", "COLLIMATOR_")))
        # Ignore obsolete corpus-checksum settings inherited from older runs.
        and key not in ("COLLIMATOR_SNAPSHOT_TIMEOUT_SECONDS", "AZOTH_DATA_REVISION",
                        "COLLIMATOR_FIT_RESOURCE_DIR", "COLLIMATOR_MATRIX_DISK_DIR",
                        "COLLIMATOR_FIT_WAIT_SECONDS", "COLLIMATOR_FIT_POLL_SECONDS",
                        "COLLIMATOR_FIT_HISTORY_FILE",
                        # Diagnostics: they change what is logged, not what is learned.
                        "COLLIMATOR_EXTRACTION_STALL_SECONDS", "COLLIMATOR_FIT_STALL_SECONDS",
                        "COLLIMATOR_FIT_BOUNDED_CGROUPS",
                        # Where a shared cache of corpus passes lives, not what is learned from it.
                        "COLLIMATOR_CORPUS_PASS_CACHE_DIR")
        and not any(part in key for part in (
            "MEM", "WORKER", "THREAD", "PARALLEL", "CONCURRENT", "CHECKPOINT", "RESUME",
        ))
    }
    # WORKERS/threads vary with sequential fallback; these do not change the
    # learned configuration or row selections.
    semantic_command = [arg for arg in command
                        if not arg.startswith(("WORKERS=", "EXP_LGBM_THREADS="))]
    return {"version": pipeline_version(root), "configuration": configuration,
            "environment": environment, "command": semantic_command, "inputs": manifest(inputs)}


def comparable(identity):
    """Receipts from before versions existed hashed the code; they count as version 1."""
    identity = {key: value for key, value in identity.items() if key != "code"}
    identity.setdefault("version", "1")
    if "inputs" in identity:
        identity["inputs"] = relevant(identity["inputs"])
    return identity


def reasons(previous, identity, outputs, previous_outputs):
    previous = comparable(previous)
    differing = sorted(key for key in identity if previous.get(key) != identity[key])
    if relevant(previous_outputs) != outputs:
        differing.append("outputs")
    return ", ".join(differing) or "unknown"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--stage", required=True)
    parser.add_argument("--output", action="append", default=[])
    parser.add_argument("--input", action="append", default=[])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not args.output:
        parser.error("a command and at least one output are required")
    args.state_dir.mkdir(parents=True, exist_ok=True)
    receipt = args.state_dir / f"{args.stage}.json"
    with receipt.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        identity = fingerprint(command, args.input)
        try:
            previous = json.loads(receipt.read_text())
            current = manifest(args.output)
            if comparable(previous["identity"]) == identity and relevant(previous["outputs"]) == current:
                print(f"[resume] {args.stage}: completed inputs and artifacts match; skipping", flush=True)
                return 0
            print(f"[resume] {args.stage}: rerunning; changed: "
                  f"{reasons(previous['identity'], identity, current, previous['outputs'])}", flush=True)
        except (OSError, ValueError, KeyError):
            pass
        # A failed rerun must not leave an older success receipt usable.
        receipt.unlink(missing_ok=True)
        result = subprocess.run(command)
        if result.returncode:
            return result.returncode if result.returncode > 0 else 128 - result.returncode
        outputs = manifest(args.output)
        temporary = receipt.with_suffix(".tmp")
        with temporary.open("w") as destination:
            json.dump({"identity": identity, "outputs": outputs}, destination, sort_keys=True)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, receipt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
