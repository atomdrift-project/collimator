"""Calibration bounds live reports and IPC while preserving every feature."""
import pickle
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest
import scipy.sparse as sp

from collimator import data, features


def test_compact_worker_preserves_features_labels_and_fetch_bound(monkeypatch):
    report = {"v": 4, "fs": [{"type": "pe", "ts": [
        {"i": "objectives/evasion/process", "l": 5, "c": 0.9},
    ]}]}
    spec = features.build_vocab([report] * 35)
    ids = [(rid, rid % 2) for rid in range(141, 0, -1)]
    item = {"cleave_result": report}
    fetches = []

    def fetch(_db, row_ids):
        fetches.append(row_ids)
        return {rid: item for rid in row_ids}

    monkeypatch.setattr(data, "fetch_cleave_results", fetch)
    expected = features._extract_batch_worker((0, [(item, y) for _, y in ids], spec))
    row, column, values, labels = expected
    expected_matrix = sp.csr_matrix(
        (np.asarray(values, dtype=np.float32), (row, column)),
        shape=(len(ids), spec.total_features),
    )
    matrix, actual_labels, kept = features._extract_labeled_db_csr_worker(("unused", ids, spec))
    np.testing.assert_array_equal(kept, [rid for rid, _ in ids])
    assert list(map(len, fetches)) == [64, 64, 13]
    assert [rid for batch in fetches for rid in batch] == [rid for rid, _ in ids]
    np.testing.assert_array_equal(matrix.indptr, expected_matrix.indptr)
    np.testing.assert_array_equal(matrix.indices, expected_matrix.indices)
    np.testing.assert_array_equal(matrix.data, expected_matrix.data)
    np.testing.assert_array_equal(actual_labels, labels)
    assert matrix.dtype == np.float32
    assert matrix.nnz > 0


def test_rows_deleted_mid_run_are_skipped_and_reported_in_order(monkeypatch):
    """A caller learns exactly which rows survived, so it can realign its own row table."""
    report = {"v": 4, "fs": [{"type": "pe", "ts": [
        {"i": "objectives/evasion/process", "l": 5, "c": 0.9},
    ]}]}
    spec = features.build_vocab([report] * 35)
    ids = [(rid, rid % 2) for rid in range(1, 201)]
    deleted = {3, 70, 71, 200}
    item = {"cleave_result": report}
    monkeypatch.setattr(data, "fetch_cleave_results",
                        lambda _db, row_ids: {rid: item for rid in row_ids if rid not in deleted})
    monkeypatch.setattr(features, "resolve_worker_count", lambda _n: 1)
    kept_ids = []
    blocks = list(features.extract_labeled_from_db_batches("unused", ids, spec, n_workers=1,
                                                           batch_size=100, kept_ids=kept_ids))
    kept = np.concatenate(kept_ids)
    np.testing.assert_array_equal(kept, [rid for rid, _ in ids if rid not in deleted])
    assert sum(m.shape[0] for m, _ in blocks) == len(kept) == 196
    np.testing.assert_array_equal(np.concatenate([y for _, y in blocks]), kept % 2)


def test_compact_worker_sends_arrays_and_releases_watchdog_on_failure(monkeypatch):
    timers = []
    monkeypatch.setenv("COLLIMATOR_EXTRACTION_STALL_SECONDS", "120")
    monkeypatch.setattr(features.faulthandler, "dump_traceback_later", lambda *a, **kw: timers.append("start"))
    monkeypatch.setattr(features.faulthandler, "cancel_dump_traceback_later", lambda: timers.append("stop"))
    spec = SimpleNamespace(total_features=2000)
    monkeypatch.setattr(features, "_context", lambda _spec: None)

    def worker(args, **kwargs):
        return ([0] * 2000, list(range(2000)), [0.5] * 2000, [1])

    monkeypatch.setattr(features, "_extract_labeled_db_batch_worker", worker)
    result = features._extract_labeled_db_csr_worker(("unused", [(3, 1)], spec))
    assert sp.isspmatrix_csr(result[0])
    assert len(pickle.dumps(result)) < len(pickle.dumps(worker(None))) * 0.7
    assert timers == ["start", "stop"]

    def failing(_args, **kwargs):
        raise ValueError("missing row")

    monkeypatch.setattr(features, "_extract_labeled_db_batch_worker", failing)
    with pytest.raises(ValueError, match="missing row"):
        features._extract_labeled_db_csr_worker(("unused", [(3, 1)], spec))
    assert timers == ["start", "stop", "start", "stop"]


def _dying_pool_setup(monkeypatch, die_on_pools):
    """Ten rows in batches of two; the first `die_on_pools` pools lose a worker at batch 2."""
    pools = []

    @contextmanager
    def pool(_workers, _spec):
        pools.append(object())
        yield pools[-1]

    def ordered(current, fn, tasks, _budget, describe=None):
        for position, task in enumerate(tasks):
            if len(pools) <= die_on_pools and position == 2:
                raise BrokenProcessPool("a child process terminated abruptly")
            yield fn(task)

    def worker(task):
        _db, batch, _spec = task
        matrix = sp.csr_matrix(np.array([[rid] for rid, _ in batch], dtype=np.float32))
        return matrix, np.array([y for _, y in batch]), np.array([rid for rid, _ in batch])

    monkeypatch.setattr(features, "resolve_worker_count", lambda _n: 4)
    monkeypatch.setattr(features, "_extract_pool", pool)
    monkeypatch.setattr(features, "_bounded_ordered_dynamic_iter", ordered)
    monkeypatch.setattr(features, "_extract_labeled_db_csr_worker", worker)
    monkeypatch.setattr(features, "_extraction_budget", lambda _n: 1)
    return pools


def test_a_worker_that_dies_restarts_the_pool_where_the_stream_stopped(monkeypatch):
    pools = _dying_pool_setup(monkeypatch, die_on_pools=2)
    ids = [(rid, rid % 2) for rid in range(10)]
    kept = []
    batches = list(features.extract_labeled_from_db_batches(
        "unused", ids, SimpleNamespace(), n_workers=4, batch_size=2, kept_ids=kept))
    assert len(pools) == 3
    assert [int(v) for matrix, _ in batches for v in matrix.toarray().ravel()] == list(range(10))
    assert [int(rid) for chunk in kept for rid in chunk] == list(range(10))
    assert np.concatenate([labels for _, labels in batches]).tolist() == [rid % 2 for rid in range(10)]


def test_a_pool_that_keeps_dying_fails_once_its_restarts_are_spent(monkeypatch):
    pools = _dying_pool_setup(monkeypatch, die_on_pools=99)
    monkeypatch.setattr(features, "_EXTRACT_POOL_RESTARTS", 1)
    with pytest.raises(BrokenProcessPool):
        list(features.extract_labeled_from_db_batches(
            "unused", [(rid, 0) for rid in range(10)], SimpleNamespace(), n_workers=4, batch_size=2))
    assert len(pools) == 2


def test_the_stall_watchdog_is_off_unless_asked_for(monkeypatch):
    """Its stack dump from a second thread crashed workers in libpython."""
    monkeypatch.delenv("COLLIMATOR_EXTRACTION_STALL_SECONDS", raising=False)
    timers = []
    monkeypatch.setattr(features.faulthandler, "dump_traceback_later", lambda *a, **kw: timers.append("start"))
    monkeypatch.setattr(features, "_context", lambda _spec: None)
    monkeypatch.setattr(features, "_extract_labeled_db_batch_worker",
                        lambda args, **kwargs: ([0], [0], [0.5], [1]))
    features._extract_labeled_db_csr_worker(("unused", [(3, 1)], SimpleNamespace(total_features=2)))
    assert timers == []


def test_extraction_workers_raise_their_own_oom_score(tmp_path, monkeypatch):
    """The kernel should pick a worker, not dbus or the user manager, when memory runs out."""
    adj = tmp_path / "oom_score_adj"
    monkeypatch.delenv("COLLIMATOR_WORKER_OOM_SCORE_ADJ", raising=False)
    adj.write_text("0\n")
    assert features._prefer_worker_for_oom_kill(str(adj)) == 300
    assert adj.read_text() == "300"
    adj.write_text("500\n")  # never lowered: an unprivileged process could not anyway
    assert features._prefer_worker_for_oom_kill(str(adj)) == 500
    assert adj.read_text() == "500\n"
    monkeypatch.setenv("COLLIMATOR_WORKER_OOM_SCORE_ADJ", "off")
    adj.write_text("0\n")
    assert features._prefer_worker_for_oom_kill(str(adj)) is None and adj.read_text() == "0\n"
    monkeypatch.setenv("COLLIMATOR_WORKER_OOM_SCORE_ADJ", "2000")  # clamped to the kernel's range
    assert features._prefer_worker_for_oom_kill(str(adj)) == 1000
    monkeypatch.setenv("COLLIMATOR_WORKER_OOM_SCORE_ADJ", "300")
    assert features._prefer_worker_for_oom_kill(str(tmp_path / "missing")) is None


def test_the_worker_initializer_chains_after_raising_the_oom_score(monkeypatch):
    calls = []
    monkeypatch.setattr(features, "_prefer_worker_for_oom_kill", lambda *a: calls.append("oom"))
    features._init_worker_oom(lambda *a: calls.append(("init", a)), (1, 2))
    features._init_worker_oom(None, ())
    assert calls == ["oom", ("init", (1, 2)), "oom"]


def test_scoring_pool_is_a_ceiling_that_each_stage_shares_and_then_inherits(tmp_path, monkeypatch):
    """Stage 6 beside stage 3 takes half of the ceiling, then all of it once the share is released."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    shares = tmp_path / "memory-shares"
    shares.write_text("2")
    monkeypatch.setenv("COLLIMATOR_FIT_RESOURCE_DIR", str(tmp_path))
    monkeypatch.setenv("COLLIMATOR_SPLIT_WORKERS_BY_SHARES", "1")
    monkeypatch.setattr(features, "clamp_workers_to_available_ram", lambda n, **kwargs: n)
    monkeypatch.setattr(features, "_WORKER_BUDGET_REFRESH_SECONDS", 0.05)
    lock, running, seen = threading.Lock(), [0], []

    def task(index):
        with lock:
            running[0] += 1
            seen.append((time.monotonic(), running[0]))
        time.sleep(0.04)
        with lock:
            running[0] -= 1
        return index

    release_at = time.monotonic() + 0.5
    threading.Timer(0.5, lambda: shares.write_text("1")).start()
    with ThreadPoolExecutor(8) as pool:
        done = list(features._memory_budgeted_unordered_iter(pool, task, iter(range(150)), n_workers=8))
    assert sorted(done) == list(range(150))
    before = max(n for t, n in seen if t < release_at)
    after = max(n for t, n in seen if t > release_at + 0.3)
    assert before <= 4 and after > 4


def test_the_share_split_is_off_unless_asked_for(tmp_path, monkeypatch):
    """Training chains keep their existing behaviour: only the scoring stage opts in."""
    from concurrent.futures import ThreadPoolExecutor

    (tmp_path / "memory-shares").write_text("2")
    monkeypatch.setenv("COLLIMATOR_FIT_RESOURCE_DIR", str(tmp_path))
    monkeypatch.delenv("COLLIMATOR_SPLIT_WORKERS_BY_SHARES", raising=False)
    monkeypatch.setattr(features, "clamp_workers_to_available_ram", lambda n, **kwargs: n)
    limits = []
    real = features._bounded_unordered_iter
    monkeypatch.setattr(features, "_bounded_unordered_iter",
                        lambda pool, fn, it, *, max_inflight: (limits.append(max_inflight(0, pool)), iter(()))[1])
    with ThreadPoolExecutor(2) as pool:
        list(features._memory_budgeted_unordered_iter(pool, abs, iter([1]), n_workers=8))
    assert limits == [8]
    assert real is not None


def test_worker_gc_threshold_is_raised_for_workers_and_can_be_left_alone(monkeypatch):
    import gc

    original = gc.get_threshold()
    try:
        monkeypatch.delenv("COLLIMATOR_WORKER_GC_THRESHOLD", raising=False)
        assert features._tune_worker_gc() == features._WORKER_GC_THRESHOLD
        assert gc.get_threshold() == (features._WORKER_GC_THRESHOLD, *original[1:])
        gc.set_threshold(*original)
        for off in ("0", "off", ""):
            monkeypatch.setenv("COLLIMATOR_WORKER_GC_THRESHOLD", off)
            assert features._tune_worker_gc() is None
            assert gc.get_threshold() == original
        monkeypatch.setenv("COLLIMATOR_WORKER_GC_THRESHOLD", "12345")
        assert features._tune_worker_gc() == 12345 and gc.get_threshold()[0] == 12345
        monkeypatch.setenv("COLLIMATOR_WORKER_GC_THRESHOLD", "-1")
        with pytest.raises(ValueError):
            features._tune_worker_gc()
    finally:
        gc.set_threshold(*original)


def test_pool_initializer_tunes_gc_before_chaining(monkeypatch):
    calls = []
    monkeypatch.setattr(features, "_prefer_worker_for_oom_kill", lambda: calls.append("oom"))
    monkeypatch.setattr(features, "_tune_worker_gc", lambda: calls.append("gc"))
    features._init_worker_oom(lambda *a: calls.append(("init", a)), (1, 2))
    assert calls == ["oom", "gc", ("init", (1, 2))]
