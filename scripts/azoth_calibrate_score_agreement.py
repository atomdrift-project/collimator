#!/usr/bin/env python3
"""Fit additive score rules on stored development scores and fresh scans."""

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


def calibrate_fresh_candidate(stored_scores, fresh_scores, stored_negatives, fresh_negatives,
                              fresh_positives, candidate, partners):
    """Fit a standalone cut and one agreement rule at zero incremental FPs.

    Stored scores use the highest observed benign score per route across
    report snapshots. Masks select calibration rows missed by the baseline.
    Choose the agreement rule by recovery on the fresh calibration scans.
    """
    archived = np.asarray(stored_scores[candidate], dtype=np.float32)
    fresh = np.asarray(fresh_scores[candidate], dtype=np.float32)
    stored_negatives = np.asarray(stored_negatives, dtype=bool) & np.isfinite(archived)
    fresh_negatives = np.asarray(fresh_negatives, dtype=bool) & np.isfinite(fresh)
    if not stored_negatives.any() or not fresh_negatives.any():
        raise ValueError("need scored benign calibration misses in stored and fresh reports")
    blocked = max(archived[stored_negatives].max(), fresh[fresh_negatives].max())
    cutoff = float(np.nextafter(blocked, np.float32(np.inf)))
    fresh_positives = np.asarray(fresh_positives, dtype=bool) & np.isfinite(fresh)
    remaining = fresh_positives & (fresh < cutoff)
    best, agreement = 0, None
    for partner in partners:
        old_anchor = np.asarray(stored_scores[partner], dtype=np.float32)
        new_anchor = np.asarray(fresh_scores[partner], dtype=np.float32)
        old_good = stored_negatives & np.isfinite(old_anchor)
        new_good = fresh_negatives & np.isfinite(new_anchor)
        new_bad = remaining & np.isfinite(new_anchor)
        count, thresholds = _best_cut(np.r_[archived[old_good], fresh[new_good]],
                                      np.r_[old_anchor[old_good], new_anchor[new_good]],
                                      fresh[new_bad], new_anchor[new_bad])
        if count > best:
            best, agreement = count, dict(zip((candidate, partner), thresholds, strict=True))
    return cutoff, agreement


def _table(scores: dict) -> dict:
    """Scores as the float32 score table stores them: cuts here are placed on float32 neighbours
    (``np.nextafter``), so they must be judged on the same values (``policy.margin`` compares in f64)."""
    return {route: np.asarray(values, dtype=np.float32) for route, values in scores.items()}


def calibrate(snapshots, labels, fit, baseline, pairs):
    """Add one pair with zero incremental calibration FPs in every snapshot."""
    snapshots = [_table(scores) for scores in snapshots]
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


def calibrate_fresh(tables, fresh, selected, fresh_flagged, baseline, candidate, partners):
    tables = [(r, y, _table(scores)) for r, y, scores in tables]
    rows, labels, _ = tables[0]
    fresh_rows, fresh_labels, fresh_scores = fresh
    fresh_scores = _table(fresh_scores)
    if not np.isin(labels, (0, 1)).all() or not np.isin(fresh_labels, (0, 1)).all():
        raise ValueError("expected binary development labels")
    positions = np.searchsorted(rows, fresh_rows)
    if (not np.isin(fresh_rows, selected).all() or not np.isin(fresh_rows, rows).all()
            or not np.array_equal(labels[positions], fresh_labels)):
        raise ValueError("fresh scores must cover only selected development IDs with matching labels")
    if not np.isin(fresh_flagged, fresh_rows).all():
        raise ValueError("fresh baseline flags must belong to the fresh score table")
    fit = np.isin(rows, selected)
    snapshots = [scores for _, _, scores in tables]
    original = [margin(scores, baseline, len(rows)) >= 0 for scores in snapshots]
    envelope = {route: np.fmax.reduce([scores[route] for scores in snapshots]) for route in (candidate, *partners)}
    stored_negatives = fit & (labels == 0) & ~np.logical_and.reduce(original)
    fresh_before = np.isin(fresh_rows, fresh_flagged)
    cutoff, agreement = calibrate_fresh_candidate(envelope, fresh_scores, stored_negatives,
                                                  (fresh_labels == 0) & ~fresh_before,
                                                  (fresh_labels == 1) & ~fresh_before, candidate, partners)
    addition = {"thresholds": {candidate: cutoff} if cutoff <= 1 else {},
                "conjunctions": [agreement] if agreement else []}

    def measure(scores, truth, before, include):
        after = before | (margin(scores, addition, len(truth)) >= 0)
        new = after & ~before & include
        return {"tp": int((after & (truth == 1) & include).sum()),
                "fp": int((after & (truth == 0) & include).sum()),
                "added_tp": int((new & (truth == 1)).sum()), "added_fp": int((new & (truth == 0)).sum())}

    stored = [{"calibration": measure(scores, labels, before, fit),
               "full_dev": measure(scores, labels, before, np.ones_like(fit))}
              for scores, before in zip(snapshots, original, strict=True)]
    fresh_check = measure(fresh_scores, fresh_labels, fresh_before, np.ones(len(fresh_rows), dtype=bool))
    if fresh_check["added_fp"] or any(view["calibration"]["added_fp"] for view in stored):
        raise RuntimeError("calibrated rule added a benign calibration flag")
    decision = dict(baseline)
    decision["thresholds"] = {**(baseline.get("thresholds") or {}), **addition["thresholds"]}
    decision["conjunctions"] = [*(baseline.get("conjunctions") or []), *addition["conjunctions"]]
    return {"decision": decision, "addition": addition, "snapshots": stored, "fresh_calibration": fresh_check,
            "fresh_calibration_rows": len(fresh_rows), "incremental_calibration_fp_budget": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--score-table", action="append", type=Path, required=True)
    parser.add_argument("--filetype", required=True)
    parser.add_argument("--route", action="append", required=True, help="Repeat to name eligible agreement scores")
    parser.add_argument("--baseline-decision", type=Path, required=True,
                        help="Cumulative incumbent decision for the calibrated level")
    parser.add_argument("--fit-row-ids", type=Path, required=True)
    parser.add_argument("--fresh-score-table", type=Path,
                        help="Fresh scanner scores for a subset of the selected development IDs")
    parser.add_argument("--fresh-baseline-flagged-ids", type=Path,
                        help="IDs the pinned scanner flagged at L25 or below in the fresh score table")
    parser.add_argument("--candidate", help="New model route. Each --route supplies a possible agreement partner")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    baseline = json.loads(args.baseline_decision.read_text())
    fresh_options = (args.fresh_score_table, args.fresh_baseline_flagged_ids, args.candidate)
    if any(fresh_options) and not all(fresh_options):
        parser.error("fresh calibration requires --fresh-score-table, --fresh-baseline-flagged-ids, and --candidate")
    partners = tuple(dict.fromkeys(args.route))
    pairs = list(combinations(partners, 2))
    if args.candidate:
        if baseline.get("blend") or args.candidate in (baseline.get("thresholds") or {}) or args.candidate in partners:
            parser.error("fresh calibration requires a new candidate, distinct partners, and a threshold baseline")
    elif not pairs:
        parser.error("at least two eligible routes are required")
    required = set(partners) | set(baseline.get("thresholds") or {})
    for group in baseline.get("conjunctions") or []:
        required.update(group)
    if args.candidate:
        if args.candidate in required:
            parser.error("fresh calibration candidate already appears in the baseline")
        required.add(args.candidate)
    tables = [load_scores(path, args.filetype, sorted(required)) for path in args.score_table]
    rows, labels, _ = tables[0]
    if any(not np.array_equal(r, rows) or not np.array_equal(y, labels) for r, y, _ in tables[1:]):
        raise ValueError("the score snapshots must have identical development IDs and labels")
    selected = np.asarray([int(row) for row in args.fit_row_ids.read_text().split()], dtype=np.int64)
    if not np.isin(selected, rows).all():
        raise ValueError("calibration IDs must belong to the aligned development cohort")
    if args.candidate:
        fresh = load_scores(args.fresh_score_table, args.filetype, [args.candidate, *partners])
        fresh_flagged = np.asarray([int(row) for row in args.fresh_baseline_flagged_ids.read_text().split()], dtype=np.int64)
        result = calibrate_fresh(tables, fresh, selected, fresh_flagged, baseline, args.candidate, partners)
        result["fresh_score_table_sha256"] = file_digest(args.fresh_score_table)
        result["fresh_baseline_flagged_ids_sha256"] = file_digest(args.fresh_baseline_flagged_ids)
        result["candidate"] = args.candidate
    else:
        result = calibrate([scores for _, _, scores in tables], labels, np.isin(rows, selected), baseline, pairs)
    result["scores_sha256"] = [file_digest(path) for path in args.score_table]
    result["baseline_sha256"] = file_digest(args.baseline_decision)
    result["fit_ids_sha256"] = file_digest(args.fit_row_ids)
    result["partition"] = "dev"
    bundle.atomic_write_json(args.output, result)


if __name__ == "__main__":
    main()
