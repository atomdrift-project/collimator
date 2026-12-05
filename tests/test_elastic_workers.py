"""Elastic extraction budget: grows only into spare memory, connections and CPU."""

from collimator import elastic_workers as ew


class _Cpu:
    def __init__(self, idle):
        self.idle = idle

    def sample(self):
        return self.idle


class _Db:
    def __init__(self, free):
        self._free = free

    def free(self):
        return self._free


def _budget(base=6, ceiling=48, idle=0.6, free=60):
    budget = ew.ElasticBudget(base, ceiling, db=_Db(free), cpu=_Cpu(idle))
    return budget


def test_grows_in_steps_while_everything_is_spare_and_stops_at_the_ceiling():
    b = _budget()
    seen = [b.current]
    for _ in range(12):
        seen.append(b.update(memory_cap=200, running=b.current))
    assert seen[1] > seen[0] and seen == sorted(seen)
    assert max(seen) == 48 and all(y - x <= max(2, x // 2) for x, y in zip(seen, seen[1:]))


def test_every_blocker_holds_the_budget_where_it_is():
    cases = {
        "memory short": dict(memory_cap=8, running=6),
        "workers not all busy": dict(memory_cap=200, running=3),
    }
    for name, kwargs in cases.items():
        b = _budget()
        assert b.update(**kwargs) <= 6, name
    assert _budget(idle=0.1).update(200, 6) == 6          # CPU busy
    assert _budget(idle=None).update(200, 6) == 6         # CPU unreadable
    assert _budget(free=3).update(200, 6) == 6            # connections short
    assert _budget().update(200, 5) > 6                   # one slot awaiting refill still counts as busy
    assert _budget(free=None).update(200, 6) == 6         # connections unreadable


def test_memory_pressure_cuts_at_once_connection_or_cpu_pressure_by_a_step():
    b = _budget()
    for _ in range(6):
        b.update(200, b.current)
    grown = b.current
    assert grown > 12
    assert b.update(memory_cap=7, running=grown) == 7           # immediate, below the grown size
    b2 = _budget()
    for _ in range(6):
        b2.update(200, b2.current)
    peak = b2.current
    b2.db = _Db(-1)
    assert 6 <= b2.update(200, peak) < peak
    for _ in range(20):
        b2.update(200, b2.current)
    assert b2.current == 6                                      # never below the base slice


def test_recovers_to_the_base_after_memory_pressure_before_growing_again():
    b = _budget()
    b.update(memory_cap=2, running=6)
    assert b.current == 2
    assert b.update(memory_cap=200, running=2) == 6


def test_connection_count_is_cached_and_reserve_applied(monkeypatch):
    calls = []
    now = [0.0]
    db = ew.DbConnections("dsn", query=lambda dsn: calls.append(dsn) or (100, 3, 40),
                          clock=lambda: now[0])
    monkeypatch.delenv("COLLIMATOR_ELASTIC_DB_RESERVE", raising=False)
    assert db.free() == 100 - 3 - 40 - 12
    db.free()
    assert len(calls) == 1
    now[0] = 16
    db.free()
    assert len(calls) == 2
    assert ew.DbConnections(None).free() is None


def test_cpu_idle_fraction_between_samples():
    values = iter([(100, 1000), (400, 1400), (400, 1400)])
    cpu = ew.CpuIdle(read=lambda: next(values))
    assert cpu.sample() is None
    assert cpu.sample() == 0.75
    assert cpu.sample() is None  # no time elapsed


def test_off_unless_enabled_and_ceiling_is_derived(monkeypatch):
    monkeypatch.delenv(ew.ENABLED_ENV, raising=False)
    assert ew.pool_ceiling() == 0 and ew.ElasticBudget.maybe(6) is None
    monkeypatch.setenv(ew.ENABLED_ENV, "1")
    monkeypatch.setenv("COLLIMATOR_ELASTIC_MAX_WORKERS", "40")
    assert ew.pool_ceiling() == 40
    assert ew.ElasticBudget.maybe(6).ceiling == 40
    assert ew.ElasticBudget.maybe(40) is None  # nothing to grow into


def test_extraction_budget_grows_past_its_slice_only_inside_memory(monkeypatch):
    from collimator import features

    monkeypatch.setenv(ew.ENABLED_ENV, "1")
    monkeypatch.setenv("COLLIMATOR_ELASTIC_MAX_WORKERS", "32")
    monkeypatch.setattr(ew.CpuIdle, "sample", lambda self: 0.8)
    monkeypatch.setattr(ew.DbConnections, "free", lambda self: 80)
    room = {"cap": 100}
    def clamp(n, settle=None, **kw):  # the elastic budget settles inside the memory clamp
        cap = min(n, room["cap"])
        return settle(cap) if settle else cap
    monkeypatch.setattr(features, "clamp_workers_to_available_ram", clamp)
    assert features._pool_workers(6) == 32
    budget = features._extraction_budget(6)
    first = budget(running=0)
    assert first == 6
    grown = [budget(running=first)]
    for _ in range(8):
        grown.append(budget(running=grown[-1]))
    assert grown[-1] == 32
    room["cap"] = 10
    assert budget(running=32) == 10  # memory pressure is followed at once


def test_extraction_budget_is_the_plain_slice_when_elastic_is_off(monkeypatch):
    from collimator import features

    monkeypatch.delenv(ew.ENABLED_ENV, raising=False)
    monkeypatch.setattr(features, "clamp_workers_to_available_ram", lambda n, **kw: n)
    assert features._pool_workers(6) == 6
    assert features._extraction_budget(6)(running=6) == 6
