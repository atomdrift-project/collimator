"""Tail-band objective (src/collimator/tail.py)."""
import numpy as np
import pytest

from collimator import tail


def _rows(seed, benign=2_000_000, malware=20_000, lift=0.0):
    rng = np.random.default_rng(seed)
    y = np.r_[np.zeros(benign, int), np.ones(malware, int)]
    p = np.r_[rng.normal(-7, 1.5, benign), rng.normal(0.5 + lift, 2.5, malware)]
    return y, 1 / (1 + np.exp(-p))


def test_budgets_follow_the_per_100m_rate():
    assert tail.fp_budget(2_000_000, 100) == 2
    assert tail.fp_budget(2_000_000, 1000) == 20
    assert tail.fp_budget(400_000, 100) == 0


def test_band_is_the_mean_of_nested_levels():
    y, p = _rows(0)
    m = tail.band_metrics(y, p)
    recalls = [m[f"recall_at_{lv}_per_100M"] for lv in tail.BAND]
    assert recalls == sorted(recalls)
    assert m["tail_band_recall"] == pytest.approx(np.mean(recalls))
    assert m["recall_at_10000_per_100M"] >= recalls[-1]
    benign = p[y == 0]
    cut = np.sort(benign)[::-1][m["fp_budget_at_1000_per_100M"]]
    assert (benign > cut).sum() <= m["fp_budget_at_1000_per_100M"]


def test_ties_at_the_cut_are_not_recall():
    y = np.array([0, 0, 1, 1])
    p = np.array([1.0, 0.1, 1.0, 0.9], dtype=np.float32)
    m = tail.band_metrics(y, p)  # zero allowance: the cut is the benign file at 1.0
    assert m["tail_band_recall"] == 0.0


def test_paired_bootstrap_sees_a_real_gain_and_not_a_null_one():
    y, base = _rows(1)
    _, better = _rows(1, lift=1.5)
    gain = tail.paired_bootstrap(y, better, base, draws=200)
    assert gain["tail_band"]["lo95"] > 0
    same = tail.paired_bootstrap(y, base, base, draws=50)
    assert same["tail_band"]["delta"] == 0 and same["tail_band"]["lo95"] == 0 == same["tail_band"]["hi95"]
