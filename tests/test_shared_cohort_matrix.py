"""A nightly extracts its pinned cohort once: production gets every row, each fold gets
exactly the rows a fold run would have extracted, with the evaluation identity it
would have computed, and no second extraction."""
import hashlib

import numpy as np
import scipy.sparse as sp

from collimator import cache_identity, data, experiment, features


def _sha(i: int) -> str:
    """A digest whose split bytes put rows in train/dev and in both folds."""
    body = hashlib.sha256(str(i).encode()).hexdigest()[:60]
    return f"{body}{(i * 7) % 256:02x}{255 - (i % 64):02x}"


def _corpus(n_train=40, n_test=12):
    def sample(i, is_test):
        return experiment.ExperimentSample(row_id=1000 + i, label=i % 3 == 0, is_test=is_test,
                                           group_id=_sha(i), score=0, file_type=f"t{i % 4}")
    train = [sample(i, False) for i in range(n_train)]
    test = [sample(n_train + i, True) for i in range(n_test)]
    return experiment.ExperimentCorpus(train, test)


def _fake_extraction(calls, deleted=()):
    def extract(db, train, test, spec, n_workers, identity):
        calls.append(len(train))
        train = [(rid, label) for rid, label in train if rid not in deleted]
        def matrix(rows):
            return sp.csr_matrix(np.array([[rid % 5, rid % 7, 0, rid % 11] for rid, _ in rows],
                                          dtype=np.float32))
        digests = b"".join(hashlib.sha256(str(rid).encode()).digest() for rid, _ in test)
        identity.update(
            train_row_ids=np.array([rid for rid, _ in train], dtype=np.int64),
            test_row_ids=np.array([rid for rid, _ in test], dtype=np.int64),
            test_digests=digests,
        )
        return (matrix(train), np.array([l for _, l in train], dtype=np.float32),
                matrix(test), np.array([l for _, l in test], dtype=np.float32))
    return extract


class _Spec:
    total_features = 4

    def save(self, path):
        path.write_text("{}")


def _run(tmp_path, monkeypatch, corpus, excluded, calls, deleted=()):
    monkeypatch.setattr(features, "extract_partitioned_from_db", _fake_extraction(calls, deleted))
    monkeypatch.setattr(features, "clamp_workers_to_available_ram", lambda n, **kw: n)
    monkeypatch.setattr(features.FeatureSpec, "load", staticmethod(lambda path: _Spec()))
    file_types = np.array([s.file_type for s in corpus.train_samples])
    monkeypatch.setattr(experiment, "_shared_nightly_corpus",
                        lambda cache_dir, key, db, selection, fold: (corpus, file_types))
    # A first run's cache directory does not exist yet.
    return experiment._shared_nightly_matrix(tmp_path / "cache", "cohort", "key", "db.sqlite", {}, _Spec(), 4, excluded)


def test_production_and_both_folds_come_from_one_extraction(tmp_path, monkeypatch):
    corpus, calls = _corpus(), []
    prod = _run(tmp_path, monkeypatch, corpus, None, calls)
    fold_a = _run(tmp_path, monkeypatch, corpus, 0, calls)
    fold_b = _run(tmp_path, monkeypatch, corpus, 1, calls)
    assert calls == [len(corpus.train_samples)]

    _, X_train, y_train, X_test, y_test, types, test_ids, prefixes, revision = prod
    assert X_train.shape[0] == len(corpus.train_samples) and X_test.shape[0] == len(corpus.test_samples)

    for excluded, result in ((0, fold_a), (1, fold_b)):
        _, Xf, yf, Xft, yft, typesf, idsf, prefixesf, revisionf = result
        keep_train = [data.oof_fold_of(s.group_id) != excluded for s in corpus.train_samples]
        keep_test = [data.oof_fold_of(s.group_id) != excluded for s in corpus.test_samples]
        assert 0 < sum(keep_train) < len(keep_train)
        assert (Xf != X_train[np.flatnonzero(keep_train)]).nnz == 0
        assert (Xft != X_test[np.flatnonzero(keep_test)]).nnz == 0
        assert yf.tolist() == y_train[keep_train].tolist()
        assert typesf.tolist() == types[keep_train].tolist()
        kept_ids = [s.row_id for s, keep in zip(corpus.test_samples, keep_test) if keep]
        assert idsf.tolist() == kept_ids
        # The revision a fold run would have hashed over the rows it extracted.
        expected = cache_identity.evaluation_hasher("db.sqlite")
        expected.update(b"".join(hashlib.sha256(str(rid).encode()).digest() for rid in kept_ids))
        assert revisionf == expected.hexdigest()
        assert len(prefixesf) == len(kept_ids)


def test_rows_extraction_dropped_keep_their_file_types_aligned(tmp_path, monkeypatch):
    corpus, calls = _corpus(), []
    gone = {corpus.train_samples[3].row_id, corpus.train_samples[10].row_id}
    _, X_train, _, _, _, types, _, _, _ = _run(tmp_path, monkeypatch, corpus, None, calls, deleted=gone)
    expected = [s.file_type for s in corpus.train_samples if s.row_id not in gone]
    assert X_train.shape[0] == len(expected) and types.tolist() == expected


def test_the_shared_key_ignores_resource_settings_but_not_feature_settings():
    cfg = features.feature_config_from_env()
    base = {"COLLIMATOR_BIGRAM_MIN_FREQ": "5"}
    same = experiment._shared_matrix_key("c", cfg, base)
    assert experiment._shared_matrix_key("c", cfg, {**base, "COLLIMATOR_MEM_SHARES": "2",
                                                    "COLLIMATOR_ELASTIC_WORKERS": "1"}) == same
    assert experiment._shared_matrix_key("c", cfg, {"COLLIMATOR_BIGRAM_MIN_FREQ": "2"}) != same


def test_fold_rows_go_to_disk_when_a_scratch_directory_is_set(tmp_path, monkeypatch):
    rng = np.random.default_rng(5)
    matrix = sp.random(57, 9, density=0.3, format="csr", dtype=np.float32, random_state=rng)
    keep = np.flatnonzero(rng.random(57) < 0.5)
    monkeypatch.setattr(experiment, "_FOLD_SLICE_ROWS", 7)
    monkeypatch.delenv("COLLIMATOR_MATRIX_DISK_DIR", raising=False)
    in_memory = experiment._fold_rows(matrix, keep)
    monkeypatch.setenv("COLLIMATOR_MATRIX_DISK_DIR", str(tmp_path / "scratch"))
    on_disk = experiment._fold_rows(matrix, keep)
    assert isinstance(on_disk.data, np.memmap) and not isinstance(in_memory.data, np.memmap)
    assert on_disk.shape == in_memory.shape and (on_disk != in_memory).nnz == 0
    assert (on_disk[[3, 0, 5]] != in_memory[[3, 0, 5]]).nnz == 0
    empty = experiment._fold_rows(matrix, np.empty(0, dtype=np.int64))
    assert empty.shape == (0, 9)
