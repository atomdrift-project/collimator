#!/usr/bin/env python3
"""Fit an additive two-route conjunction across aligned development scores."""

import argparse
import json
from itertools import combinations
from pathlib import Path

import numpy as np

from azoth_calibrate_stable_or import file_digest, load_scores
from collimator import bundle
from collimator.policy import margin


def _best_cut(good_x, good_y, bad_x, bad_y):
    order = np.argsort(good_x)
    x = good_x[order]
    envelope = np.r_[np.maximum.accumulate(good_y[order][::-1])[::-1], np.float32(-1)]
    best = (0, None)
    for a in np.unique(bad_x):
        index = np.searchsorted(x, a, side="left")
        b = max(0, np.nextafter(envelope[index], np.float32(np.inf)))
        count = int(((bad_x >= a) & (bad_y >= b)).sum())
        if count > best[0]:
            best = count, (float(a), float(b))
    return best


def calibrate(snapshots, labels, fit, baseline, pairs):
    """Add one pair with zero incremental calibration FPs in every snapshot."""
    pairs = tuple(pairs)
    if len(snapshots) < 2:
        raise ValueError("provide at least two development score snapshots")
    if baseline.get("blend"):
        raise ValueError("a score conjunction requires a threshold-based baseline")
    labels = np.asarray(labels)
    fit = np.asarray(fit, dtype=bool)
    if labels.ndim != 1 or fit.shape != labels.shape or not np.isin(labels, (0, 1)).all():
        raise ValueError("expected aligned binary labels and a calibration mask")
    if not ((labels == 0) & fit).any() or not ((labels == 1) & fit).any():
        raise ValueError("calibration requires both benign and malicious packages")
    original = [margin(scores, baseline, len(labels)) >= 0 for scores in snapshots]
    not_detected = ~np.logical_and.reduce(original)
    good = fit & (labels == 0) & not_detected
    bad = fit & (labels == 1) & not_detected
    conservative = {}
    for route in sorted({name for pair in pairs for name in pair}):
        raw = np.stack([np.asarray(s[route], dtype=np.float32) for s in snapshots])
        finite = raw[np.isfinite(raw)]
        if raw.shape != (len(snapshots), len(labels)) or np.isinf(raw).any() or np.any((finite < 0) | (finite > 1)):
            raise ValueError(f"invalid score vector for {route}")
        conservative[route] = np.fmax.reduce(raw)[good], np.minimum.reduce(raw)[bad]
    added = None
    recovered = 0
    for a, b in pairs:
        left, pos_left = conservative[a]
        right, pos_right = conservative[b]
        negative = np.isfinite(left) & np.isfinite(right)
        positive = np.isfinite(pos_left) & np.isfinite(pos_right)
        n, cuts = _best_cut(left[negative], right[negative], pos_left[positive], pos_right[positive])
        if n > recovered:
            recovered = n
            added = dict(zip((a, b), cuts, strict=True))
    decision = dict(baseline)
    if added is not None:
        decision["conjunctions"] = [*(baseline.get("conjunctions") or []), added]
    summary = []
    for scores, before in zip(snapshots, original, strict=True):
        flags = margin(scores, decision, len(labels)) >= 0
        if ((labels == 0) & fit & flags & ~before).any():
            raise RuntimeError("the calibrated conjunction added a benign calibration flag")
        views = {}
        for name, mask in (("all", np.ones(len(labels), dtype=bool)), ("calibration", fit), ("outside_calibration", ~fit)):
            views[name] = {"tp": int(((labels == 1) & flags & mask).sum()),
                           "fp": int(((labels == 0) & flags & mask).sum())}
        summary.append(views)
    return {"decision": decision, "conjunction": added, "stable_calibration_recovered": recovered, "snapshots": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--score-table", action="append", type=Path, required=True)
    parser.add_argument("--filetype", required=True)
    parser.add_argument("--route", action="append", required=True, help="Repeat to name eligible agreement scores")
    parser.add_argument("--baseline-decision", type=Path, required=True)
    parser.add_argument("--fit-row-ids", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    pairs = list(combinations(dict.fromkeys(args.route), 2))
    if not pairs:
        parser.error("at least two eligible routes are required")
    baseline = json.loads(args.baseline_decision.read_text())
    required = set(args.route) | set(baseline.get("thresholds") or {})
    for group in baseline.get("conjunctions") or []:
        required.update(group)
    tables = [load_scores(path, args.filetype, sorted(required)) for path in args.score_table]
    rows, labels, _ = tables[0]
    if any(not np.array_equal(r, rows) or not np.array_equal(y, labels) for r, y, _ in tables[1:]):
        raise ValueError("the score snapshots must have identical development IDs and labels")
    selected = np.asarray([int(row) for row in args.fit_row_ids.read_text().split()], dtype=np.int64)
    if not np.isin(selected, rows).all():
        raise ValueError("calibration IDs must belong to the aligned development cohort")
    result = calibrate([scores for _, _, scores in tables], labels, np.isin(rows, selected), baseline, pairs)
    result["scores_sha256"] = [file_digest(path) for path in args.score_table]
    result["baseline_sha256"] = file_digest(args.baseline_decision)
    result["fit_ids_sha256"] = file_digest(args.fit_row_ids)
    bundle.atomic_write_json(args.output, result)


if __name__ == "__main__":
    main()
