"""Scores in log-odds: the precision contract shared with Scan (LEVEL_PLAN.md, continuous levels).

A model's score is its raw tree margin ``z``, the log-odds of malware. Probabilities near 1 run out of
float32 (spacing 6e-8) and of float64 (1e-16), and logits do not, so every decision compares logits in
float64 and probabilities are for display only.

Ensembles keep their probability semantics exactly while staying in log-odds:

* mean:   ``logit(mean_i sigmoid(z_i))``, computed as
          ``logsumexp(log sigmoid(z_i)) - logsumexp(log(1 - sigmoid(z_i)))``; the 1/K cancels and no step
          leaves log space, so it is exact for any margin.
* median: the middle member's margin (the sigmoid is monotone); for an even count, the mean formula over
          the two middle members, which is the midpoint of their probabilities as before.

Scan implements the same arithmetic (``scan/src/model/backend.rs``); change both together.
"""
from __future__ import annotations

from collections.abc import Iterable

import numpy as np

AGGREGATIONS = ("mean", "median")


def logit(p) -> np.ndarray:
    """Log-odds of a probability in float64. 0 and 1 map to -inf and +inf."""
    p = np.asarray(p, dtype=np.float64)
    with np.errstate(divide="ignore"):
        return np.log(p) - np.log1p(-p)


def expit(z) -> np.ndarray:
    """Probability of a log-odds in float64, for display and legacy consumers."""
    z = np.asarray(z, dtype=np.float64)
    return np.exp(-np.logaddexp(0.0, -z))


def _log_sigmoid(z: np.ndarray) -> np.ndarray:
    return -np.logaddexp(0.0, -z)


def mean_probability_logit(margins: np.ndarray) -> np.ndarray:
    """``logit(mean_i sigmoid(z_i))`` over axis 0 of a (members, rows) array, without leaving log space."""
    z = np.asarray(margins, dtype=np.float64)
    if z.ndim == 1:
        return z.copy()
    pos = np.logaddexp.reduce(_log_sigmoid(z), axis=0)
    neg = np.logaddexp.reduce(_log_sigmoid(-z), axis=0)
    return pos - neg


def median_logit(margins: np.ndarray) -> np.ndarray:
    """The median member's log-odds; an even count takes the midpoint of the two middle probabilities."""
    z = np.sort(np.asarray(margins, dtype=np.float64), axis=0)
    k = z.shape[0]
    if k % 2:
        return z[k // 2].copy()
    return mean_probability_logit(z[k // 2 - 1: k // 2 + 1])


def combine(margins: Iterable[np.ndarray], aggregation: str = "mean") -> np.ndarray:
    """An ensemble's log-odds from its members' margins."""
    stacked = np.asarray(list(margins), dtype=np.float64)
    if stacked.ndim != 2 or not stacked.shape[0]:
        raise ValueError("combine needs a non-empty (members, rows) array of margins")
    if aggregation == "median":
        return median_logit(stacked)
    if aggregation == "mean":
        return mean_probability_logit(stacked)
    raise ValueError(f"unknown ensemble aggregation {aggregation!r}; expected one of {AGGREGATIONS}")
