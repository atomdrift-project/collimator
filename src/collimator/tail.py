"""Tail-band objective: what training, autocollie and the publish gate optimize (LEVELS.md, LEVEL_PLAN.md).

The objective is recall averaged over the strict deployment band, L100/L250/L500/L1000 false positives per
100 million benign files. One level alone is decided by a handful of files: L0 by the single worst benign
file. The band averages four nested operating points, so one relabelled file moves it a little rather
than all of it. Guards: recall at L2500 and L10000, and PR-AUC, must not drop.

On one filetype's holdout, population weighting is the identity, so a level's allowance is
``floor(L * n_benign / 1e8)`` benign files above the cut. The cut is the benign score ranked just below
the allowance. Malware counts as caught only when it scores strictly above it, so ties (float32 scores
saturate at 1.0) never count as recall.

``paired_bootstrap`` compares two models on the same rows with a Poisson bootstrap: one weight per row,
shared by both models, so file-to-file noise cancels and only the models' difference remains.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np

PER = 100_000_000
BAND = (100, 250, 500, 1000)  # the per-10M band L10..L100, restated per 100M
GUARDS = (2500, 10000)
CONTRACT = 2  # 2: levels per 100M
BOOTSTRAP_DRAWS = 1000


def fp_budget(n_benign: int, level: int) -> int:
    """Benign files a holdout of ``n_benign`` may flag at ``level`` per 100M."""
    return max(0, n_benign) * (2 * level if level else 1) // (2 * PER)


def operating_levels(config_path: Path) -> tuple[int, int] | None:
    """Freeze the incumbent default and the rung the default chooser would try next from its policy.

    The chooser (scripts/azoth_level_ladder.choose_default) walks the published level grid, so the target
    is the next stricter grid level. A policy without a grid falls back to a 10% quieter level.
    """
    try:
        config = json.loads(config_path.read_text())
    except FileNotFoundError:
        return None
    if config.get("level_semantics") != "population_rate_per_100M_v1":
        return None
    incumbent = config.get("default_severity_level")
    if type(incumbent) is not int or not 0 <= incumbent <= 32767:
        raise ValueError(f"{config_path}: invalid default_severity_level")
    if not incumbent:
        return None
    stricter = [lv["level"] for lv in config.get("levels") or ()
                if isinstance(lv, dict) and type(lv.get("level")) is int and 0 < lv["level"] < incumbent]
    return (incumbent, max(stricter)) if stricter else (incumbent, incumbent * 9 // 10)


def operating_metrics(
    y_true: np.ndarray, y_prob: np.ndarray, levels: tuple[int, int]
) -> dict[str, Any]:
    incumbent, target = levels
    benign, malware = y_prob[y_true == 0], y_prob[y_true == 1]
    inc_budget, target_budget = (fp_budget(benign.size, level) for level in levels)
    out = {"incumbent_fpr": incumbent, "target_fpr": target, "resolved": False}
    if not malware.size or not 1 <= target_budget < inc_budget:
        return out
    top = _top(benign, inc_budget + 1)
    return {**out, "resolved": True,
            "incumbent_recall": float(np.mean(malware > _cut(top, None, inc_budget))),
            "target_recall": float(np.mean(malware > _cut(top, None, target_budget)))}


def _cut(top_benign_desc: np.ndarray, weights: np.ndarray | None, budget: float) -> float:
    """The lowest score that keeps the (weighted) benign count above it within ``budget``.

    ``top_benign_desc`` holds the highest benign scores, descending. Returns the score of the first
    benign file that would exceed the allowance: malware must score strictly above it.
    """
    if top_benign_desc.size == 0:
        return -np.inf
    w = np.ones(top_benign_desc.size) if weights is None else weights
    over = np.flatnonzero(np.cumsum(w) > budget)
    return float(top_benign_desc[over[0]]) if over.size else -np.inf


def _top(benign: np.ndarray, count: int) -> np.ndarray:
    count = min(count, benign.size)
    if count <= 0:
        return np.empty(0, dtype=np.float64)
    part = np.partition(benign, benign.size - count)[benign.size - count:]
    return np.sort(part)[::-1]


def band_metrics(y_true: np.ndarray, y_prob: np.ndarray) -> dict[str, Any]:
    """Recall at every band and guard level, the band mean, and the allowances behind them."""
    y = np.asarray(y_true).astype(int)
    p = np.asarray(y_prob, dtype=np.float64)
    benign, malware = p[y == 0], p[y == 1]
    out: dict[str, Any] = {"tail_band_contract": CONTRACT, "tail_band_levels": list(BAND)}
    if benign.size == 0 or malware.size == 0:
        out["tail_band_recall"] = None
        return out
    levels = BAND + GUARDS
    top = _top(benign, fp_budget(benign.size, max(levels)) + 1)
    recalls = []
    for level in levels:
        budget = fp_budget(benign.size, level)
        cut = _cut(top, None, budget)
        recall = float(np.mean(malware > cut))
        out[f"recall_at_{level}_per_100M"] = recall
        out[f"fp_budget_at_{level}_per_100M"] = budget
        if level in BAND:
            recalls.append(recall)
    out["tail_band_recall"] = float(np.mean(recalls))
    # Below one allowed file per level the band collapses toward recall at zero FPs; say so.
    out["tail_band_resolved_levels"] = sum(1 for level in BAND if fp_budget(benign.size, level) >= 1)
    return out


def _weighted_band(top: np.ndarray, top_w: np.ndarray, mal_sorted: np.ndarray, mal_w_cum: np.ndarray,
                   n_benign_w: int, levels: tuple[int, ...]) -> np.ndarray:
    """Recall per level under one bootstrap draw (weights already applied)."""
    total = mal_w_cum[-1] if mal_w_cum.size else 0.0
    out = np.empty(len(levels))
    for i, level in enumerate(levels):
        cut = _cut(top, top_w, fp_budget(n_benign_w, level))
        # Weighted share of malware strictly above the cut; mal_sorted is ascending.
        idx = np.searchsorted(mal_sorted, cut, side="right")
        below = mal_w_cum[idx - 1] if idx > 0 else 0.0
        out[i] = (total - below) / total if total > 0 else math.nan
    return out


def paired_bootstrap(
    y_true: np.ndarray, candidate: np.ndarray, baseline: np.ndarray, *,
    draws: int = BOOTSTRAP_DRAWS, seed: int = 0, operating: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Candidate minus baseline on the same rows: band and guard deltas with 95% intervals.

    A Poisson(1) weight per row, shared by both models, approximates resampling files. Only the top of
    the benign distribution can set a cut, so benign weights are drawn for the highest-scoring benign
    files of either model plus a margin; the remaining benign count is drawn once as a Poisson total.
    """
    y = np.asarray(y_true).astype(int)
    c = np.asarray(candidate, dtype=np.float64)
    b = np.asarray(baseline, dtype=np.float64)
    if not (y.shape == c.shape == b.shape):
        raise ValueError("labels and both score arrays must align row for row")
    ben, mal = np.flatnonzero(y == 0), np.flatnonzero(y == 1)
    out: dict[str, Any] = {"tail_band_contract": CONTRACT, "draws": draws,
                           "n_benign": int(ben.size), "n_malware": int(mal.size)}
    op_c = operating_metrics(y, c, operating) if operating is not None else None
    if op_c is not None:
        out["operating_objective"] = {k: op_c[k] for k in ("incumbent_fpr", "target_fpr", "resolved")}
    if ben.size == 0 or mal.size == 0:
        return out
    resolved = operating is not None and op_c is not None and op_c["resolved"]
    levels = BAND + GUARDS + (operating if resolved and operating is not None else ())
    # Enough of each model's benign tail for any draw: weights rarely exceed the mean by much.
    keep = 3 * (fp_budget(ben.size, max(levels)) + 1) + 50
    order_c = ben[np.argsort(-c[ben], kind="stable")[:keep]]
    order_b = ben[np.argsort(-b[ben], kind="stable")[:keep]]
    tail = np.union1d(order_c, order_b)
    rest = ben.size - tail.size
    rng = np.random.default_rng(seed)
    deltas = np.empty((draws, len(levels)))
    point_c = band_metrics(y, c)
    point_b = band_metrics(y, b)
    mal_c_order, mal_b_order = np.argsort(c[mal]), np.argsort(b[mal])
    mal_c_sorted, mal_b_sorted = c[mal][mal_c_order], b[mal][mal_b_order]
    tc_order, tb_order = np.argsort(-c[tail]), np.argsort(-b[tail])
    for d in range(draws):
        w_tail = rng.poisson(1.0, tail.size).astype(np.float64)
        w_mal = rng.poisson(1.0, mal.size).astype(np.float64)
        n_ben_w = int(w_tail.sum() + (rng.poisson(rest) if rest > 0 else 0))
        rc = _weighted_band(c[tail][tc_order], w_tail[tc_order], mal_c_sorted,
                            np.cumsum(w_mal[mal_c_order]), n_ben_w, levels)
        rb = _weighted_band(b[tail][tb_order], w_tail[tb_order], mal_b_sorted,
                            np.cumsum(w_mal[mal_b_order]), n_ben_w, levels)
        deltas[d] = rc - rb
    band = deltas[:, :len(BAND)].mean(axis=1)

    def summary(values: np.ndarray, point: float) -> dict[str, float]:
        lo, hi = np.nanpercentile(values, [2.5, 97.5])
        return {"delta": point, "lo95": float(lo), "hi95": float(hi),
                "p_gain": float(np.mean(values > 0))}

    out["tail_band"] = summary(band, float(point_c["tail_band_recall"]) - float(point_b["tail_band_recall"]))
    for i, level in enumerate(BAND + GUARDS):
        key = f"recall_at_{level}_per_100M"
        out[key] = summary(deltas[:, i], float(point_c[key]) - float(point_b[key]))
    if resolved and operating is not None and op_c is not None:
        op_b = operating_metrics(y, b, operating)
        for i, name in enumerate(("incumbent", "target"), start=len(BAND + GUARDS)):
            key = f"{name}_recall"
            out["operating_objective"][name] = summary(deltas[:, i], op_c[key] - op_b[key])
    return out


# --- Route cohorts (scripts/autocollie_cohorts.py) -------------------------------------------------
# A cohort is one route's dev rows as the shipped decision sees them: every malware file and the benign
# files that can set a strict cut, with importance weights for the benign files sampled from the rest.
# Allowances are rates: the share of the route's dev benign files the shipped decision flags at the
# incumbent default and at the next stricter rung. A route the decision never lets fire there gets a
# zero allowance, and its objective becomes recall above every benign file.


def _weighted_recall(scores: np.ndarray, y: np.ndarray, w: np.ndarray, rate: float,
                     order: np.ndarray | None = None) -> float:
    benign = np.flatnonzero(y == 0)
    if order is None:
        order = benign[np.argsort(-scores[benign], kind="stable")]
    cut = _cut(scores[order], w[order], rate * float(w[benign].sum()))
    mal = y == 1
    total = float(w[mal].sum())
    return float(w[mal & (scores > cut)].sum()) / total if total > 0 else math.nan


def cohort_operating(y: np.ndarray, scores: np.ndarray, weights: np.ndarray,
                     rates: tuple[float, float]) -> dict[str, float]:
    """Weighted recall at the incumbent and target allowances (rates of the route's benign files)."""
    y = np.asarray(y).astype(int)
    s = np.asarray(scores, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    return {"incumbent_recall": _weighted_recall(s, y, w, rates[0]),
            "target_recall": _weighted_recall(s, y, w, rates[1])}


def paired_cohort(y: np.ndarray, candidate: np.ndarray, baseline: np.ndarray, weights: np.ndarray, *,
                  levels: tuple[int, int], rates: tuple[float, float], draws: int = BOOTSTRAP_DRAWS,
                  seed: int = 0) -> dict[str, Any]:
    """Candidate minus baseline at the cohort's two allowances, with paired Poisson-bootstrap intervals.

    The shape matches ``paired_bootstrap``'s ``operating_objective`` so autocollie reads both alike.
    """
    y = np.asarray(y).astype(int)
    c = np.asarray(candidate, dtype=np.float64)
    b = np.asarray(baseline, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    if not (y.shape == c.shape == b.shape == w.shape):
        raise ValueError("labels, weights and both score arrays must align row for row")
    if not (0.0 <= rates[1] <= rates[0] <= 1.0):
        raise ValueError(f"invalid allowances {rates}")
    objective: dict[str, Any] = {"incumbent_fpr": int(levels[0]), "target_fpr": int(levels[1]),
                                 "incumbent_rate": float(rates[0]), "target_rate": float(rates[1]),
                                 "resolved": bool((y == 1).any() and (y == 0).any())}
    out: dict[str, Any] = {"draws": draws, "n_benign": int((y == 0).sum()), "n_malware": int((y == 1).sum()),
                           "operating_objective": objective}
    if not objective["resolved"]:
        return out
    benign = np.flatnonzero(y == 0)
    order_c = benign[np.argsort(-c[benign], kind="stable")]
    order_b = benign[np.argsort(-b[benign], kind="stable")]
    point_c = cohort_operating(y, c, w, rates)
    point_b = cohort_operating(y, b, w, rates)
    rng = np.random.default_rng(seed)
    deltas = np.empty((draws, 2))
    for d in range(draws):
        wd = w * rng.poisson(1.0, w.size)
        for i, rate in enumerate(rates):
            deltas[d, i] = (_weighted_recall(c, y, wd, rate, order_c) - _weighted_recall(b, y, wd, rate, order_b))
    for i, name in enumerate(("incumbent", "target")):
        lo, hi = np.nanpercentile(deltas[:, i], [2.5, 97.5])
        objective[name] = {"delta": point_c[f"{name}_recall"] - point_b[f"{name}_recall"], "lo95": float(lo),
                           "hi95": float(hi), "p_gain": float(np.mean(deltas[:, i] > 0))}
    objective["candidate"] = point_c
    objective["baseline"] = point_b
    return out
