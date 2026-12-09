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


@pytest.mark.parametrize("limit", ["1", "3", "1000000"])
def test_metadata_batch_streams_identically_across_file_limits(corpus, monkeypatch, limit):
    path, labels, spec = corpus
    meta = [(rid, f"{rid:064x}", "", 0, label, f"{rid:064x}") for rid, label in labels]
    random.Random(7).shuffle(meta)
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "1000000")
    expected = features._extract_labeled_metadata_db_batch_worker((path, meta, spec))
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", limit)
    got = features._extract_labeled_metadata_db_batch_worker((path, meta, spec))
    assert got[:5] == expected[:5]
    assert got[5]["rows"] == len(meta)
    # Repeated IDs fall back to one lookup and still align metadata with features.
    dup = meta[:5] + meta[1:3]
    got_dup = features._extract_labeled_metadata_db_batch_worker((path, dup, spec))
    assert len(got_dup[0]) == len(got_dup[4]) == len(dup)


def test_multi_spec_batch_streams_in_bounded_chunks_and_matches_whole_batch(corpus, tmp_path, monkeypatch):
    path, labels, spec = corpus
    meta = [(rid, f"{rid:064x}", "", 0, label, f"{rid:064x}") for rid, label in labels[:20]]
    random.Random(9).shuffle(meta)
    spec_a_path = tmp_path / "a.json"
    spec_b_path = tmp_path / "b.json"
    spec.save(spec_a_path)
    spec.save(spec_b_path)
    jobs = (
        ("route_a", str(spec_a_path), spec.total_features),
        ("route_b", str(spec_b_path), spec.total_features, (("COLLIMATOR_TRAIT_PATH_DEPTH", "2"),)),
    )

    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "1000000")
    whole_meta, whole_results, _ = features._extract_multi_spec_db_batch_worker((path, meta, jobs))

    chunk_count = 0
    real_iter = data.iter_cleave_result_batches

    def counting_iter(*args, **kwargs):
        nonlocal chunk_count
        for chunk in real_iter(*args, **kwargs):
            chunk_count += 1
            yield chunk

    monkeypatch.setattr(data, "iter_cleave_result_batches", counting_iter)
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "1")
    streamed_meta, streamed_results, stats = features._extract_multi_spec_db_batch_worker((path, meta, jobs))

    assert chunk_count >= len(meta)
    assert streamed_meta == whole_meta
    assert [r[:5] for r in streamed_results] == [r[:5] for r in whole_results]
    assert stats["rows"] == len(meta)

    # Vanished rows are tolerated when few, and raise on mass loss.
    ghost = (10_000_000, "0" * 64, "", 0, 1, "0" * 64)
    kept_ghost, _, _ = features._extract_multi_spec_db_batch_worker((path, meta + [ghost], jobs))
    assert kept_ghost == whole_meta
    with pytest.raises(ValueError, match="missing cleave_result rows"):
        features._extract_multi_spec_db_batch_worker(
            (path, [(10_000_000 + i, "0" * 64, "", 0, 1, "0" * 64) for i in range(10)] + meta[:2], jobs),
        )


def test_iter_cleave_result_batches_releases_connection_between_chunks(corpus, monkeypatch):
    path, labels, _spec = corpus
    ids = [rid for rid, _ in labels[:12]]
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "1")
    open_conns = 0
    real_connect = data._connect
    from contextlib import contextmanager

    @contextmanager
    def tracking_connect(*args, **kwargs):
        nonlocal open_conns
        open_conns += 1
        try:
            with real_connect(*args, **kwargs) as conn:
                yield conn
        finally:
            open_conns -= 1

    monkeypatch.setattr(data, "_connect", tracking_connect)
    held_results = {}
    for group, reports in data.iter_cleave_result_batches(path, ids, ordered=True, release_connection=False):
        assert open_conns == 1
        held_results.update(reports)
    released_results = {}
    chunks = 0
    for group, reports in data.iter_cleave_result_batches(path, ids, ordered=True, release_connection=True):
        assert open_conns == 0, "DB connection must be closed during consumer extraction"
        chunks += 1
        released_results.update(reports)
    assert chunks >= len(ids)
    assert released_results == held_results


def test_multi_spec_csr_worker_and_adaptive_batch_size(corpus, tmp_path):
    path, labels, spec = corpus
    meta = [(rid, f"{rid:064x}", "", 0, label, f"{rid:064x}") for rid, label in labels[:16]]
    spec_path = tmp_path / "spec.json"
    spec.save(spec_path)
    jobs = (("r1", str(spec_path), spec.total_features),)

    ref_meta, ref_results, _ = features._extract_multi_spec_db_batch_worker((path, meta, jobs))
    csr_meta, csr_results, _ = features._extract_multi_spec_db_csr_worker((path, meta, jobs))
    assert csr_meta == ref_meta
    key, matrix, y, _ext_s, _mat_s = csr_results[0]
    assert key == "r1"
    ref_rows, ref_cols, ref_vals, ref_labels = ref_results[0][1:5]
    import scipy.sparse as sp
    expected = sp.csr_matrix(
        (np.asarray(ref_vals, dtype=np.float32),
         (np.asarray(ref_rows, dtype=np.int32), np.asarray(ref_cols, dtype=np.int32))),
        shape=(len(ref_labels), spec.total_features),
    )
    assert (matrix != expected).nnz == 0
    np.testing.assert_array_equal(y, np.asarray(ref_labels, dtype=np.float32))

    # Small units stay at 128 for full parallelism; million-row units scale to 512.
    assert features._multi_spec_batch_size(1_000, 64) == 128
    assert features._multi_spec_batch_size(90_000, 64) == 175
    assert features._multi_spec_batch_size(650_000, 64) == 512
