"""Severity ladder (src/collimator/ladder.py): shared logit shifts, one rung per level."""
from __future__ import annotations


import numpy as np
import pytest

from collimator import ladder


def _held(seed: int, benign: int, malware: int, offset: float = 0.0) -> ladder.HeldOut:
    """Synthetic held-out rows: benign margins fall off steeply, malware sits higher."""
    rng = np.random.default_rng(seed)
    labels = np.r_[np.zeros(benign, int), np.ones(malware, int)]
    m0 = np.r_[rng.normal(-6, 1.6, benign), rng.normal(1.5, 2.0, malware)] + offset
    m25 = m0 + 0.7  # the L25 entry is looser than the L0 entry
    return ladder.HeldOut(labels, m0, m25)


HELD = {"javascript": _held(1, 400_000, 40_000), "pe": _held(2, 200_000, 60_000, 0.3),
        "tiny": _held(3, 200, 50)}
MIX = {"javascript": 60, "pe": 30, "tiny": 5, "unmeasured": 5}
GRID = [0, 1, 5, 10, 25, 50, 100, 250, 1000, 5000, 10000, 25000]  # per 100M


def test_shift_adds_delta_in_log_odds():
    assert ladder.shift(6.9, 1.0) == pytest.approx(7.9)  # the odds move by e
    assert ladder.shift(6.9, 0.0) == 6.9
    assert ladder.shift(None, 2.0) is None  # a cut that never fires stays so


def test_shift_decision_moves_every_kind_of_cut():
    decision = {"policy": "p", "thresholds": {"a": 0.9, "b": None},
                "blend": {"routes": ["a"], "weights": [1.0], "intercept": 0.0, "threshold": 0.8},
                "conjunctions": [{"a": 0.5, "b": 0.6}]}
    out = ladder.shift_decision(decision, 1.0)
    assert out["thresholds"]["a"] > 0.9 and out["thresholds"]["b"] is None
    assert out["blend"]["threshold"] > 0.8
    assert out["conjunctions"][0]["a"] > 0.5 and out["conjunctions"][0]["b"] > 0.6
    assert decision["thresholds"]["a"] == 0.9  # the input is untouched
    assert out["policy"] == "p"


def test_logit_margin_fires_exactly_where_the_shifted_policy_does():
    rng = np.random.default_rng(0)
    scores = {"a": rng.uniform(0.9, 1.0, 1000).astype(np.float32)}
    decision = {"thresholds": {"a": 0.99}}
    m = ladder.logit_margin(scores, decision, 1000)
    for delta in (0.0, 0.5, 2.0):
        cut = ladder.shift(0.99, delta)
        assert np.array_equal(m >= delta - 1e-9, scores["a"].astype(np.float64) >= cut - 1e-12)


def test_unmeasurable_filetypes_get_no_weight():
    weights, coverage = ladder.weights_for(HELD, MIX)
    assert set(weights) == {"javascript", "pe"}
    assert sum(weights.values()) == pytest.approx(1.0)
    assert coverage == pytest.approx(90 / 100)


def test_rungs_are_ordered_distinct_and_on_the_curve():
    rungs, curve = ladder.choose_ladder(HELD, MIX, GRID, scale=7 / 8)
    assert [r.level for r in rungs] == GRID
    ts = [r.t for r in rungs]
    assert all(b < a for a, b in zip(ts, ts[1:], strict=False))  # strictly looser, level by level
    for r in rungs[1:]:
        assert r.rate == pytest.approx(r.level, rel=0.015)  # cut read off the knots (0.02 decades apart)
    recalls = [r.recall for r in rungs]
    assert recalls == sorted(recalls)


def test_every_integer_level_is_distinct():
    _, curve = ladder.choose_ladder(HELD, MIX, GRID, scale=7 / 8)
    ts = [curve.t_at(float(level)) for level in range(1, 1001)]
    assert all(b < a for a, b in zip(ts, ts[1:], strict=False))


def test_the_curve_is_continuous_where_the_tail_hands_over():
    _, curve = ladder.choose_ladder(HELD, MIX, GRID, scale=7 / 8)
    u = curve.tail.u
    assert curve.rate(u + 1e-9) == pytest.approx(curve.rate(u - 1e-9), rel=1e-3)
    assert curve.tail.shape >= 0


def test_l0_is_stricter_than_l1_and_the_strict_end_is_the_tail():
    rungs, curve = ladder.choose_ladder(HELD, MIX, GRID, scale=7 / 8)
    by = {r.level: r for r in rungs}
    assert by[0].t == pytest.approx(curve.l0_t)
    assert by[0].t > by[1].t
    assert by[0].rate == pytest.approx(by[1].rate / 2)
    assert by[0].target_rate == 0.5
    assert by[0].basis == "tail"
    assert by[1].basis == "tail"
    assert by[GRID[-1]].basis == "measured"


def test_the_path_coordinate_orders_phase_one_above_phase_two():
    m0 = np.array([3.0, 0.5, -1.0, -1.0])
    m25 = np.array([0.0, 0.0, 2.0, -3.0])
    t = ladder.path_coordinate(m0, m25, a_last=0.0)
    assert t[0] == 3.0 and t[1] == 0.5
    assert t[2] == pytest.approx(0.0 - (ladder.A_MAX - 2.0)) and t[2] < 0 and t[3] < t[2]
    assert ladder.phase_delta(t[0], 0.0) == (1, 3.0)
    assert ladder.phase_delta(t[2], 0.0) == (2, pytest.approx(2.0))


def test_knots_are_monotone():
    _, curve = ladder.choose_ladder(HELD, MIX, GRID, scale=7 / 8)
    knots = curve.knots()
    assert knots[0][0] == pytest.approx(1.0)
    assert all(b[0] > a[0] and b[1] < a[1] for a, b in zip(knots, knots[1:], strict=False))


def test_saturated_benign_files_are_reported_not_fitted():
    held = dict(HELD)
    h = held["javascript"]
    m0 = h.m0.copy()
    m0[np.flatnonzero(h.labels == 0)[:3]] = np.inf
    held["javascript"] = ladder.HeldOut(h.labels, m0, h.m25)
    _, curve = ladder.choose_ladder(held, MIX, GRID, scale=7 / 8)
    assert curve.saturated_events == 3 and curve.saturated_rate > 0


def test_a_path_without_measurable_filetypes_is_refused():
    with pytest.raises(ValueError):
        ladder.choose_ladder({"tiny": HELD["tiny"]}, MIX, GRID, scale=7 / 8)


def test_the_sweep_merges_or_rules_and_skips_a_blend():
    levels = [
        {"level": 0, "hostile": {"best": {"thresholds": {"a": 0.99, "b": 0.98}}}},
        {"level": 5, "hostile": {"best": {"thresholds": {"a": 0.97}}}},
        {"level": 10, "hostile": {"best": {"blend": {"routes": ["a"], "weights": [1.0], "intercept": 0.0,
                                                      "threshold": 0.5}}}},
        {"level": 25, "hostile": {"best": {"thresholds": {"c": 0.9}, "conjunctions": [{"a": 0.5, "b": 0.5}]}}},
        {"level": 100, "hostile": {"best": {"thresholds": {"a": 0.1}}}},
    ]
    d = ladder.sweep_decision(levels, 25)
    assert d["thresholds"] == {"a": 0.97, "b": 0.98, "c": 0.9}
    assert d["conjunctions"] == [{"a": 0.5, "b": 0.5}]
    assert "blend" not in d


def test_level_of_inverts_t_of_on_the_knots():
    knots = [(1.0, 8.0), (10.0, 5.0), (100.0, 2.0), (1000.0, -1.0)]
    for level in (1.0, 3.0, 10.0, 11.0, 99.0, 100.0, 640.0):
        t = ladder.t_of(level, 9.0, knots)
        assert ladder.level_of(t, 9.0, knots) == pytest.approx(level, rel=1e-12)
    got = ladder.level_of([9.5, 9.0, 8.5, 8.0, 5.0, -1.0, -1.5, float('nan')], 9.0, knots)
    assert list(got[:6]) == pytest.approx([0.0, 0.0, 1.0, 1.0, 10.0, 1000.0])
    assert np.isnan(got[6]) and np.isnan(got[7])
    # A file is flagged at L exactly when its level is at most L.
    t = np.linspace(-2, 10, 997)
    for level in (1.0, 10.0, 11.0, 12.0, 250.0):
        assert np.array_equal(t >= ladder.t_of(level, 9.0, knots), ladder.level_of(t, 9.0, knots) <= level)


def test_knots_stop_at_the_wire_maximum():
    held = {'pe': _held(3, 400_000, 2000)}
    _, curve = ladder.choose_ladder(held, {'pe': 1.0}, [1, 100], scale=1.0)
    assert curve.knots()[-1][0] <= ladder.WIRE_MAX_LEVEL


def test_decision_only_keeps_what_a_decision_is_evaluated_with():
    full = {'thresholds': {'general': 0.9}, 'conjunctions': [], 'f1': 0.5, 'tp': 3, 'policy': 'x'}
    assert ladder.decision_only(full) == {'thresholds': {'general': 0.9}}


def test_the_tail_fit_reports_a_negative_shape():
    # A bounded (negative-shape) Pareto: the unconstrained diagnostic must find it, not drift on the
    # exponential likelihood; the shape used for levels stays floored at 0.
    rng = np.random.default_rng(3)
    shape, scale = -0.3, 1.0
    u = rng.random(20_000)
    excess = scale / shape * ((1 - u) ** -shape - 1)
    _, floored, free = ladder._fit_tail(excess, np.ones_like(excess))
    assert floored == 0.0
    assert free == pytest.approx(shape, abs=0.05)


def test_resolve_preset_fpr_matches_level_plan_cli_contract():
    # Halving/doubling around L5 = default_fpr (LEVEL_PLAN_CLI.md).
    assert [ladder.resolve_preset_fpr(p, 3000) for p in range(10)] == [
        94, 188, 375, 750, 1500, 3000, 6000, 12000, 24000, 32767,
    ]
    assert [ladder.resolve_preset_fpr(p, 6000) for p in range(10)] == [
        188, 375, 750, 1500, 3000, 6000, 12000, 24000, 32767, 32767,
    ]
    # Positive default never rounds down to 0 for L0..L9.
    assert [ladder.resolve_preset_fpr(p, 1) for p in range(10)] == [
        1, 1, 1, 1, 1, 1, 2, 4, 8, 16,
    ]
    # Zero default resolves all presets to 0.
    assert [ladder.resolve_preset_fpr(p, 0) for p in range(10)] == [0] * 10
    # Capped at max_fpr.
    assert ladder.resolve_preset_fpr(9, 20000, max_fpr=32767) == 32767
    assert ladder.resolve_preset_fpr(8, 3000, max_fpr=4000) == 4000
    with pytest.raises(ValueError):
        ladder.resolve_preset_fpr(10, 3000)
    with pytest.raises(ValueError):
        ladder.resolve_preset_fpr(-1, 3000)


def test_bundle_max_fpr_reads_curve_knots_or_levels():
    assert ladder.bundle_max_fpr({"level_curve": {"knots": [[1.0, 5.0], [12345.9, -2.0]]}}) == 12345
    assert ladder.bundle_max_fpr({"level_curve": {"knots": [[1.0, 5.0], [90000.0, -2.0]]}}) == 32767
    assert ladder.bundle_max_fpr({"levels": [{"level": 0}, {"level": 2500}]}) == 2500
    assert ladder.bundle_max_fpr({}) == 32767
