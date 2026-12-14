"""Fit convex route blends at a recall target using dev scores only.

The usual zero-FP search is sensitive to a single extreme benign score.
Here we invert the search: minimize benign hits across nearby positive
quantiles. These are base decisions, still subject to the shared ladder.
"""

from __future__ import annotations

import math
from collections.abc import Iterator

import numpy as np

from . import ladder, policy


# Dev-selected ladder geometry. A unit of change in the shared shift
# moves a convex blend by half a logit. Switch to the sweep before the
# entry decisions alone exhaust the default population budget.
MARGIN_SCALE = 2.0
SWEEP_SHIFT = 1.75
ENTRY_FLOOR = 0.5


def _candidates(scores: dict[str, np.ndarray], labels: np.ndarray,
                recalls: np.ndarray) -> Iterator[tuple[list[str], list[float], np.ndarray, np.ndarray]]:
    """Yield routes, weights, cuts and benign counts for increasing recall targets."""
    positive = labels == 1
    count = int(positive.sum())
    if len(scores) != 3 or count < 50 or len(labels) - count < ladder.MIN_BENIGN:
        return
    ranks = np.ceil(count * recalls).astype(int) - 1
    # A convex combination never exceeds its largest input. Only positives
    # and benign rows that could reach the loosest cut need full scoring.
    names = list(scores)
    clipped = np.clip(np.stack(list(scores.values())).astype(np.float64), -policy.BLEND_LOGIT_CLIP, policy.BLEND_LOGIT_CLIP)
    positive_scores = clipped[:, positive]
    negative_scores = clipped[:, ~positive]
    upper = np.nan_to_num(np.fmax.reduce(negative_scores), nan=-np.inf)
    order = np.argsort(-upper)
    bounds = -upper[order]
    for general in range(11):
        for group in range(11 - general):
            parts = (general, group, 10 - general - group)
            active = [i for i, part in enumerate(parts) if part]
            weights = [parts[i] / 10 for i in active]
            pos = sum(w * positive_scores[i] for i, w in zip(active, weights, strict=True))
            pos[np.isnan(pos)] = -np.inf
            cuts = -np.partition(-pos, ranks)[ranks]
            if not np.isfinite(cuts).all():
                continue
            idx = order[:np.searchsorted(bounds, -cuts[-1] + 1e-12, side="right")]
            neg = sum(w * negative_scores[i, idx] for i, w in zip(active, weights, strict=True))
            fp = np.array([np.count_nonzero(neg >= cut) for cut in cuts])
            yield [names[i] for i in active], weights, cuts, fp


def minimum_fp(scores: dict[str, np.ndarray], labels: np.ndarray, target: float) -> int | None:
    """Optimistic dev cost on this grid. Fit and count on the same rows for diagnosis only."""
    if not 0 < target <= 1:
        raise ValueError("recall target must be in (0, 1]")
    candidates = _candidates(scores, labels, np.array([target]))
    return min((int(fp[0]) for _, _, _, fp in candidates), default=None)


def fit(scores: dict[str, np.ndarray], labels: np.ndarray, *, target: float, max_fp: int) -> dict | None:
    """Search the three-route simplex. Return no candidate for an unsupported or expensive slice."""
    if not 0.1 < target < 0.95:
        raise ValueError("recall target must be between 0.1 and 0.95")
    if max_fp < 0:
        return None
    best, decision = None, None
    recalls = target + np.array([-.10, -.04, 0., .02, .05])
    for routes, weights, cuts, fp in _candidates(scores, labels, recalls):
        if fp[2] > max_fp:
            continue
        loss = float(np.dot(np.log1p(fp), [.25, 1., 1., 1., .4]))
        key = (loss, fp[2], len(routes))
        if best is None or key < best:
            best = key
            decision = {"blend": {"routes": routes, "weights": weights,
                                  "intercept": 0., "threshold": float(cuts[2])}}
    return decision


def cross_fit(scores: dict[str, np.ndarray], held: ladder.HeldOut, folds: np.ndarray, k: int,
              weight: float, *, target: float, max_rate: float) -> tuple[ladder.HeldOut, dict | None] | None:
    """Each row gets a score from a policy fitted without its entire SHA bucket fold.

    max_rate limits one filetype's contribution per 100M on the fit rows.
    The held-out events still count in full in the population curve.
    """
    if weight <= 0 or k < 2 or np.any((folds < 0) | (folds >= k)):
        return None
    m0, sweep = held.m0.copy(), held.m25.copy()
    for fold in [*range(k), -1]:
        train = folds != fold
        labels = held.labels[train]
        allowance = math.floor(max_rate * np.count_nonzero(labels == 0) / (weight * ladder.PER))
        decision = fit({r: s[train] for r, s in scores.items()}, labels, target=target, max_fp=allowance)
        if decision:
            blend = decision["blend"]
            blend["weights"] = [w * MARGIN_SCALE for w in blend["weights"]]
            blend["threshold"] *= MARGIN_SCALE
        if fold == -1:
            break
        if decision is None:
            continue
        m0[~train] = policy.margin({r: s[~train] for r, s in scores.items()}, decision, int((~train).sum()))
        sweep[~train] = m0[~train] + SWEEP_SHIFT
    bases = {"l0": decision, "sweep": ladder.shift_decision(decision, -SWEEP_SHIFT)} if decision else None
    return ladder.HeldOut(held.labels, m0, sweep, held.row_ids), bases
