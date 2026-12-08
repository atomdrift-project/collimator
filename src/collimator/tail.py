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

import math

import numpy as np

PER = 100_000_000
BAND = (100, 250, 500, 1000)  # the per-10M band L10..L100, restated per 100M
GUARDS = (2500, 10000)
CONTRACT = 2  # 2: levels per 100M
BOOTSTRAP_DRAWS = 1000


def fp_budget(n_benign: int, level: int) -> int:
    """Benign files a holdout of ``n_benign`` may flag at ``level`` per 100M."""
    return int(math.floor(level * n_benign / PER)) if n_benign > 0 and level > 0 else 0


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


def band_metrics(y_true: np.ndarray, y_prob: np.ndarray) -> dict[str, float | int | None]:
    """Recall at every band and guard level, the band mean, and the allowances behind them."""
    y = np.asarray(y_true).astype(int)
    p = np.asarray(y_prob, dtype=np.float64)
    benign, malware = p[y == 0], p[y == 1]
    out: dict[str, float | int | None] = {"tail_band_contract": CONTRACT, "tail_band_levels": list(BAND)}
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
                   n_benign_w: float, levels: tuple[int, ...]) -> np.ndarray:
    """Recall per level under one bootstrap draw (weights already applied)."""
    total = mal_w_cum[-1] if mal_w_cum.size else 0.0
    out = np.empty(len(levels))
    for i, level in enumerate(levels):
        cut = _cut(top, top_w, math.floor(level * n_benign_w / PER))
        # Weighted share of malware strictly above the cut; mal_sorted is ascending.
        idx = np.searchsorted(mal_sorted, cut, side="right")
        below = mal_w_cum[idx - 1] if idx > 0 else 0.0
        out[i] = (total - below) / total if total > 0 else math.nan
    return out


def paired_bootstrap(
    y_true: np.ndarray, candidate: np.ndarray, baseline: np.ndarray, *,
    draws: int = BOOTSTRAP_DRAWS, seed: int = 0,
) -> dict[str, float | int | None]:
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
    out: dict[str, float | int | None] = {"tail_band_contract": CONTRACT, "draws": draws,
                                          "n_benign": int(ben.size), "n_malware": int(mal.size)}
    if ben.size == 0 or mal.size == 0:
        return out
    levels = BAND + GUARDS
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
        n_ben_w = float(w_tail.sum() + (rng.poisson(rest) if rest > 0 else 0))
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
    for i, level in enumerate(levels):
        key = f"recall_at_{level}_per_100M"
        out[key] = summary(deltas[:, i], float(point_c[key]) - float(point_b[key]))
    return out
