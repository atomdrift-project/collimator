"""Streaming a batch's reports changes neither the features nor the row order."""
import random
import sqlite3

import numpy as np
import pytest

from collimator import data, features
from collimator.demo import create_demo_db


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    features.feature_config_from_env.cache_clear()
    path = tmp_path / "demo.db"
    create_demo_db(path, n_benign=30, n_malware=30, seed=11)
    with sqlite3.connect(path) as conn:
        labels = [(rid, int(label == "bad")) for rid, label in
                  conn.execute("SELECT id,label FROM samples ORDER BY id")]
    spec = features.build_vocab_from_db(path, labels, n_workers=1)
    yield path, labels, spec
    features.feature_config_from_env.cache_clear()


def _reference_labeled(path, batch, spec):
    """What the worker returned before: fetch the whole batch, then extract."""
    reports = data.fetch_cleave_results(path, [rid for rid, _ in batch])
    return features._extract_batch_worker(
        (0, [(reports[rid], label) for rid, label in batch if rid in reports], spec))


def _reference_partitioned(path, batch, spec):
    reports = data.fetch_cleave_results(path, [rid for rid, _l, _t in batch])
    return features._extract_partitioned_batch_worker(
        (0, 0, [(reports[rid], label, test) for rid, label, test in batch if rid in reports], spec))


@pytest.mark.parametrize("limit", ["1", "3", "1000000"])
def test_labeled_batch_is_identical_in_the_callers_order(corpus, monkeypatch, limit):
    path, labels, spec = corpus
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", limit)
    batch = labels[:]
    random.Random(3).shuffle(batch)        # not ascending: output rows must follow this order
    got = features._extract_labeled_db_batch_worker((0, path, batch, spec))
    assert got == _reference_labeled(path, batch, spec)
    assert got[3] == [label for _, label in batch]


@pytest.mark.parametrize("limit", ["1", "1000000"])
def test_partitioned_batch_is_identical_with_and_without_capture(corpus, monkeypatch, limit):
    path, labels, spec = corpus
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", limit)
    batch = [(rid, label, i % 4 == 0) for i, (rid, label) in enumerate(labels)]
    expected = _reference_partitioned(path, batch, spec)
    assert features._extract_partitioned_db_batch_worker((0, 0, path, batch, spec)) == expected
    matrices, (train_ids, test_ids, digests) = features._extract_partitioned_db_batch_worker(
        (0, 0, path, batch, spec, True))
    assert matrices == expected
    assert train_ids == [rid for rid, _l, test in batch if not test]
    assert test_ids == [rid for rid, _l, test in batch if test]
    reference = data.fetch_cleave_results(
        path, [rid for rid, _l, _t in batch],
        evaluation_labels={rid: label for rid, label, test in batch if test})
    assert digests == b"".join(reference[rid]["evaluation_digest"] for rid in test_ids)
    assert digests, "the fixture must capture at least one evaluation digest"


def test_vanished_rows_are_skipped_but_mass_loss_still_fails(corpus, monkeypatch):
    path, labels, spec = corpus
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "2")
    ghost = [(10_000_000, 1)]
    batch = labels[:30] + ghost + labels[30:]
    got = features._extract_labeled_db_batch_worker((0, path, batch, spec))
    assert got[3] == [label for _, label in labels]        # the ghost contributes nothing
    with pytest.raises(ValueError, match="missing cleave_result rows"):
        features._extract_labeled_db_batch_worker(
            (0, path, [(10_000_000 + i, 1) for i in range(20)] + labels[:5], spec))


def test_a_batch_that_repeats_an_id_still_serves_every_repeat(corpus):
    path, labels, spec = corpus
    batch = labels[:5] + labels[2:4]
    assert features._extract_labeled_db_batch_worker((0, path, batch, spec)) == \
        _reference_labeled(path, batch, spec)


def test_partitioned_extraction_end_to_end_matches_the_whole_batch_fetch(corpus, monkeypatch):
    path, labels, spec = corpus
    monkeypatch.setattr(features, "_feature_batch_size", lambda _: 11)
    train, test = labels[:40], labels[40:]
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "1")
    streamed = features.extract_partitioned_from_db(path, train, test, spec, n_workers=1)
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "1000000")
    whole = features.extract_partitioned_from_db(path, train, test, spec, n_workers=1)
    for a, b in zip(streamed, whole):
        if hasattr(a, "toarray"):
            assert (a != b).nnz == 0
        else:
            np.testing.assert_array_equal(a, b)
