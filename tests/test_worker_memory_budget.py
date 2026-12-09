"""Worker admission follows changing memory without losing queued work."""

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, Timer

import pytest

from collimator import features


@pytest.fixture
def budget_env(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_MEM_AWARE_WORKERS", "1")
    monkeypatch.setenv("COLLIMATOR_MEM_RESERVE_GB", "48")
    monkeypatch.setenv("COLLIMATOR_MEM_PER_WORKER_GB", "2")
    monkeypatch.setenv("COLLIMATOR_MEM_SHARES", "1")


class ManualPool:
    def __init__(self):
        self.submitted = []

    def submit(self, fn, item):
        future = Future()
        self.submitted.append((future, fn, item))
        return future

    def complete_one(self, pending):
        for future, fn, item in self.submitted:
            if future in pending:
                future.set_result(fn(item))
                return {future}, pending - {future}
        raise AssertionError("no pending task")


def test_workers_reclaim_finished_chain_share(tmp_path, monkeypatch, budget_env):
    monkeypatch.setenv('COLLIMATOR_MEM_SHARES', '2')
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setattr(features, 'ram_headroom_gb', lambda reserve: 8.0)
    policy = tmp_path / 'memory-shares'
    policy.write_text('2\n')
    assert features.clamp_workers_to_available_ram(8) == 2
    policy.write_text('1\n')
    assert features.clamp_workers_to_available_ram(8) == 4


@pytest.mark.parametrize("recovery", [True, False])
def test_memory_budget_grows_and_drains_without_oversubmitting(monkeypatch, budget_env, recovery):
    clock = 0.0
    headroom = 2.0 if recovery else 8.0
    monkeypatch.setattr(features.time, "monotonic", lambda: clock)
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: headroom)
    pool = ManualPool()
    sizes = []

    def wait(pending, *, timeout, return_when):
        nonlocal clock, headroom
        assert return_when == features.FIRST_COMPLETED
        assert timeout == pytest.approx(features._WORKER_BUDGET_REFRESH_SECONDS)
        sizes.append(len(pending))
        if len(sizes) == 1:
            # No task completes during this interval. Recheck and grow even
            # while the original batch is blocked, or drain after pressure.
            clock += timeout
            headroom = 8.0 if recovery else 2.0
            return set(), pending
        return pool.complete_one(pending)

    monkeypatch.setattr(features, "wait", wait)
    result = list(features._memory_budgeted_unordered_iter(
        pool, abs, range(-12, 0), n_workers=4,
    ))
    assert sorted(result) == list(range(1, 13))
    assert len(pool.submitted) == 12
    if recovery:
        assert sizes[:2] == [1, 4]
        assert max(sizes) == 4
    else:
        assert sizes[:5] == [4, 4, 3, 2, 1]
        assert all(size == 1 for size in sizes[5:])


@pytest.mark.parametrize("shares,disabled,expected", [(2, False, 2), (1, False, 4), (2, True, 8)])
def test_live_admission_keeps_memory_shares_and_opt_out(
    monkeypatch, budget_env, shares, disabled, expected,
):
    monkeypatch.setenv("COLLIMATOR_MEM_SHARES", str(shares))
    monkeypatch.setenv("COLLIMATOR_MEM_AWARE_WORKERS", "0" if disabled else "1")
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: 8.0)
    pool = ManualPool()
    sizes = []

    def wait(pending, **kwargs):
        sizes.append(len(pending))
        return pool.complete_one(pending)

    monkeypatch.setattr(features, "wait", wait)
    assert sorted(features._memory_budgeted_unordered_iter(
        pool, abs, range(-16, 0), n_workers=8,
    )) == list(range(1, 17))
    assert max(sizes) == expected


def test_recovery_admits_another_task_while_first_is_blocked(monkeypatch, budget_env):
    first_started = Event()
    another_started = Event()
    memory_recovered = Event()
    monkeypatch.setattr(features, "_WORKER_BUDGET_REFRESH_SECONDS", 0.01)
    monkeypatch.setattr(features, "ram_headroom_gb",
                        lambda reserve: 8.0 if memory_recovered.is_set() else 0.0)

    def task(item):
        if item == 0:
            first_started.set()
            assert another_started.wait(timeout=5), "worker budget never recovered"
        else:
            another_started.set()
        return item

    timer = Timer(0.03, memory_recovered.set)
    timer.start()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(features._memory_budgeted_unordered_iter(
                pool, task, range(12), n_workers=4,
            ))
    finally:
        timer.cancel()
    assert sorted(results) == list(range(12))


def test_serial_recovery_waits_without_dropping_a_batch(monkeypatch, budget_env):
    recovered = False
    monkeypatch.setattr(features, "ram_headroom_gb", lambda _: 8 if recovered else 0)

    def sleep(seconds):
        nonlocal recovered
        assert seconds == features._WORKER_BUDGET_REFRESH_SECONDS
        recovered = True

    def work(value):
        assert recovered
        return abs(value)

    monkeypatch.setattr(features.time, "sleep", sleep)
    assert list(features._memory_budgeted_serial_iter(work, range(-3, 0))) == [3, 2, 1]


def test_ordered_extraction_rebudgets_without_reordering(monkeypatch):
    monkeypatch.setattr(features, '_WORKER_BUDGET_REFRESH_SECONDS', .01)
    calls = 0
    budgets = []
    def budget():
        nonlocal calls
        calls += 1
        value = 0 if calls == 1 else (1 if calls == 2 else 3)
        budgets.append(value)
        return value
    def work(item):
        import time
        time.sleep(.03 if item == 0 else .001)
        return item
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(features._bounded_iter(pool, work, range(12), max_inflight=budget)) == list(range(12))
    assert 0 in budgets and 1 in budgets and 3 in budgets


def test_ordered_empty_extraction_does_not_wait_at_zero_budget():
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert list(features._bounded_iter(pool, abs, [], max_inflight=lambda: 0)) == []


def test_ordered_stall_reports_blocking_batch_and_completed_followers(monkeypatch, caplog):
    from collimator import memory

    clock = 0.0
    pool = ManualPool()
    calls = 0
    monkeypatch.setattr(features.time, "monotonic", lambda: clock)
    monkeypatch.setattr(memory, "cgroup_path", lambda: None)

    def wait(pending, *, timeout, return_when):
        nonlocal clock, calls
        calls += 1
        if calls == 1:
            pool.submitted[1][0].set_result(1)
            clock += features._ORDERED_STALL_LOG_SECONDS  # a stall long enough to report
            return set(), pending
        future = next(iter(pending))
        if not future.done():
            future.set_result(pool.submitted[0 if calls == 2 else 2][2])
        return {future}, set()

    monkeypatch.setattr(features, "wait", wait)
    results = list(features._bounded_ordered_dynamic_iter(
        pool, abs, range(3), lambda: 3, describe=lambda value: f"row_id={value}",
    ))
    assert results == [0, 1, 2]
    assert "row_id=0" in caplog.text
    assert "completed_behind_head=1" in caplog.text
    assert "age=30.0s" in caplog.text


def _no_idle_sleep(seconds):
    raise AssertionError("admission slept with nothing in flight")


@pytest.mark.parametrize("ordered", [True, False])
def test_zero_budget_still_makes_progress(monkeypatch, ordered):
    """Idle workers' memory is freed only by running work, so 0 must mean 1."""
    monkeypatch.setattr(features.time, "sleep", _no_idle_sleep)
    with ThreadPoolExecutor(max_workers=2) as pool:
        if ordered:
            results = list(features._bounded_ordered_dynamic_iter(
                pool, abs, range(-5, 0), lambda: 0))
        else:
            results = list(features._bounded_unordered_iter(
                pool, abs, range(-5, 0), max_inflight=lambda: 0))
    assert results == [5, 4, 3, 2, 1] if ordered else sorted(results) == [1, 2, 3, 4, 5]


def test_extraction_pool_recycles_workers(monkeypatch):
    seen = {}

    class Pool:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(features, "ProcessPoolExecutor", Pool)
    with features._extract_pool(2, spec=object()):
        pass
    assert seen["max_tasks_per_child"] == features._EXTRACT_TASKS_PER_WORKER


def test_recovery_from_throttling_ramps_gradually_instead_of_stampeding(monkeypatch, budget_env):
    headroom = {"gb": 0.0}
    monkeypatch.delenv("COLLIMATOR_FIT_RESOURCE_DIR", raising=False)
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: headroom["gb"])
    budget = features._extraction_budget(48)

    # Start throttled at 0, then headroom jumps to cover all 48 workers at once.
    assert budget(running=0) == 0
    headroom["gb"] = 200.0
    ramp = [budget(running=0) for _ in range(7)]
    assert ramp == [4, 8, 12, 18, 27, 40, 48]

    # Memory pressure still cuts immediately (no ramp-down delay).
    headroom["gb"] = 0.0
    assert budget(running=48) == 0

    # Fresh unit with ample RAM still starts at full concurrency on the initial tick.
    headroom["gb"] = 200.0
    fresh = features._extraction_budget(48)
    assert fresh(running=0) == 48


def test_throttled_pool_recycles_idle_workers_and_ramps_fresh_pool(monkeypatch, budget_env):
    """When idle workers pin RAM at ~0 admission, drain, replace the pool, and ramp cleanly."""
    clock = 0.0
    headroom = 0.0  # trapped by bloated idle workers
    monkeypatch.delenv("COLLIMATOR_FIT_RESOURCE_DIR", raising=False)
    monkeypatch.setattr(features.time, "monotonic", lambda: clock)
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: headroom)
    monkeypatch.setattr(features, "_POOL_RECYCLE_WAIT_SECONDS", 20.0)
    monkeypatch.setattr(features, "_POOL_RECYCLE_COOLDOWN_SECONDS", 120.0)
    monkeypatch.setattr(features, "_POOL_RECYCLE_MIN_IDLE_GB", 8.0)

    class TrackedPool(ManualPool):
        def __init__(self, pids):
            super().__init__()
            self._processes = {pid: object() for pid in pids}

    old_pool = TrackedPool(range(100, 116))  # 16 bloated workers
    fresh_pool = TrackedPool([])             # 0 processes until lazy spawn
    recycled_pools = []

    def fake_anon_gb(pid):
        return 2.0 if pid in old_pool._processes else 0.5

    monkeypatch.setattr(features, "_worker_anon_gb", fake_anon_gb)

    def recycle_pool():
        nonlocal headroom
        recycled_pools.append(True)
        headroom = 100.0  # shutting down 16x2 GiB bloated workers freed RAM
        return fresh_pool

    active_pool = {"pool": old_pool}
    tick = 0

    def wait(pending, *, timeout, return_when):
        nonlocal clock, tick
        tick += 1
        # First two ticks: stay throttled with no task finishing so wait timer expires.
        if not recycled_pools and tick <= 2:
            clock += features._WORKER_BUDGET_REFRESH_SECONDS
            return set(), pending
        # Drain in-flight task(s) on whichever pool owns them.
        if any(f in pending for f, _, _ in old_pool.submitted):
            return old_pool.complete_one(pending)
        # On the fresh pool, advance clock once to observe ramp from 4 -> 8.
        clock += features._WORKER_BUDGET_REFRESH_SECONDS
        return fresh_pool.complete_one(pending)

    monkeypatch.setattr(features, "wait", wait)
    results = list(features._memory_budgeted_unordered_iter(
        active_pool["pool"], abs, range(-20, 0), n_workers=16, recycle_pool=recycle_pool,
    ))
    assert sorted(results) == list(range(1, 21))
    assert len(recycled_pools) == 1
    assert len(old_pool.submitted) < 20
    assert len(fresh_pool.submitted) > 0
    assert len(old_pool.submitted) + len(fresh_pool.submitted) == 20


def test_transient_throttle_does_not_recycle_pool(monkeypatch, budget_env):
    """A single throttled tick shorter than _POOL_RECYCLE_WAIT_SECONDS must not recycle."""
    clock = 0.0
    headroom = 0.0
    monkeypatch.delenv("COLLIMATOR_FIT_RESOURCE_DIR", raising=False)
    monkeypatch.setattr(features.time, "monotonic", lambda: clock)
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: headroom)
    monkeypatch.setattr(features, "_POOL_RECYCLE_WAIT_SECONDS", 30.0)
    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: 2.0)

    pool = ManualPool()
    pool._processes = {pid: object() for pid in range(16)}
    recycled = []
    calls = 0

    def wait(pending, *, timeout, return_when):
        nonlocal clock, headroom, calls
        calls += 1
        clock += features._WORKER_BUDGET_REFRESH_SECONDS
        if calls == 1:
            headroom = 100.0  # recovers after 10s (< 30s wait)
            return set(), pending
        return pool.complete_one(pending)

    monkeypatch.setattr(features, "wait", wait)
    results = list(features._memory_budgeted_unordered_iter(
        pool, abs, range(-8, 0), n_workers=16,
        recycle_pool=lambda: (recycled.append(1) or pool),
    ))
    assert sorted(results) == list(range(1, 9))
    assert recycled == []


def test_metadata_pool_recycles_between_passes_only_when_bloated_and_tight(monkeypatch, budget_env):
    monkeypatch.delenv("COLLIMATOR_FIT_RESOURCE_DIR", raising=False)
    pool_box = features.MetadataExtractionPool(16)
    fake_pool = ManualPool()
    fake_pool._processes = {pid: object() for pid in range(16)}
    pool_box.pool = fake_pool
    recycled = []
    monkeypatch.setattr(pool_box, "recycle", lambda: recycled.append(True))
    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: 2.0)  # 32 GiB total

    # Ample headroom covers all 16 workers -> keep warm pool.
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: 100.0)
    assert pool_box.maybe_recycle_if_bloated() is False
    assert recycled == []

    # Tight headroom (would start throttled) + 32 GiB held -> recycle between passes.
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: 4.0)
    assert pool_box.maybe_recycle_if_bloated() is True
    assert recycled == [True]


def test_trim_worker_heap_only_runs_gc_above_threshold(monkeypatch):
    gc_calls = []
    trim_calls = []
    monkeypatch.setattr(features.gc, "collect", lambda: gc_calls.append(1))
    monkeypatch.setattr(features, "_LIBC_MALLOC_TRIM", lambda pad: trim_calls.append(pad))

    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: 0.25)
    features._trim_worker_heap()
    assert gc_calls == []
    assert trim_calls == [0]

    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: 1.50)
    features._trim_worker_heap()
    assert gc_calls == [1]
    assert trim_calls == [0, 0]
