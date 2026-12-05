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
