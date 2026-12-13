"""The lean copy of a fit's rows must be what the two-copy path handed LightGBM."""
import numpy as np
import pytest
import scipy.sparse as sp

from collimator import keywords, train


def _matrix(rng, rows=600, noise=40):
    y = rng.integers(0, 2, rows)
    signal = np.column_stack([y, 1 - y, rng.integers(0, 2, rows) * y])
    dense = np.column_stack([rng.random(rows), signal, rng.random((rows, noise)) < .2]).astype(np.float32)
    names = ["base"] + [f"ruleword:s{i}" for i in range(3)] + [f"ruleword:n{i}" for i in range(noise)]
    return sp.csr_matrix(dense), y, names


def _same(a, b):
    assert a.shape == b.shape
    for field in ("data", "indices", "indptr"):
        assert np.array_equal(getattr(a, field), getattr(b, field)), field


@pytest.fixture
def selecting(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_KEYWORD_SELECTION", "balanced_mi")
    monkeypatch.setenv("COLLIMATOR_KEYWORD_VOCAB_MAX", "4")
    monkeypatch.setattr(train, "_FIT_ROWS_CHUNK", 37)


def test_lean_rows_equal_select_for_fit(selecting):
    rng = np.random.default_rng(1)
    X, y, names = _matrix(rng)
    rows = rng.permutation(X.shape[0])[:450]
    keep, stats = train._keyword_columns(X, rows, y[rows], names)
    expected, expected_stats = keywords.select_for_fit(X[rows], y[rows], names)
    assert stats == expected_stats and stats["ruleword"]["selected"] == 4
    _same(train._fit_rows(X, rows, keep), expected)


def test_lean_rows_without_selection_are_the_stored_rows(monkeypatch):
    monkeypatch.setattr(train, "_FIT_ROWS_CHUNK", 37)
    rng = np.random.default_rng(2)
    X, y, names = _matrix(rng)
    rows = rng.permutation(X.shape[0])[:450]
    assert train._keyword_columns(X, rows, y[rows], names) == (None, {})
    _same(train._fit_rows(X, rows), X[rows])


def test_lean_rows_canonicalize_like_the_masked_copy(selecting):
    # Stored zeros, duplicates and unsorted columns: tocsr() + eliminate_zeros() removes them.
    data = np.array([1, 0, 2, 3, 4, 5, 0, 7], dtype=np.float32)
    indices = np.array([3, 1, 0, 0, 2, 2, 0, 1])
    X = sp.csr_matrix((data, indices, np.array([0, 3, 6, 6, 8])), shape=(4, 4))
    keep = np.array([True, True, False, True])
    rows = np.array([3, 1, 0, 2])
    expected = X[rows].multiply(keep).tocsr()
    expected.eliminate_zeros()
    _same(train._fit_rows(X, rows, keep), expected)


def test_lean_training_matches_the_two_copy_path(selecting, monkeypatch):
    rng = np.random.default_rng(3)
    X, y, names = _matrix(rng, rows=900)
    config = train.TrainConfig(learner="azoth", device="cpu", n_folds=0, n_estimators=12, num_leaves=6,
                               min_child_samples=5, min_child_weight=0, seed=7, holdout_fraction=.2,
                               hard_negative_fraction=.3, hard_negative_weight=5.0, num_threads=1)
    gathered = []
    original = train._fit_rows
    monkeypatch.setattr(train, "_fit_rows", lambda *args: gathered.append(1) or original(*args))
    lean = train.train(X, y, config, feature_names=names)
    assert gathered
    monkeypatch.setattr(train, "_BUILTIN_SELECT_FOR_FIT", None)  # as if a research hook were installed
    del gathered[:]
    plain = train.train(X, y, config, feature_names=names)
    assert not gathered
    assert lean.model.booster_.model_to_string() == plain.model.booster_.model_to_string()
    assert lean.keyword_selection == plain.keyword_selection
    assert lean.metrics == plain.metrics
    assert np.array_equal(lean.feature_means, plain.feature_means)
    assert np.array_equal(lean.feature_stds, plain.feature_stds)
