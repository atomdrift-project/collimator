"""Route evaluation cohorts written by scripts/autocollie_cohorts.py and read by `make experiment`.

A cohort is one route's dev rows as the built bundle's shipped decision sees them, with the build's score
on each row and the share of the route's benign files the decision flags at the incumbent default and at
the next stricter rung. An experiment for the route evaluates on exactly these rows, so its screen is
compared with the build at the operating points that decide the default (collimator.tail.paired_cohort).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np

SCHEMA = "autocollie.cohort.v1"
ENV = "COLLIMATOR_EVAL_COHORT_DIR"
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "out" / "autocollie" / "cohorts"


def directory() -> Path | None:
    """The cohort directory, or None when evaluation cohorts are switched off (``ENV`` set to "" or none)."""
    raw = os.environ.get(ENV)
    if raw is None:
        return DEFAULT_DIR
    raw = raw.strip()
    return None if raw.lower() in {"", "0", "none", "off"} else Path(raw)


def load(cohort_dir: Path, route: str) -> dict[str, Any] | None:
    """A route's cohort (``row_ids``, ``labels``, ``weights``, ``baseline`` and ``meta``), or None."""
    path = cohort_dir / f"{route}.npz"
    if not path.is_file():
        return None
    with np.load(path) as z:
        out: dict[str, Any] = {k: z[k] for k in ("row_ids", "labels", "weights", "baseline")}
        out["meta"] = json.loads(str(z["meta"]))
    if out["meta"].get("schema") != SCHEMA or out["meta"].get("route") != route:
        raise ValueError(f"{path}: not a {SCHEMA} cohort for {route}")
    return out


def for_route(route: str) -> dict[str, Any] | None:
    root = directory()
    return load(root, route) if root is not None else None


def identity(cohort: dict[str, Any]) -> str:
    """What the cohort's verdicts depend on: its rows, weights, baseline scores and allowances."""
    digest = hashlib.sha256()
    meta = cohort["meta"]
    digest.update(json.dumps({k: meta.get(k) for k in ("schema", "route", "config_sha256", "levels", "rates")},
                             sort_keys=True).encode())
    for key in ("row_ids", "weights", "baseline"):
        digest.update(np.ascontiguousarray(cohort[key]).tobytes())
    return digest.hexdigest()
