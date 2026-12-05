"""The worker budget plans on what workers hold, counts what is already running,
and still sheds work when the pool is over committed."""
import pytest

from collimator import features


@pytest.fixture
def headroom(monkeypatch):
    for name in ("COLLIMATOR_FIT_RESOURCE_DIR", "COLLIMATOR_MEM_PER_WORKER_GB", "COLLIMATOR_MEM_WORKER_FLOOR_GB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COLLIMATOR_MEM_AWARE_WORKERS", "1")
    monkeypatch.setenv("COLLIMATOR_MEM_SHARES", "2")
    value = {"gb": 0.0}
    monkeypatch.setattr(features, "ram_headroom_gb", lambda reserve: value["gb"])
    return value


def test_workers_already_running_are_not_charged_against_the_headroom_twice(headroom):
    # 2026-11-21 14:45: ceiling 144 - anon 71 = 73 GB free, two chains, 18 running per chain.
    headroom["gb"] = 73.0
    old_style = features.clamp_workers_to_available_ram(24, allow_zero=True)       # no running count
    assert old_style == 18                                                          # what the log showed
    observed = features.clamp_workers_to_available_ram(
        24, allow_zero=True, running=18, per_worker_gb=2.2, held_per_worker_gb=1.1)
    assert observed == 24


def test_a_running_workers_remaining_growth_is_reserved_before_admitting_more(headroom):
    headroom["gb"] = 20.0                     # 10 GB for this chain
    cap = features.clamp_workers_to_available_ram(
        24, allow_zero=True, running=4, per_worker_gb=2.0, held_per_worker_gb=0.5)
    # 4 workers may still grow 1.5 GB each (6 GB); 4 GB left admits 2 more.
    assert cap == 6


def test_an_over_committed_pool_sheds_in_proportion_to_the_shortfall(headroom):
    headroom["gb"] = 8.0                      # 4 GB for this chain
    cap = features.clamp_workers_to_available_ram(
        24, allow_zero=True, running=10, per_worker_gb=2.0, held_per_worker_gb=0.5)
    # growth 15 GB > 4 GB free: short by 11 GB = 6 workers' worth (rounded up).
    assert cap == 4
    assert features.clamp_workers_to_available_ram(24, running=10, per_worker_gb=2.0, held_per_worker_gb=0.0) >= 1
    # 4 GB share vs 3 workers that may each claim 2 GB: 2 GB short = one worker's worth.
    assert features.clamp_workers_to_available_ram(
        24, allow_zero=True, running=3, per_worker_gb=2.0, held_per_worker_gb=0.0) == 2
    headroom["gb"] = 0.0                       # nothing free at all: stop admitting, may drain to none
    assert features.clamp_workers_to_available_ram(
        24, allow_zero=True, running=3, per_worker_gb=2.0, held_per_worker_gb=0.0) == 0
    assert features.clamp_workers_to_available_ram(
        24, running=3, per_worker_gb=2.0, held_per_worker_gb=0.0) == 1             # unless a floor of one is required


def test_without_running_workers_the_old_plan_still_applies(headroom):
    headroom["gb"] = 8.0
    assert features.clamp_workers_to_available_ram(8) == 2                          # 8 / 2 shares // 2 GB


def test_observed_memory_follows_the_largest_worker_with_a_margin_and_a_floor(monkeypatch):
    sizes = {1: 0.4, 2: 1.8, 3: 0.9}
    monkeypatch.setattr(features, "_worker_anon_gb", sizes.get)
    pool = type("Pool", (), {"_processes": {1: None, 2: None, 3: None}})()
    memory = features._ObservedWorkerMemory()
    planning, mean = memory.estimate(pool)
    assert planning == pytest.approx(1.8 * 1.25) and mean == pytest.approx((0.4 + 1.8 + 0.9) / 3)
    sizes.update({1: 0.1, 2: 0.2, 3: 0.1})                                          # workers shrink
    planning, _ = memory.estimate(pool)
    assert planning == pytest.approx(1.25 * 1.8 * 0.98)                             # decays slowly, not at once
    for _ in range(400):
        planning, _ = memory.estimate(pool)
    assert planning == pytest.approx(1.0)                                           # never below the floor


def test_nothing_observable_falls_back_to_the_configured_assumption(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_MEM_PER_WORKER_GB", "3")
    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: None)
    memory = features._ObservedWorkerMemory()
    assert memory.estimate(type("Pool", (), {"_processes": {7: None}})()) == (3.0, 0.0)
    assert memory.estimate(object()) == (3.0, 0.0)


def test_budgets_are_told_what_they_can_use_and_old_budgets_still_work():
    seen = {}

    def modern(running=0, pool=None):
        seen["modern"] = (running, pool)
        return 3

    class Callable:
        def __call__(self, running=0):
            seen["callable"] = running
            return 4

    assert features._admission(modern, 5, "pool") == 3 and seen["modern"] == (5, "pool")
    assert features._admission(Callable(), 6, "pool") == 4 and seen["callable"] == 6
    assert features._admission(lambda: 7, 8, "pool") == 7                           # zero-argument
    assert features._admission(lambda *a: 9, 1, None) == 9                         # *args callables get nothing extra


def test_the_extraction_budget_uses_the_pool_it_is_asked_about(monkeypatch, headroom):
    headroom["gb"] = 73.0
    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: 1.1)
    pool = type("Pool", (), {"_processes": {pid: None for pid in range(24)}})()
    budget = features._extraction_budget(24)
    assert budget(running=18, pool=pool) == 24
    assert features._admission(budget, 18, pool) == 24


def test_a_quantile_plans_on_the_bulk_of_workers_not_the_single_largest(monkeypatch):
    sizes = {pid: 1.0 for pid in range(19)} | {19: 5.0}
    monkeypatch.setattr(features, "_worker_anon_gb", sizes.get)
    pool = type("Pool", (), {"_processes": dict.fromkeys(sizes)})()
    monkeypatch.delenv("COLLIMATOR_MEM_WORKER_QUANTILE", raising=False)
    assert features._ObservedWorkerMemory().estimate(pool)[0] == 1.25 * 5.0
    monkeypatch.setenv("COLLIMATOR_MEM_WORKER_QUANTILE", "0.9")
    planning, _ = features._ObservedWorkerMemory().estimate(pool)
    assert planning == 1.25 * (0.9 * 1.0 + 0.1 * 5.0)
    # When most workers are large the plan follows them.
    monkeypatch.setattr(features, "_worker_anon_gb", lambda pid: 5.0)
    assert features._ObservedWorkerMemory().estimate(pool)[0] == 1.25 * 5.0
