#!/usr/bin/env python3
"""Clear the regenerable models and score caches of an Azoth bundle."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

_ROUTE_FILES = (
    "model.txt",
    "model.json",
    "model.onnx",
    "feature_spec.json",
    "calibrator.json",
    "benchmark.json",
    "README.md",
    "threshold_scores.npz",
    "calibration_scores.npz",
    "threshold_tuning.json",
    "training_provenance.json",
    "training_config.json",
    "accepted_config.json",
)


def clean(root: Path) -> dict:
    root = root.resolve()
    if not root.is_dir():
        return {"status": "absent"}
    # Older bundles carried frozen auxiliary routes in a nested manifest; nothing reads it now.
    shutil.rmtree(root / ".retained_components", ignore_errors=True)
    for path in root.iterdir():
        if path.is_file() and path.suffix in {".json", ".md", ".csv", ".npz"}:
            path.unlink()
    routes = [root / "general", *(root / "filegroups").glob("*"), *(root / "filetypes").glob("*")]
    for directory in routes:
        if not directory.is_dir():
            continue
        for name in _ROUTE_FILES:
            (directory / name).unlink(missing_ok=True)
        models = directory / "models"
        if models.is_symlink():
            models.unlink()
        elif models.is_dir():
            shutil.rmtree(models)
    return {"status": "cleaned"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--azoth-root", type=Path, required=True)
    args = parser.parse_args()
    result = clean(args.azoth_root)
    print(f"azoth-clean-bundle: {result['status']}")
