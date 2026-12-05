"""Let a fit's extraction workers grow into capacity the machine can spare.

A specialist suite starts each fit with a small fixed slice of fetch workers so that a handful
of fits run side by side. Once most of them finish, the last big routes keep that small slice
while most cores idle. ``ElasticBudget`` raises a fit's worker count above its slice, one step
(half its current size) per budget refresh, and only while all of these hold:

* memory: the caller's live admission (measured per-worker memory, host and cgroup headroom)
  covers the extra workers and a spare of ``COLLIMATOR_ELASTIC_SPARE_WORKERS`` more;
* database: Postgres has connections free beyond ``COLLIMATOR_ELASTIC_DB_RESERVE``, since every
  worker holds a backend of its own;
* CPU: the host was at least ``COLLIMATOR_ELASTIC_MIN_IDLE`` idle since the last refresh;
* use: every worker the fit already has is busy.

Memory pressure shrinks the budget at once; connection or CPU pressure shrinks it by a step,
never below the starting slice. Any signal that cannot be read blocks growth. Nothing here is
active unless the suite sets ``COLLIMATOR_ELASTIC_WORKERS=1``, so other stages are unchanged.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

ENABLED_ENV = "COLLIMATOR_ELASTIC_WORKERS"
DSN_ENV = "COLLIMATOR_ELASTIC_WORKERS_DSN"

_DB_CACHE_SECONDS = 15.0


def enabled() -> bool:
    return os.environ.get(ENABLED_ENV) == "1"


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


class CpuIdle:
    """Idle fraction of the whole host between consecutive calls to ``sample``."""

    def __init__(self, read: Callable[[], tuple[int, int] | None] | None = None) -> None:
        self._read = read or self._proc_stat
        self._previous: tuple[int, int] | None = None

    @staticmethod
    def _proc_stat() -> tuple[int, int] | None:
        try:
            with open("/proc/stat") as stat:
                fields = [int(x) for x in stat.readline().split()[1:]]
        except (OSError, ValueError):
            return None
        if len(fields) < 5:
            return None
        idle = fields[3] + fields[4]  # idle + iowait
        return idle, sum(fields[:8])

    def sample(self) -> float | None:
        """None on the first call, or when the counters cannot be read."""
        now = self._read()
        previous, self._previous = self._previous, now
        if now is None or previous is None:
            return None
        total = now[1] - previous[1]
        if total <= 0:
            return None
        return max(0.0, min(1.0, (now[0] - previous[0]) / total))


class DbConnections:
    """Free Postgres connections after a reserve, cached for a few seconds."""

    def __init__(self, dsn: str | None, query: Callable[[str], tuple[int, int, int] | None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.dsn = dsn
        self._query = query or self._ask
        self._clock = clock
        self._at = -1e18
        self._value: int | None = None

    @staticmethod
    def _ask(dsn: str) -> tuple[int, int, int] | None:
        try:
            import psycopg

            with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as conn:
                row = conn.execute(
                    "SELECT current_setting('max_connections')::int,"
                    " current_setting('superuser_reserved_connections')::int,"
                    " (SELECT count(*) FROM pg_stat_activity)::int"
                ).fetchone()
            return int(row[0]), int(row[1]), int(row[2])
        except Exception:  # noqa: BLE001 — an unreadable signal only blocks growth
            return None

    def free(self) -> int | None:
        if not self.dsn:
            return None
        now = self._clock()
        if now - self._at >= _DB_CACHE_SECONDS:
            self._at = now
            counts = self._query(self.dsn)
            reserve = int(_float_env("COLLIMATOR_ELASTIC_DB_RESERVE", 12))
            self._value = None if counts is None else counts[0] - counts[1] - counts[2] - reserve
        return self._value


_ceiling_cache: dict[str, int] = {}


def pool_ceiling() -> int:
    """How many worker processes a pool may be allowed to grow to; 0 when elastic is off.

    Derived, not fixed: the smaller of the CPU count and the Postgres connection limit less
    the reserve. COLLIMATOR_ELASTIC_MAX_WORKERS overrides it.
    """
    if not enabled():
        return 0
    override = os.environ.get("COLLIMATOR_ELASTIC_MAX_WORKERS")
    if override:
        try:
            return max(1, int(override))
        except ValueError:
            pass
    dsn = os.environ.get(DSN_ENV)
    if dsn in _ceiling_cache:
        return _ceiling_cache[dsn]
    cpus = os.cpu_count() or 1
    counts = DbConnections._ask(dsn) if dsn else None
    reserve = int(_float_env("COLLIMATOR_ELASTIC_DB_RESERVE", 12))
    limit = cpus if counts is None else min(cpus, counts[0] - counts[1] - reserve)
    _ceiling_cache[dsn or ""] = max(1, limit)
    return _ceiling_cache[dsn or ""]


class ElasticBudget:
    """A worker budget that starts at ``base`` and grows or shrinks with spare capacity."""

    def __init__(self, base: int, ceiling: int, *, db: DbConnections | None = None,
                 cpu: CpuIdle | None = None) -> None:
        self.base = max(1, base)
        self.ceiling = max(self.base, ceiling)
        self.current = self.base
        self.db = db or DbConnections(os.environ.get(DSN_ENV))
        self.cpu = cpu or CpuIdle()
        self.min_idle = _float_env("COLLIMATOR_ELASTIC_MIN_IDLE", 0.25)
        self.spare = max(0, int(_float_env("COLLIMATOR_ELASTIC_SPARE_WORKERS", 4)))
        self.reason = ""

    @classmethod
    def maybe(cls, base: int) -> ElasticBudget | None:
        """An elastic budget when the suite enabled it and the pool may grow past ``base``."""
        if not enabled():
            return None
        ceiling = pool_ceiling()
        return cls(base, ceiling) if ceiling > base else None

    def _step(self) -> int:
        return max(2, self.current // 2)

    def _note(self, reason: str) -> None:
        """Log why the budget is held or cut, once per change of reason."""
        if reason != self.reason:
            log.info("elastic workers: %d/%d, %s", self.current, self.ceiling, reason)
            self.reason = reason

    def update(self, memory_cap: int, running: int) -> int:
        """The next budget, given what memory admits and how many workers are running."""
        idle = self.cpu.sample()
        free_connections = self.db.free()
        step = self._step()
        if memory_cap < self.current:
            # Memory pressure is followed at once, down to what it admits.
            self.current = max(0, memory_cap)
            self._note(f"cut to what memory admits ({memory_cap})")
            return self.current
        if self.current < self.base:
            self.current = min(self.base, memory_cap)
            return self.current
        starved = (free_connections is not None and free_connections < 0) or (
            idle is not None and idle < self.min_idle / 2)
        if starved and self.current > self.base:
            self.current = max(self.base, self.current - step)
            self._note(f"shrinking: cpu idle {idle}, free connections {free_connections}")
            return self.current
        # The caller asks just after a task finished, before refilling its slot, so a
        # fully used budget shows a few short of ``current``.
        if self.current >= self.ceiling:
            blocked = "at ceiling"
        elif running < max(1, (3 * self.current) // 4):
            blocked = f"workers not busy ({running} running)"
        elif idle is None or idle < self.min_idle:
            blocked = f"cpu idle {idle if idle is None else round(idle, 2)} < {self.min_idle}"
        elif free_connections is None or free_connections < 2 * step:  # siblings may grow too
            blocked = f"free connections {free_connections} < {2 * step}"
        elif memory_cap < min(self.ceiling, self.current + step + self.spare):
            blocked = f"memory admits {memory_cap}"
        else:
            blocked = ""
        if blocked:
            self._note("holding: " + blocked)
        else:
            self.current = min(self.ceiling, memory_cap, self.current + step)
            self.reason = ""
        return self.current
