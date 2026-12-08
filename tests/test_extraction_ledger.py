"""Extraction pools plan on real free memory less what other pools may still grow into,
and reserve a settled worker's growth only up to what the pool usually holds."""
import json
import os

import pytest

from collimator import features, fit_resources


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.setenv("COLLIMATOR_FIT_RESOURCE_DIR", str(tmp_path))
    monkeypatch.setenv("COLLIMATOR_MEM_AWARE_WORKERS", "1")
    monkeypatch.setenv("COLLIMATOR_MEM_SHARES", "2")
    value = {"gb": 0.0}
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: value["gb"])
    return value, tmp_path


def _other_pool(directory, gb, *, at=None, pid=None, start=None):
    """Record another pool's growth; by default under this process, which is alive."""
    import time
    me = fit_resources._process(os.getpid())
    entries = {"other": dict(pid=pid or os.getpid(), start=start or me[0], gb=gb, at=at or time.time())}
    (directory / "extraction.json").write_text(json.dumps(entries))


def test_a_pool_alone_plans_on_all_free_memory_not_its_share(run):
    headroom, _ = run
    headroom["gb"] = 40.0
    shared = features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0)
    assert shared == 10                                   # 40 / 2 shares / 2 GiB: the old split
    alone = features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0, ledger_key="a")
    assert alone == 20


def test_another_pools_recorded_growth_is_taken_off_first(run):
    headroom, directory = run
    headroom["gb"] = 40.0
    _other_pool(directory, 30.0)
    cap = features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0, ledger_key="a")
    assert cap == 5


def test_two_pools_cannot_both_claim_the_same_free_memory(run):
    headroom, directory = run
    headroom["gb"] = 40.0
    first = features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0, ledger_key="a")
    second = features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0, ledger_key="b")
    assert (first, second) == (20, 0)
    recorded = json.loads((directory / "extraction.json").read_text())
    assert sorted(round(entry["gb"]) for entry in recorded.values()) == [0, 40]


def test_a_pool_that_stopped_reporting_or_died_no_longer_holds_memory(run):
    headroom, directory = run
    headroom["gb"] = 40.0
    _other_pool(directory, 30.0, at=1.0)                  # stale
    assert features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0, ledger_key="a") == 20
    _other_pool(directory, 30.0, start="not-this-process")
    assert features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0, ledger_key="a") == 20


def test_an_elastic_budget_records_what_it_admitted_not_what_memory_allowed(run):
    headroom, directory = run
    headroom["gb"] = 100.0
    admitted = features.clamp_workers_to_available_ram(
        85, allow_zero=True, per_worker_gb=2.0, ledger_key="a", settle=lambda cap: min(cap, 12))
    assert admitted == 12
    recorded = json.loads((directory / "extraction.json").read_text())
    assert [round(entry["gb"]) for entry in recorded.values()] == [24]


def test_measured_growth_replaces_the_per_worker_assumption(run):
    headroom, directory = run
    headroom["gb"] = 20.0
    assumed = features.clamp_workers_to_available_ram(
        64, allow_zero=True, running=10, per_worker_gb=2.0, held_per_worker_gb=1.0, ledger_key="a")
    assert assumed == 15                                  # 10 GiB reserved for growth, 5 more fit
    (directory / "extraction.json").unlink()              # the same pool, asked afresh
    measured = features.clamp_workers_to_available_ram(
        64, allow_zero=True, running=10, per_worker_gb=2.0, held_per_worker_gb=1.0,
        growth_gb=2.0, ledger_key="a")
    assert measured == 19                                 # 2 GiB reserved, 9 more fit


def test_without_a_resource_directory_the_static_split_is_unchanged(run, monkeypatch):
    headroom, _ = run
    monkeypatch.delenv("COLLIMATOR_FIT_RESOURCE_DIR")
    headroom["gb"] = 40.0
    assert features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0, ledger_key="a") == 10


class _Pool:
    def __init__(self, sizes):
        self._processes = dict.fromkeys(sizes)


def test_growth_is_booked_to_the_pools_mean_not_its_largest_worker(monkeypatch):
    sizes = {pid: 1.0 for pid in range(1, 11)}
    sizes[10] = 2.0
    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: sizes.get(pid))
    clock = {"now": 1000.0}
    monkeypatch.setattr(features.time, "monotonic", lambda: clock["now"])
    memory = features._ObservedWorkerMemory()
    plan, mean = memory.estimate(_Pool(sizes))
    assert plan == pytest.approx(2.5) and mean == pytest.approx(1.1)
    # Just started, nothing settled: every worker may still reach the plan.
    assert memory.growth_gb == pytest.approx(9 * 1.5 + 0.5)
    clock["now"] += features._WORKER_SETTLE_SECONDS + 1
    sizes[11] = 0.2                                        # a replacement worker
    memory.estimate(_Pool(sizes))
    target = features._WORKER_MEAN_MARGIN * 1.1            # settled mean, with margin
    assert memory.typical_gb == pytest.approx(target) and memory.workers == 11
    # Settled workers are booked together up to the target; the new one on its own.
    assert memory.growth_gb == pytest.approx((10 * target - 11.0) + (target - 0.2))
    assert memory.growth_by_worker == pytest.approx(
        sorted((max(0.0, target - gb) for gb in sizes.values()), reverse=True))


def test_existing_idle_workers_are_not_booked_a_second_time(run):
    headroom, directory = run
    headroom["gb"] = 100.0
    features.clamp_workers_to_available_ram(
        85, allow_zero=True, running=4, per_worker_gb=2.0, growth_gb=3.0, ledger_key="a",
        existing_workers=13, new_worker_gb=1.0, settle=lambda cap: 16)
    recorded = json.loads((directory / "extraction.json").read_text())
    # 3 GiB for the 13 processes that exist, 1 GiB for each of the 3 still to start.
    assert [round(entry["gb"], 1) for entry in recorded.values()] == [6.0]


def test_a_closed_pool_releases_its_booking(run):
    headroom, directory = run
    headroom["gb"] = 40.0
    features.clamp_workers_to_available_ram(64, allow_zero=True, per_worker_gb=2.0, ledger_key="a")
    assert json.loads((directory / "extraction.json").read_text())
    fit_resources.release_extraction()
    assert json.loads((directory / "extraction.json").read_text()) == {}


def test_passes_over_one_pool_share_a_booking_and_what_they_learned(monkeypatch):
    class Pool:
        _processes = {1: None, 2: None}

    pool, other = Pool(), Pool()
    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: 1.5)
    first, second, third = (features._ObservedWorkerMemory() for _ in range(3))
    first.estimate(pool)
    first.mean_peak = 1.5
    first.estimate(pool)
    second.estimate(pool)
    third.estimate(other)
    assert first.key == second.key != third.key
    assert second.mean_peak == 1.5 and third.mean_peak == 0.0


def _idle_pool(headroom_pool, gaps, *, running, key, workers=24, **kw):
    """A pool whose processes exist already, each able to grow by ``gaps``."""
    return features.clamp_workers_to_available_ram(
        workers, allow_zero=True, running=running, per_worker_gb=2.0, growth_gb=sum(gaps),
        existing_workers=len(gaps), new_worker_gb=1.5, growth_by_worker=sorted(gaps, reverse=True),
        ledger_key=key, **kw)


def test_idle_workers_do_not_reserve_growth_they_cannot_take(run):
    headroom, directory = run
    headroom["gb"] = 8.0
    gaps = [0.4] * 24                          # 9.6 GiB if every process grew at once
    assert _idle_pool(headroom, gaps, running=1, key="a") == 20    # 20 x 0.4 fits in 8
    recorded = json.loads((directory / "extraction.json").read_text())
    assert [round(entry["gb"], 1) for entry in recorded.values()] == [8.0]


def test_pools_with_idle_workers_do_not_starve_each_other(run):
    """2026-12-05 08:28: 24 GiB free, 28 GiB booked for mostly idle workers, every pool at zero."""
    headroom, directory = run
    headroom["gb"] = 24.0
    pools = {"fold": [0.37] * 24, "pe": [0.46] * 18, "tar": [0.23] * 12, "zip": [0.40] * 18}
    for name, gaps in pools.items():           # each has already booked all of its growth
        features.clamp_workers_to_available_ram(
            len(gaps), allow_zero=True, running=1, per_worker_gb=2.0, growth_gb=sum(gaps),
            existing_workers=len(gaps), new_worker_gb=1.5, ledger_key=name)
    assert sum(map(sum, pools.values())) > 24.0
    admitted = {name: _idle_pool(headroom, gaps, running=1, key=name, workers=len(gaps))
                for name, gaps in pools.items()}
    assert all(count >= 4 for count in admitted.values()), admitted
    booked = json.loads((directory / "extraction.json").read_text())
    assert sum(entry["gb"] for entry in booked.values()) <= 24.0 + 1e-6


def test_a_task_beyond_the_existing_processes_costs_a_whole_worker(run):
    headroom, _ = run
    headroom["gb"] = 6.0
    # Four processes can grow 0.5 each (2 GiB); the other 4 GiB holds two new ones at 1.5.
    assert _idle_pool(headroom, [0.5] * 4, running=4, key="a") == 6


def test_with_nothing_free_a_pool_never_starts_more_than_it_runs(run):
    headroom, _ = run
    headroom["gb"] = 0.0
    assert _idle_pool(headroom, [0.0] * 24, running=3, key="a") == 3
    assert _idle_pool(headroom, [0.4] * 24, running=3, key="b") == 0


def test_a_pool_that_no_longer_fits_sheds_running_tasks(run):
    headroom, _ = run
    headroom["gb"] = 1.0
    assert _idle_pool(headroom, [0.5] * 10, running=8, key="a") == 2


def test_a_new_pool_books_under_the_same_name_before_and_after_its_workers_start(monkeypatch):
    class Pool:
        _processes = {}

    pool, memory = Pool(), features._ObservedWorkerMemory()
    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: 1.0)
    memory.estimate(pool)
    before = memory.key
    pool._processes = {1: None}
    memory.estimate(pool)
    assert memory.key == before


def test_a_pool_whose_idle_workers_hold_the_memory_still_runs_one_task(monkeypatch, tmp_path):
    monkeypatch.setenv("COLLIMATOR_FIT_RESOURCE_DIR", str(tmp_path))
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: 0.0)
    memory = features._ObservedWorkerMemory()
    memory.workers, memory.typical_gb, memory.growth_gb = 36, 5.0, 40.0
    memory.growth_by_worker = [2.0] * 36
    memory.key = "pool-test"
    got = features._admitted_workers(48, None, running=0, per_worker=5.0, held=3.0,
                                     log_budget=False, memory=memory)
    assert got == 1
    assert features._admitted_workers(48, None, running=2, per_worker=5.0, held=3.0,
                                      log_budget=False, memory=memory) == 0
