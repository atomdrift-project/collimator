"""The recall target is fitted on dev, while runtime uses ordinary logit blend decisions."""
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

from collimator import data, ladder, policy, recall_blend

_spec = importlib.util.spec_from_file_location(
    "recall_ladder_step", Path(__file__).parents[1] / "scripts/azoth_level_ladder.py"
)
step = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = step
_spec.loader.exec_module(step)


def _scores():
    labels = np.r_[np.ones(200, np.int8), np.zeros(2100, np.int8)]
    # Neither score alone separates the classes. The two benign tails are disjoint.
    scores = {"general": labels * 4., "filegroups/source": labels * 4., "filetypes/go": labels * 0.}
    scores["general"][200:220] = 6.
    scores["filegroups/source"][220:240] = 6.
    return scores, labels


def test_convex_weights_and_budget_include_ties():
    scores, labels = _scores()
    decision = recall_blend.fit(scores, labels, target=.74, max_fp=0)
    assert sum(decision["blend"]["weights"]) == pytest.approx(1.)
    assert np.array_equal(policy.margin(scores, decision, len(labels)) >= 0, labels == 1)
    for s in scores.values():
        s[200] = s[0]
    assert recall_blend.fit(scores, labels, target=.74, max_fp=0) is None
    assert recall_blend.fit(scores, labels, target=.74, max_fp=1)


def test_grid_minimum_counts_ties_and_unreachable_positives():
    scores, labels = _scores()
    assert recall_blend.minimum_fp(scores, labels, .90) == 0
    for values in scores.values():
        values[:20] = np.nan  # exactly 90% still reachable
        values[200:203] = values[20]
    assert recall_blend.minimum_fp(scores, labels, .90) == 3
    assert recall_blend.minimum_fp(scores, labels, .901) is None
    assert recall_blend.minimum_fp({}, labels, .90) is None
    with pytest.raises(ValueError):
        recall_blend.minimum_fp(scores, labels, 0.)


def test_fold_labels_do_not_influence_own_cut():
    scores, labels = _scores()
    n = len(labels)
    folds = np.arange(n) % 2

    def fitted(y):
        held = ladder.HeldOut(y, np.zeros(n), np.zeros(n), np.arange(n))
        return recall_blend.cross_fit(scores, held, folds, 2, .001, target=.74, max_rate=150.)[0]

    before = fitted(labels)
    changed = labels.copy()
    changed[folds == 0] = 0
    after = fitted(changed)
    assert np.array_equal(before.m0[folds == 0], after.m0[folds == 0])
    assert np.array_equal(before.m25[folds == 0], after.m25[folds == 0])
    assert np.all(after.m25[folds == 1] == 0.)  # no positives left in the fitting fold


def test_route_alignment_and_served_decisions():
    scores, labels = _scores()
    n = len(labels)
    table = {"route_names": list(scores), "row_ids": np.arange(n + 1),
             "file_types": np.full(n + 1, "go"), "labels": np.r_[labels, 0],
             "sha_bucket": np.r_[data.TEST_BUCKET_MAX + np.arange(n) % 2, 0],
             "logits": np.stack([np.r_[s, 99.] for s in scores.values()])}
    levels = [{"level": lv, "hostile": {"best": {"thresholds": {"general": 10.}}}} for lv in (0, 25)]
    entry = {"models": list(scores), "filetype": "go", "levels": levels}
    policies = {"routes": {"filetypes/go": entry}}
    held = {"go": ladder.HeldOut(labels[::-1], np.zeros(n), np.zeros(n), np.arange(n)[::-1])}
    costs = {}
    blends = step.fit_recall_blends(table, policies, held, {"go": .01}, {"go": .74}, 2, 0.,
                                    costs_at_90=costs)
    assert costs == {"go": {"fp": 0, "benign": 2100, "per_100M": 0.}}
    assert np.array_equal(held["go"].m0 >= 0, labels[::-1] == 1)
    config = {"levels": [{"level": lv, "hostile": {"thresholds": {"general": 4.}}} for lv in (0, 25)]}
    rungs = [ladder.Rung(0, 1, 2., 0, 0, 0., "tail"), ladder.Rung(25, 2, -.1, 0, 0, 0., "measured")]
    step.apply(policies, config, rungs, offsets={"go": -1.5}, blends=blends)
    assert ladder.curve_bases(policies)["go"] == blends["go"]
    for rung, name in zip(rungs, ["l0", "sweep"], strict=True):
        expected = policy.margin(scores, blends["go"][name], n) - rung.delta
        actual = policy.margin(scores, ladder.entry_decision(levels, rung.level), n)
        np.testing.assert_allclose(actual, expected)
    # Tie a benign dev row with the positives. The final test row already scores above both.
    table["logits"][:, 200] = table["logits"][:, 0]
    assert not step.fit_recall_blends(table, policies, held, {"go": .01}, {"go": .74}, 2, 0.,
                                      costs_at_90=costs)
    assert costs["go"]["fp"] == 1
    assert costs["go"]["per_100M"] == pytest.approx(.01 * ladder.PER / 2100)
    table["labels"][0] = 0
    with pytest.raises(ValueError, match="labels differ"):
        step.fit_recall_blends(table, policies, held, {"go": .01}, {"go": .74}, 2, 0.)


def test_missing_scores_remain_missing_and_clipped_ties_consume_budget():
    scores, labels = _scores()
    for score in scores.values():
        score[labels == 1] = 50.
        score[200] = 20.
        score[201] = np.nan
    assert recall_blend.fit(scores, labels, target=.75, max_fp=0) is None
    decision = recall_blend.fit(scores, labels, target=.75, max_fp=1)
    margin = policy.margin(scores, decision, len(labels))
    assert margin[200] == pytest.approx(0.)
    assert margin[201] == -np.inf


def test_population_cost_limit_falls_back_to_both_original_families():
    scores, labels = _scores()
    for score in scores.values():
        score[200:204] = 10.
    n = len(labels)
    held = ladder.HeldOut(labels, np.full(n, -4.), np.full(n, -2.), np.arange(n))
    out, base = recall_blend.cross_fit(scores, held, np.arange(n) % 2, 2, .05, target=.75, max_rate=220.)
    assert base is None
    np.testing.assert_array_equal(out.m0, held.m0)
    np.testing.assert_array_equal(out.m25, held.m25)
    assert recall_blend.cross_fit(scores, held, np.arange(n) % 2, 2, 0., target=.75, max_rate=220.) is None


def test_fold_and_served_geometry_match_for_identical_distributions():
    scores, labels = _scores()
    n = len(labels)
    held = ladder.HeldOut(labels, np.zeros(n), np.zeros(n), np.arange(n))
    out, bases = recall_blend.cross_fit(scores, held, np.arange(n) % 2, 2, .001, target=.75, max_rate=0.)
    np.testing.assert_allclose(out.m0, policy.margin(scores, bases["l0"], n))
    np.testing.assert_allclose(out.m25, policy.margin(scores, bases["sweep"], n))
    assert np.all(out.m25 > out.m0)
    assert np.allclose(out.m0[labels == 1], 0.)


def test_saved_sparse_offsets_replay_aliases_and_fallbacks():
    h = ladder.HeldOut(np.array([0, 1]), np.zeros(2), np.ones(2), np.array([7, 8]))
    held = {"owner": h, "alias": h, "unmapped": h}
    replay = step.apply_fold_offsets(held, {ft: np.array([1, 0]) for ft in held},
                                     {"owner": ["owner", "alias"]}, [{"owner": .5}, {}])
    for ft in ("owner", "alias"):
        np.testing.assert_array_equal(replay[ft].m0, [0., .5])
        np.testing.assert_array_equal(replay[ft].m25, [1., 1.5])
    np.testing.assert_array_equal(replay["unmapped"].m0, h.m0)


def test_recall_requests_are_validated():
    import argparse

    assert step.parse_blend("go=.76") == ("go", .76)
    for bad in ("go", "=0.7", "go=nan", "go=0.95", "go=0"):
        with pytest.raises(argparse.ArgumentTypeError):
            step.parse_blend(bad)


def test_comparison_preserves_release_curve_and_triage_margins(tmp_path, monkeypatch):
    import json

    root = tmp_path / "release"
    root.mkdir()
    comparison = tmp_path / "comparison"
    cache = tmp_path / "held.npz"
    rng = np.random.default_rng(7)
    labels = np.r_[np.zeros(100_000, int), np.ones(1000, int)]
    n = len(labels)
    ids = np.arange(n)
    names = ["general", "filegroups/source", "filetypes/go"]
    logits = rng.normal(-5, 1, (3, n)) + 8 * labels
    np.savez(root / "score_table.npz", row_ids=ids, file_types=np.full(n, "go"), labels=labels,
             sha_bucket=data.TEST_BUCKET_MAX + ids % 8, route_names=names, logits=logits)
    grid = [0, 1, 25, 1250]
    config = {"levels": [{"level": lv, "hostile": {"thresholds": {"general": 1.}}} for lv in grid]}
    levels = [{"level": lv, "hostile": {"best": {"thresholds": {"general": 1.}}}} for lv in grid]
    policies = {"routes": {"filetypes/go": {"filetype": "go", "models": names, "levels": levels}}}
    (root / "config.json").write_text(json.dumps(config))
    (root / "route_policies.json").write_text(json.dumps(policies))
    monkeypatch.setattr(step, "population_mix", lambda *args: {"go": 1})
    monkeypatch.setattr(step, "cross_fit", lambda *args: {
        "go": ladder.HeldOut(labels, logits[0] - 1., logits[0] - 1., ids)})
    argv = ["ladder", "--azoth-root", str(root), "--save-held-out", str(cache), "--no-filetype-offsets"]
    monkeypatch.setattr(sys, "argv", argv)
    assert step.main() == 0
    prior = (root / "config.json").read_bytes(), (root / "route_policies.json").read_bytes()
    monkeypatch.setattr(sys, "argv", argv + ["--recall-blend", "go=.8", "--recall-comparison-dir", str(comparison)])
    assert step.main() == 0
    assert prior == ((root / "config.json").read_bytes(), (root / "route_policies.json").read_bytes())
    held, identity = step.load_held_out(cache)
    np.testing.assert_array_equal(held["go"].m0, logits[0] - 1.)
    assert "recall_blends" not in identity
    report = json.loads((comparison / "level_ladder.json").read_text())
    assert report["recall_blends"]["fitted"] == ["go"]
    assert report["recall_at_default"]["go"]["malware"] == 1000
