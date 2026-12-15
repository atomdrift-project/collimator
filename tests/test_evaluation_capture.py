"""Evaluation identities describe the versions actually fetched, not later DB state."""

from contextlib import contextmanager
import hashlib
import sqlite3

import numpy as np
import pytest

from collimator import cache_identity, data, experiment, features
from collimator.demo import compress_report, create_demo_db, set_report


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    features.feature_config_from_env.cache_clear()
    path = tmp_path / "demo.db"
    create_demo_db(path, n_benign=40, n_malware=40, seed=7)
    with sqlite3.connect(path) as conn:
        labels = [(rid, int(label == "bad")) for rid, label in
                  conn.execute("SELECT id,label FROM samples ORDER BY id")]
    spec = features.build_vocab_from_db(path, labels[:40], n_workers=1)
    yield path, labels[:40], labels[40:], spec
    features.feature_config_from_env.cache_clear()


@pytest.mark.parametrize("workers", [1, 2])
def test_captured_revision_matches_live_and_survives_cache_reuse(corpus, tmp_path, monkeypatch, workers):
    path, training, evaluation, spec = corpus
    monkeypatch.setattr(features, "_feature_batch_size", lambda _: 17)
    identity = {}
    matrices = features.extract_partitioned_from_db(
        path, training, evaluation, spec, n_workers=workers, identity=identity,
    )
    expected = cache_identity.evaluation_revision(path, [rid for rid, _ in evaluation])
    assert identity["evaluation_revision"] == expected
    assert identity["train_row_ids"].tolist() == [rid for rid, _ in training]
    assert identity["test_row_ids"].tolist() == [rid for rid, _ in evaluation]
    np.testing.assert_array_equal(matrices[3], [label for _, label in evaluation])

    cache = tmp_path / "cache"
    experiment._save_matrix_cache(
        cache, "captured", spec, *matrices, np.array(["go"] * len(training)),
        test_row_ids=identity["test_row_ids"], evaluation_revision=expected,
    )
    with sqlite3.connect(path) as conn:
        set_report(conn, evaluation[0][0], {"risk": 11})
    assert cache_identity.evaluation_revision(path, [rid for rid, _ in evaluation]) != expected
    cached = experiment._load_matrix_cache(cache, "captured")
    assert cached[-1] == expected
    np.testing.assert_array_equal(cached[-2], identity["test_row_ids"])
    np.testing.assert_array_equal(cached[4], matrices[3])

    # Old caches cannot acquire a new identity by rereading today's database.
    archive = cache / "matrix_captured.npz"
    with np.load(archive, allow_pickle=True) as arrays:
        legacy = {key: arrays[key] for key in arrays.files if key != "evaluation_revision"}
    np.savez(archive, **legacy)
    assert experiment._load_matrix_cache(cache, "captured") is None


def test_deleted_and_invalid_rows_keep_ids_labels_and_features_aligned(corpus, monkeypatch):
    path, training, evaluation, spec = corpus
    monkeypatch.setattr(features, "_feature_batch_size", lambda _: 80)
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "5")
    with sqlite3.connect(path) as conn:
        conn.execute("DELETE FROM samples WHERE id IN (?,?)", (training[0][0], evaluation[0][0]))
        set_report(conn, evaluation[1][0], [])
    identity = {}
    X_train, y_train, X_test, y_test = features.extract_partitioned_from_db(
        path, training, evaluation, spec, n_workers=1, identity=identity,
    )
    assert identity["train_row_ids"].tolist() == [rid for rid, _ in training[1:]]
    assert identity["test_row_ids"].tolist() == [rid for rid, _ in evaluation[2:]]
    np.testing.assert_array_equal(y_train, [label for _, label in training[1:]])
    np.testing.assert_array_equal(y_test, [label for _, label in evaluation[2:]])
    assert X_train.shape[0] == len(y_train)
    assert X_test.shape[0] == len(y_test)
    assert identity["evaluation_revision"] == cache_identity.evaluation_revision(
        path, identity["test_row_ids"].tolist(), y_test,
    )


def test_postgres_captures_report_and_version_in_one_snapshot(monkeypatch):
    queries = []
    detail = compress_report({"risk": 5})
    digest = hashlib.sha256(detail).digest()

    class Cursor:
        def __init__(self):
            self.rows = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, query, params):
            queries.append(query)
            assert params == [[1]]
            if "v.detail IS NOT NULL" in query:  # the reports themselves
                self.rows = [(1, b"\x01" * 32, "pe", 10, detail, "123", digest)]

        def __iter__(self):
            return iter(self.rows)

    class Connection:
        def cursor(self):
            return Cursor()

    snapshots = []

    @contextmanager
    def connect(*args, repeatable_read=False, **kwargs):
        snapshots.append(repeatable_read)
        yield Connection()

    monkeypatch.setattr(data, "_connect", connect)
    result = data.fetch_cleave_results("postgres://test", [1], evaluation_labels={1: 0})
    assert snapshots == [True]  # reports, members and versions read in one snapshot
    assert "xmin::text" in queries[0] and "v.digest" in queries[0]
    assert result[1]["evaluation_digest"] == cache_identity.evaluation_row_digest(
        [1, "123", digest.hex(), "good", {k: v for k, v in result[1].items() if k != "evaluation_digest"}])
    assert result[1]["score"] == 5


def test_row_digests_identify_exactly_which_evaluation_rows_changed(corpus, tmp_path, monkeypatch):
    path, training, evaluation, spec = corpus
    monkeypatch.setattr(features, "_feature_batch_size", lambda _: 17)
    first, second = {}, {}
    matrices = features.extract_partitioned_from_db(path, training, evaluation, spec, n_workers=1, identity=first)
    assert len(first["test_row_digests"]) == len(first["test_row_ids"]) == len(evaluation)
    assert first["test_row_digests"].dtype == np.dtype("<u8")
    with sqlite3.connect(path) as conn:
        set_report(conn, evaluation[0][0], {"risk": 11})
    features.extract_partitioned_from_db(path, training, evaluation, spec, n_workers=1, identity=second)
    changed = np.flatnonzero(first["test_row_digests"] != second["test_row_digests"])
    assert changed.tolist() == [0] and first["evaluation_revision"] != second["evaluation_revision"]

    # The digests survive the matrix cache, and a cache written before they existed has none.
    cache = tmp_path / "cache"
    experiment._save_matrix_cache(
        cache, "d", spec, *matrices, np.array(["go"] * len(training)),
        test_row_ids=first["test_row_ids"], evaluation_revision="r", test_row_digests=first["test_row_digests"])
    np.testing.assert_array_equal(experiment._load_test_row_digests(cache, "d"), first["test_row_digests"])
    experiment._save_matrix_cache(
        cache, "legacy", spec, *matrices, np.array(["go"] * len(training)),
        test_row_ids=first["test_row_ids"], evaluation_revision="r")
    assert experiment._load_test_row_digests(cache, "legacy") is None
    assert experiment._load_test_row_digests(cache, "missing") is None


def test_run_json_digests_round_trip_and_refuse_a_misaligned_array():
    digests = np.array([1, 2**63, 2**64 - 1], dtype="<u8")
    packed = experiment._digests_for_json(digests, 3)
    import base64
    np.testing.assert_array_equal(np.frombuffer(base64.b64decode(packed), dtype="<u8"), digests)
    assert experiment._digests_for_json(digests, 2) == ""
    assert experiment._digests_for_json(None, 3) == ""
    assert features.evaluation_digest_prefixes(bytes(range(32)) * 2, 2).tolist() == [
        int.from_bytes(bytes(range(8)), "little")] * 2
    with pytest.raises(ValueError, match="disagree"):
        features.evaluation_digest_prefixes(b"\x00" * 31, 1)



@pytest.mark.skipif(__import__("collimator.rust_extract").rust_extract.binary() is None,
                    reason="collimator-extract-rows is not built (make rust)")
def test_capture_takes_scan_extracted_training_rows(tmp_path, monkeypatch):
    """Training rows come back extracted by scan, evaluation rows decoded: both are kept, as Python keeps them."""
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    monkeypatch.setattr(features, "MIN_PATH_FREQ", 1)  # scan refuses a spec without presence paths
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    features.feature_config_from_env.cache_clear()
    monkeypatch.setattr(features, "_feature_batch_size", lambda _: 7)
    try:
        path, ids, by_id = _corpus(tmp_path)
        labels = [(rid, by_id[rid]) for rid in ids]
        training, evaluation = labels[::2], labels[1::2]
        spec = features.build_vocab_from_db(path, training, n_workers=1)
        spec.bind_metric_contract()
        native_rows = []
        real = features._stream_native_rows

        def counted(*args, **kwargs):
            for row, item in real(*args, **kwargs):
                native_rows.append(features.NATIVE_FEATURES in item)
                yield row, item

        monkeypatch.setattr(features, "_stream_native_rows", counted)
        outputs = {}
        for mode in ("0", "1"):
            monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", mode)
            identity = {}
            matrices = features.extract_partitioned_from_db(path, training, evaluation, spec, n_workers=1,
                                                            identity=identity)
            outputs[mode] = (matrices, identity)
        features._close_rust_extractors()
        assert any(native_rows) and not all(native_rows)  # training read by scan, evaluation decoded
        (python, python_identity), (native, native_identity) = outputs["0"], outputs["1"]
        for a, b in zip(python, native, strict=True):
            a, b = (x.toarray() if hasattr(x, "toarray") else np.asarray(x) for x in (a, b))
            np.testing.assert_allclose(a, b, rtol=1e-6)
        for key in ("train_row_ids", "test_row_ids", "test_row_digests"):
            np.testing.assert_array_equal(python_identity[key], native_identity[key])
        assert python_identity["evaluation_revision"] == native_identity["evaluation_revision"]
    finally:
        features.feature_config_from_env.cache_clear()
