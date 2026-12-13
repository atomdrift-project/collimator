"""Specialists stop on log-loss after a tree floor, so an easy filetype's scores leave the prior."""
import numpy as np

from collimator import model as model_mod
from collimator import train


def _separable(n=4000, seed=0):
    rng = np.random.default_rng(seed)
    y = (rng.random(n) < 0.1).astype(int)
    X = rng.normal(size=(n, 8)).astype(np.float32)
    X[:, 0] += 6.0 * y  # one feature separates the classes outright
    return X, y


def _fit(metric, floor):
    X, y = _separable()
    Xv, yv = _separable(seed=1)
    clf = model_mod.create_classifier(int((y == 0).sum()), int((y == 1).sum()), learner="azoth", device="cpu",
                                      n_estimators=250, max_depth=6, num_leaves=16, learning_rate=0.02,
                                      early_stopping_metric=metric, min_boost_rounds=floor, num_threads=2)
    train._fit_model(clf, X, y, eval_set=[(Xv, yv)], early_stopping_rounds=10)
    margin = clf.predict(Xv, raw_score=True)
    return clf.booster_.best_iteration, float(np.median(margin[yv == 1]) - np.max(margin[yv == 0]))


def test_saturating_average_precision_stops_early_and_stays_near_the_prior():
    trees, _ = _fit("average_precision", 0)
    assert trees < 60


def test_the_floor_keeps_at_least_its_trees_and_spreads_the_scores():
    ap_trees, ap_gap = _fit("average_precision", 0)
    trees, gap = _fit("binary_logloss", 100)
    assert trees >= 100
    assert gap > ap_gap


def test_the_floor_ignores_iterations_before_it():
    cb = train._floored_early_stopping(stopping_rounds=2, min_rounds=5)

    class Env:
        def __init__(self, it, score):
            self.iteration, self.end_iteration = it, 100
            self.evaluation_result_list = [("valid_0", "binary_logloss", score, False)]

    import lightgbm as lgb
    import pytest
    for it, score in enumerate([.1, .2, .3, .4, .5, .6, .7]):  # worsening throughout
        if it < 7 - 1:
            cb(Env(it, score))
    with pytest.raises(lgb.callback.EarlyStopException) as stop:
        cb(Env(7, .8))
    assert stop.value.best_iteration == 4  # the first iteration at the floor, not iteration 0


def _dry_run(*args):
    import subprocess
    from pathlib import Path
    out = subprocess.run(["make", "-n", *args], cwd=Path(__file__).resolve().parents[1], capture_output=True,
                         text=True, check=True).stdout
    import re
    return dict(re.findall(r"--(early-stopping-metric|min-boost-rounds) (\S+)", out))


def test_autocollie_route_screens_and_the_nightly_suite_stop_the_same_way():
    want = {"early-stopping-metric": "binary_logloss", "min-boost-rounds": "100"}
    assert _dry_run("experiment", "EXP_ROUTE=filetypes/ruby") == want  # autocollie screens: `make experiment`
    assert _dry_run("azoth-specialists") == want                       # the nightly's specialist suite


def test_the_general_route_keeps_the_historical_setting():
    assert _dry_run("experiment") == {"early-stopping-metric": "average_precision", "min-boost-rounds": "0"}
