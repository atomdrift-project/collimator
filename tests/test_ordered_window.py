"""Ordered extraction hands rows back in order without letting one slow batch idle the pool."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from collimator import features

_lock = threading.Lock()
_active = 0
_peak = 0


def _work(args):
    index, seconds = args
    global _active, _peak
    with _lock:
        _active += 1
        _peak = max(_peak, _active)
    time.sleep(seconds)
    with _lock:
        _active -= 1
    return index


def _run(tasks, budget, workers=8):
    global _active, _peak
    _active = _peak = 0
    with ThreadPoolExecutor(workers) as pool:
        started = time.monotonic()
        out = list(features._bounded_ordered_dynamic_iter(pool, _work, iter(tasks), lambda: budget))
        return out, time.monotonic() - started, _peak


def test_results_come_back_in_submission_order_whatever_finishes_first():
    tasks = [(i, 0.30 if i == 0 else 0.01) for i in range(40)]
    out, _, _ = _run(tasks, budget=4)
    assert out == list(range(40))


def test_one_slow_head_batch_does_not_idle_the_other_workers():
    # One slow task followed by 300 quick ones, 4 running at a time. Counting finished tasks
    # against the budget (the old behaviour) stalls behind the slow head and only then works
    # through the rest: ~1.0 + 0.75 = 1.76 s. Overlapping them with it: ~1.0 s.
    tasks = [(0, 1.0)] + [(i, 0.01) for i in range(1, 301)]
    out, elapsed, peak = _run(tasks, budget=4)
    assert out == list(range(301))
    assert peak <= 4
    assert elapsed < 1.35, elapsed


def test_waiting_results_are_bounded_by_what_they_hold(monkeypatch):
    """A long stall behind the head must not buffer an unbounded number of results."""
    monkeypatch.setattr(features, "_REORDER_WEIGHT", 50)

    def sized(args):
        index, seconds = args
        time.sleep(seconds)
        return [index] * 10                       # weight 10 each

    submitted = []
    def source():
        for i in range(200):
            submitted.append(i)
            yield (i, 0.5 if i == 0 else 0.0)

    with ThreadPoolExecutor(8) as pool:
        stream = features._bounded_ordered_dynamic_iter(pool, sized, source(), lambda: 4)
        first = next(stream)                      # the slow head arrives after ~0.5 s
        assert first == [0] * 10
        assert len(submitted) < 40, len(submitted)  # held back near weight 50, not all 200 queued
        rest = list(stream)
    assert [r[0] for r in rest] == list(range(1, 200))


def test_result_weight_counts_lists_sparse_matrices_and_arrays():
    import numpy as np
    import scipy.sparse as sp
    matrix = sp.csr_matrix(np.eye(5, dtype=np.float32))
    assert features._result_weight(([1, 2, 3], [4], matrix, np.zeros(7))) == 3 + 1 + 5 + 7
    assert features._result_weight("opaque") == 1


def test_running_tasks_never_exceed_the_budget():
    tasks = [(i, 0.03) for i in range(60)]
    _, _, peak = _run(tasks, budget=3, workers=8)
    assert peak <= 3


def test_a_zero_budget_still_runs_one_task_at_a_time_and_finishes():
    tasks = [(i, 0.005) for i in range(15)]
    out, _, peak = _run(tasks, budget=0)
    assert out == list(range(15)) and peak == 1


def test_budget_changes_take_effect_and_empty_input_finishes():
    with ThreadPoolExecutor(2) as pool:
        assert list(features._bounded_ordered_dynamic_iter(pool, _work, iter([]), lambda: 5)) == []
    values = iter([1, 1, 4, 4, 4, 4])
    features._WORKER_BUDGET_REFRESH_SECONDS  # exists
    with ThreadPoolExecutor(6) as pool:
        out = list(features._bounded_ordered_dynamic_iter(pool, _work, iter([(i, 0.005) for i in range(30)]),
                                                          lambda: next(values, 4)))
    assert out == list(range(30))


def test_an_exception_in_a_task_surfaces_in_order():
    def boom(args):
        if args == 3:
            raise ValueError("bad batch")
        return args
    with ThreadPoolExecutor(4) as pool:
        got = []
        try:
            for value in features._bounded_ordered_dynamic_iter(pool, boom, iter(range(10)), lambda: 4):
                got.append(value)
        except ValueError as exc:
            assert "bad batch" in str(exc)
        else:
            raise AssertionError("expected the failure to propagate")
    assert got == [0, 1, 2]
