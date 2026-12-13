"""Per-filetype offsets on the ladder path: fitted, cross-fitted, and shipped as shifted base decisions."""
import importlib.util
import sys
from pathlib import Path

import numpy as np

from collimator import data, ladder, policy

_spec = importlib.util.spec_from_file_location(
    "azoth_level_ladder_offsets", Path(__file__).resolve().parents[1] / "scripts" / "azoth_level_ladder.py")
step = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = step
_spec.loader.exec_module(step)

K = 4


def _held(rng, benign, malware, ben_mu, mal_mu):
    labels = np.r_[np.zeros(benign, int), np.ones(malware, int)]
    m0 = np.r_[rng.normal(ben_mu, 1.0, benign), rng.normal(mal_mu, 1.0, malware)]
    return ladder.HeldOut(labels, m0, m0 + 1.0, np.arange(labels.size))


def _setup(seed=0):
    """'cheap' separates well but sits low on the shared path; 'dear' is the reverse; 'tiny' is unweighted."""
    rng = np.random.default_rng(seed)
    held = {"cheap": _held(rng, 40_000, 4000, -9.0, -3.0), "dear": _held(rng, 40_000, 4000, -6.0, -5.0),
            "tiny": _held(rng, 50, 400, -6.0, -2.0)}
    folds = {ft: np.arange(h.labels.size) % K for ft, h in held.items()}
    bases = {ft: {} for ft in held}
    weights = {"cheap": 0.5, "dear": 0.5}
    return held, folds, bases, weights


def test_offsets_move_the_budget_to_the_filetype_with_cheap_recall_and_never_offset_unweighted_ones():
    held, folds, bases, weights = _setup()
    adjusted, offsets, per_fold = step.fit_filetype_offsets(held, folds, K, bases, weights, scale=1.0,
                                                            level=1500.0, shrink=1.0, min_malware=0,
                                                            max_loss=None)
    assert offsets.get("cheap", 0) > 0 and offsets.get("dear", 0) <= 0
    assert "tiny" not in offsets and all("tiny" not in f or f["tiny"] == 0 for f in per_fold)
    assert len(per_fold) == K
    # Each row carries the offsets fitted without its fold.
    for f in range(K):
        rows = folds["cheap"] == f
        assert np.allclose(adjusted["cheap"].m0[rows] - held["cheap"].m0[rows], per_fold[f]["cheap"])
        assert np.allclose(adjusted["cheap"].m25[rows] - held["cheap"].m25[rows], per_fold[f]["cheap"])
    assert np.array_equal(adjusted["tiny"].m0, held["tiny"].m0)


def test_offsets_raise_recall_at_the_fit_rate_and_shrink_halves_them():
    held, folds, bases, weights = _setup(1)
    full = step.fit_filetype_offsets(held, folds, K, bases, weights, scale=1.0, level=1500.0, shrink=1.0,
                                     max_loss=None)[1]
    half = step.fit_filetype_offsets(held, folds, K, bases, weights, scale=1.0, level=1500.0, shrink=0.5,
                                     max_loss=None)[1]
    assert full
    assert half == {ft: v / 2 for ft, v in full.items()}
    every = {ft: np.ones(h.labels.size, bool) for ft, h in held.items()}
    model = step._OffsetFit(held, {ft: [ft] for ft in held}, every, weights, 1.0, 0.0, ladder.A_MAX)
    model.target = 1500.0
    shared = model.recall(model.current)
    moved = model.recall({ft: model._sorted(ft, full.get(ft, 0.0)) for ft in held})
    assert moved > shared + 0.01


def test_the_fast_recall_matches_the_curve():
    held, _, _, weights = _setup(2)
    curve = ladder.fit_curve({ft: held[ft] for ft in ("cheap", "dear")}, {"cheap": 1, "dear": 1}, scale=1.0)
    every = {ft: np.ones(held[ft].labels.size, bool) for ft in ("cheap", "dear")}
    model = step._OffsetFit(held, {"cheap": ["cheap"], "dear": ["dear"]}, every, weights, 1.0, 0.0, ladder.A_MAX)
    model.target = 2e6  # each synthetic benign file is 1,250 per 100M: this spans ~1,600 of them
    fast = model.recall(model.current)
    t = curve.benign_t[np.searchsorted(curve.benign_rate, model.target, side="right") - 1]
    assert abs(fast - float((curve.malware_t >= t).mean())) < 2e-3


def test_shifted_bases_move_margins_up_by_the_offset_and_borrowers_follow_their_owner():
    scores = {"filetypes/zip": np.array([1.0, 3.0, 5.0]), "general": np.array([0.0, 4.0, 2.0])}
    base = {"l0": {"thresholds": {"filetypes/zip": 4.0, "general": 6.0}}, "sweep": {"thresholds": {"general": 3.0}}}
    policies = {"routes": {"filetypes/zip": {"filetype": "zip", "ladder_base": base, "levels": []}}}
    before = {k: policy.margin(scores, d, 3) for k, d in base.items()}
    step.offset_bases(policies, {"zip": 0.75})
    after = {k: policy.margin(scores, d, 3) for k, d in policies["routes"]["filetypes/zip"]["ladder_base"].items()}
    for k in before:
        assert np.allclose(after[k], before[k] + 0.75)
    assert ladder.curve_base_key({"zip": {}}, "jar") == "zip"


def test_folds_come_from_the_score_table_buckets():
    table = {"row_ids": np.array([30, 10, 20]),
             "sha_bucket": np.array([data.TEST_BUCKET_MAX + 5, data.TEST_BUCKET_MAX, data.TEST_BUCKET_MAX + 2])}
    held = {"pe": ladder.HeldOut(np.zeros(3, int), np.zeros(3), np.zeros(3), np.array([10, 20, 30]))}
    assert step.row_folds(table, held, 4)["pe"].tolist() == [0, 2, 1]


def test_filetypes_with_few_malware_keep_the_shared_shift():
    held, folds, bases, weights = _setup(3)
    _, offsets, per_fold = step.fit_filetype_offsets(held, folds, K, bases, weights, scale=1.0, level=1500.0,
                                                     min_malware=4001)  # 'cheap' and 'dear' have 4,000 malware
    assert offsets == {} and all(not any(f.values()) for f in per_fold)


def test_parallel_fits_match_serial_ones():
    held, folds, bases, weights = _setup(4)
    serial = step.fit_filetype_offsets(held, folds, K, bases, weights, scale=1.0, min_malware=0, max_loss=None)
    parallel = step.fit_filetype_offsets(held, folds, K, bases, weights, scale=1.0, min_malware=0, max_loss=None,
                                         workers=3)
    assert serial[1] == parallel[1] and serial[2] == parallel[2]


def test_the_guard_keeps_every_protected_filetype_near_the_shared_shift():
    # 'dear' separates poorly and sits at the cut; loosening 'cheap' raises the cut and costs 'dear' ~3 points.
    rng = np.random.default_rng(5)
    held = {"cheap": _held(rng, 40_000, 8000, -9.0, -6.5), "dear": _held(rng, 40_000, 1000, -6.0, -5.0)}
    weights = {"cheap": 0.5, "dear": 0.5}
    units = {ft: [ft] for ft in held}
    every = {ft: np.ones(h.labels.size, bool) for ft, h in held.items()}
    level = 2e6  # ~1,600 synthetic benign files
    kw = dict(scale=1.0, level=level, shrink=0.5, min_malware=0, guard_levels=(level, 4e6))
    free = step.fit_offsets(held, units, every, weights, max_loss=None, **kw)
    guarded = step.fit_offsets(held, units, every, weights, max_loss=0.01, **kw)
    model = step._OffsetFit(held, units, every, weights, 1.0, 0.0, ladder.A_MAX)
    base = {lv: model.filetype_recalls(model.current, lv) for lv in (level, 4e6)}

    def worst_loss(offsets):
        state = {ft: model._sorted(ft, offsets.get(ft, 0.0)) for ft in held}
        return max(base[lv][ft] - r for lv in base for ft, r in model.filetype_recalls(state, lv).items())

    assert worst_loss(free) > 0.02  # pooled recall alone sacrifices 'dear'
    assert worst_loss(guarded) <= 0.01 + 1e-9
    model.target = level
    pooled = lambda o: model.recall({ft: model._sorted(ft, o.get(ft, 0.0)) for ft in held})
    assert pooled(free) >= pooled(guarded) > pooled({})
