"""Tail-band objective (src/collimator/tail.py)."""
import json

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
    assert tail.fp_budget(100_000_000, 0) == 0
    assert tail.fp_budget(200_000_000, 0) == 1


def test_operating_levels_require_a_population_rate_policy(tmp_path):
    config = tmp_path / "config.json"
    assert tail.operating_levels(config) is None
    config.write_text(json.dumps({"default_severity_level": 25}))
    assert tail.operating_levels(config) is None
    for incumbent, expected in [(3000, (3000, 2700)), (1, (1, 0)), (0, None)]:
        config.write_text(json.dumps({"level_semantics": "population_rate_per_100M_v1",
                                      "default_severity_level": incumbent}))
        assert tail.operating_levels(config) == expected
    # With a published grid the target is the rung the default chooser tries next.
    config.write_text(json.dumps({"level_semantics": "population_rate_per_100M_v1", "default_severity_level": 1500,
                                  "levels": [{"level": lv} for lv in (0, 500, 1000, 1250, 1500, 2000)]}))
    assert tail.operating_levels(config) == (1500, 1250)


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


def test_paired_operating_points_report_a_gain_at_the_frozen_target():
    levels = (3000, 2700)
    y, base = _rows(1, benign=100_000, malware=3000)
    _, better = _rows(1, benign=100_000, malware=3000, lift=1.5)
    op = tail.paired_bootstrap(y, better, base, draws=100, operating=levels)["operating_objective"]
    assert (op["incumbent_fpr"], op["target_fpr"], op["resolved"]) == (3000, 2700, True)
    assert op["target"]["lo95"] > 0
    assert op["target"]["delta"] == pytest.approx(
        tail.operating_metrics(y, better, levels)["target_recall"]
        - tail.operating_metrics(y, base, levels)["target_recall"])
    assert op["incumbent"]["lo95"] > 0


def test_equal_allowances_cannot_establish_an_operating_gain():
    y, p = _rows(1, benign=50_000, malware=100)
    assert tail.fp_budget(50_000, 3000) == tail.fp_budget(50_000, 2700) == 1
    out = tail.paired_bootstrap(y, p, p, draws=10, operating=(3000, 2700))
    assert out["operating_objective"] == {"incumbent_fpr": 3000, "target_fpr": 2700, "resolved": False}
    assert "tail_band" in out


def test_cohort_recall_matches_unweighted_counts_and_reweights_samples():
    y, p = _rows(3, benign=200_000, malware=2000)
    rate = 20 / 200_000  # twenty benign files above the cut
    full = tail.cohort_operating(y, p, np.ones(y.size), (rate, rate / 2))
    benign = np.sort(p[y == 0])[::-1]
    assert full["incumbent_recall"] == pytest.approx(np.mean(p[y == 1] > benign[20]))
    assert full["target_recall"] == pytest.approx(np.mean(p[y == 1] > benign[10]))
    # Keep the top 2000 benign files, sample a tenth of the rest at weight 10: the allowance still lands
    # within the kept top, so recall is unchanged.
    rng = np.random.default_rng(0)
    top_benign = (y == 0) & (np.argsort(np.argsort(-np.where(y == 0, p, -np.inf))) < 2000)
    rest = (y == 0) & ~top_benign
    sampled = rest & (rng.random(y.size) < 0.1)
    keep = (y == 1) | top_benign | sampled
    w = np.where(sampled, rest.sum() / sampled.sum(), 1.0)[keep]
    sub = tail.cohort_operating(y[keep], p[keep], w, (rate, rate / 2))
    assert sub["incumbent_recall"] == pytest.approx(full["incumbent_recall"])


def test_paired_cohort_sees_a_real_gain_at_the_stricter_rung():
    y, base = _rows(1, benign=100_000, malware=3000)
    _, better = _rows(1, benign=100_000, malware=3000, lift=1.5)
    w = np.ones(y.size)
    out = tail.paired_cohort(y, better, base, w, levels=(1500, 1250), rates=(30e-5, 20e-5), draws=100)
    op = out["operating_objective"]
    assert (op["incumbent_fpr"], op["target_fpr"], op["resolved"]) == (1500, 1250, True)
    assert op["target"]["lo95"] > 0 and op["incumbent"]["lo95"] > 0
    same = tail.paired_cohort(y, base, base, w, levels=(1500, 1250), rates=(30e-5, 20e-5), draws=20)
    assert same["operating_objective"]["target"]["delta"] == 0 == same["operating_objective"]["target"]["hi95"]


def test_a_zero_allowance_scores_recall_above_every_benign_file():
    y = np.array([0, 0, 1, 1, 1])
    p = np.array([0.2, 0.9, 0.95, 0.5, 0.99])
    out = tail.cohort_operating(y, p, np.ones(5), (0.0, 0.0))
    assert out == {"incumbent_recall": pytest.approx(2 / 3), "target_recall": pytest.approx(2 / 3)}
