"""Fit one OR policy against multiple aligned development score tables."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import numpy as np

from azoth_route_policy_search import _joint_or_small_budget
from collimator.bundle import atomic_write_json
from collimator.policy import margin, partition_table


def calibrate(snapshots, labels, fit, fp_budget):
    """Fit thresholds that share one benign-package allowance across snapshots."""
    labels = np.asarray(labels)
    fit = np.asarray(fit, dtype=bool)
    if len(snapshots) < 2 or fp_budget not in (0, 1):
        raise ValueError("Provide at least two snapshots and a budget of zero or one FP")
    if labels.ndim != 1 or fit.shape != labels.shape or not np.isin(labels, (0, 1)).all():
        raise ValueError("Expected aligned binary labels and a calibration mask")
    benign, malicious = labels == 0, labels == 1
    if not (fit & benign).any() or not (fit & malicious).any():
        raise ValueError("Calibration requires both benign and malicious packages")
    routes = tuple(sorted(snapshots[0]))
    if not routes or any(set(s) != set(routes) for s in snapshots):
        raise ValueError("All snapshots must contain the same model routes")

    conservative = {}
    for route in routes:
        scores = np.stack([np.asarray(s[route], dtype=np.float32) for s in snapshots])
        if scores.shape != (len(snapshots), len(labels)) or np.isinf(scores).any():
            raise ValueError(f"Invalid score array for {route}")
        finite = scores[np.isfinite(scores)]
        if np.any((finite < 0) | (finite > 1)):
            raise ValueError(f"Probabilities for {route} must lie between zero and one")
        # OR decisions admit a benign row if any snapshot crosses any cut. A
        # malicious score below the cut or missing in any snapshot supplies no
        # guarantee for that model route.
        conservative[route] = np.where(benign, np.fmax.reduce(scores), np.minimum.reduce(scores))[fit]

    _, admitted = _joint_or_small_budget(conservative, labels[fit], routes, fp_budget)
    excluded_benign = benign[fit] & ~admitted
    thresholds = {}
    for route, p in conservative.items():
        blocked = p[excluded_benign & np.isfinite(p)]
        # Use the edge of the excluded benign distribution. Moving the
        # threshold up to the next fitting positive would needlessly reject
        # future scores that fall between the two.
        thresholds[route] = float(np.nextafter(blocked.max(), np.float32(np.inf))) if blocked.size else 0.0
    decision = {"policy": "max_rule", "thresholds": thresholds}
    flags = [margin(scores, decision, len(labels)) >= 0 for scores in snapshots]
    any_flag, all_flag = np.logical_or.reduce(flags), np.logical_and.reduce(flags)

    def counts(flagged, mask):
        return {"tp": int(np.sum(flagged & malicious & mask)), "fp": int(np.sum(flagged & benign & mask)),
                "malware": int(np.sum(malicious & mask)), "benign": int(np.sum(benign & mask))}

    def summarize(flagged):
        return {"calibration": counts(flagged, fit), "other_dev": counts(flagged, ~fit),
                "full_dev": counts(flagged, np.ones_like(fit))}

    shared = summarize(np.where(benign, any_flag, all_flag))
    if shared["calibration"]["fp"] > fp_budget:
        raise RuntimeError("Replayed OR decisions exceed the shared calibration allowance")
    return {"decision": decision, "fp_budget": fp_budget, "shared": shared,
            "snapshots": [summarize(flag) for flag in flags]}


def load_scores(path, filetype, routes):
    with np.load(path, allow_pickle=False) as table:
        dev = partition_table(table, "dev")
    selected = np.flatnonzero(dev["file_types"].astype(str) == filetype)
    rows = dev["row_ids"][selected]
    order = np.argsort(rows)
    if not len(rows) or len(np.unique(rows)) != len(rows):
        raise ValueError(f"{path} has no unique development cohort for {filetype}")
    all_routes = dev["route_names"].astype(str).tolist()
    if not set(routes).issubset(all_routes):
        raise ValueError(f"{path} is missing a requested model route")
    scores = {name: dev["scores"][all_routes.index(name), selected[order]] for name in routes}
    return rows[order], dev["labels"][selected[order]], scores


def file_digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--score-table", action="append", type=Path, required=True)
    parser.add_argument("--filetype", required=True)
    parser.add_argument("--route", action="append", required=True)
    parser.add_argument("--fit-row-ids", type=Path, required=True, help="Whitespace-separated development IDs")
    parser.add_argument("--fp-budget", type=int, choices=(0, 1), default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    if len(args.score_table) < 2 or len(set(args.route)) != len(args.route):
        parser.error("Provide at least two score tables and unique route names")
    loaded = [load_scores(path, args.filetype, args.route) for path in args.score_table]
    ids, y, _ = loaded[0]
    if not all(np.array_equal(ids, row_ids) and np.array_equal(y, labels) for row_ids, labels, _ in loaded[1:]):
        parser.error("Score tables must share exact development IDs and labels")
    fit_ids = np.array(sorted(set(map(int, args.fit_row_ids.read_text().split()))), dtype=np.int64)
    fit = np.isin(ids, fit_ids)
    if not fit_ids.size or fit.sum() != fit_ids.size:
        parser.error("The fit list must contain only IDs from the chosen development cohort")
    result = calibrate([scores for _, _, scores in loaded], y, fit, args.fp_budget)
    result.update(filetype=args.filetype, partition="dev", fit_row_ids_sha256=file_digest(args.fit_row_ids),
                  score_tables=[{"path": str(path), "sha256": file_digest(path)} for path in args.score_table])
    atomic_write_json(args.output, result)


if __name__ == "__main__":
    main()
