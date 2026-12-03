#!/usr/bin/env python3
"""Continuous memory profile of a nightly run, one TSV row per sample.

    memory_profile.py [--out FILE] [--interval 30] [--service azoth-nightly.service]
                      [--stop-when-inactive 3600]

The pipeline's own watcher logs memory only while the run is under pressure, so a
quiet stage leaves no record. This samples every interval regardless and writes
what the 2026-12-02 out-of-memory kill needed to be explained: host availability,
the ZFS cache, Postgres, the service's cgroup, and the service's processes split
into extraction workers (multiprocessing children) and everything else.

Read-only: it only reads /proc, /sys/fs/cgroup and `systemctl --user show`. Join its
timestamps against the stage banners in the nightly log to get memory per stage.
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

GIB = 2 ** 30
COLUMNS = (
    "epoch", "host_available", "host_free", "host_anon", "host_shmem", "host_cached", "zfs_arc",
    "postgres_cgroup", "svc_anon", "svc_file", "svc_high_events", "svc_oom_kill",
    "worker_n", "worker_sum", "worker_p90", "worker_max", "main_n", "main_sum", "main_max",
)


def read_kv(path: Path) -> dict[str, int]:
    """Parse 'name value' lines (memory.stat, memory.events, arcstats data rows)."""
    values: dict[str, int] = {}
    try:
        for line in path.read_text().splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[-1].lstrip("-").isdigit():
                values[fields[0]] = int(fields[-1])
    except OSError:
        pass
    return values


def meminfo_gib(proc: Path) -> dict[str, float]:
    wanted = {"MemAvailable": "host_available", "MemFree": "host_free", "AnonPages": "host_anon",
              "Shmem": "host_shmem", "Cached": "host_cached"}
    found: dict[str, float] = {}
    try:
        for line in (proc / "meminfo").read_text().splitlines():
            name, _, rest = line.partition(":")
            if name in wanted:
                found[wanted[name]] = int(rest.split()[0]) * 1024 / GIB
    except (OSError, ValueError, IndexError):
        pass
    return found


def cgroup_current_gib(directory: Path) -> float | None:
    try:
        return int((directory / "memory.current").read_text()) / GIB
    except (OSError, ValueError):
        return None


def process_rows(proc: Path, procs_file: Path) -> list[tuple[str, float]]:
    """(role, anonymous GiB) for each process in the service's cgroup."""
    rows = []
    try:
        pids = procs_file.read_text().split()
    except OSError:
        return rows
    for pid in pids:
        try:
            status = (proc / pid / "status").read_text().splitlines()
            anon = next(int(line.split()[1]) for line in status if line.startswith("RssAnon:"))
            command = (proc / pid / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except (OSError, ValueError, StopIteration, IndexError):
            continue  # the process exited between listing and reading
        role = "worker" if "multiprocessing.spawn" in command or "spawn_main" in command else "main"
        rows.append((role, anon / 2 ** 20))
    return rows


def percentile(sorted_values: list[float], fraction: float) -> float:
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * fraction))] if sorted_values else 0.0


def sample(proc: Path, cgroup_root: Path, service_group: Path | None, now: float) -> dict[str, float]:
    row: dict[str, float] = {"epoch": round(now)}
    row.update(meminfo_gib(proc))
    arc = read_kv(proc / "spl/kstat/zfs/arcstats").get("size")
    if arc is not None:
        row["zfs_arc"] = arc / GIB
    postgres = cgroup_current_gib(cgroup_root / "system.slice/postgresql.service")
    if postgres is not None:
        row["postgres_cgroup"] = postgres
    if service_group is not None:
        stat = read_kv(service_group / "memory.stat")
        events = read_kv(service_group / "memory.events")
        row["svc_anon"] = stat.get("anon", 0) / GIB
        row["svc_file"] = stat.get("file", 0) / GIB
        row["svc_high_events"] = events.get("high", 0)
        row["svc_oom_kill"] = events.get("oom_kill", 0)
        by_role: dict[str, list[float]] = {"worker": [], "main": []}
        for role, gib in process_rows(proc, service_group / "cgroup.procs"):
            by_role[role].append(gib)
        for role, values in by_role.items():
            values.sort()
            row[f"{role}_n"] = len(values)
            row[f"{role}_sum"] = sum(values)
            row[f"{role}_max"] = values[-1] if values else 0.0
            if role == "worker":
                row["worker_p90"] = percentile(values, 0.9)
    return row


def service_cgroup(cgroup_root: Path, service: str) -> Path | None:
    result = subprocess.run(["systemctl", "--user", "show", service, "-p", "ControlGroup", "--value"],
                            capture_output=True, text=True)
    group = result.stdout.strip()
    if result.returncode or not group:
        return None
    path = cgroup_root / group.lstrip("/")
    return path if path.is_dir() else None


def format_row(row: dict[str, float]) -> str:
    return "\t".join("" if row.get(c) is None else
                     (str(int(row[c])) if c in ("epoch", "svc_high_events", "svc_oom_kill", "worker_n", "main_n")
                      else f"{row[c]:.2f}") for c in COLUMNS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("out/nightly") / f"memory-profile-{time.strftime('%Y%m%d-%H%M%S')}.tsv")
    parser.add_argument("--interval", type=float, default=30.0)
    parser.add_argument("--service", default="azoth-nightly.service")
    parser.add_argument("--stop-when-inactive", type=float, default=3600.0,
                        help="exit after the service's cgroup has been absent this many seconds (0 = never)")
    parser.add_argument("--proc", type=Path, default=Path("/proc"))
    parser.add_argument("--cgroup-root", type=Path, default=Path("/sys/fs/cgroup"))
    parser.add_argument("--once", action="store_true", help="write one sample and exit")
    args = parser.parse_args()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    fresh = not args.out.exists() or args.out.stat().st_size == 0
    absent_since = None
    with args.out.open("a") as out:
        if fresh:
            out.write("\t".join(COLUMNS) + "\n")
        while True:
            group = service_cgroup(args.cgroup_root, args.service)
            out.write(format_row(sample(args.proc, args.cgroup_root, group, time.time())) + "\n")
            out.flush()
            if args.once:
                return 0
            if group is None:
                absent_since = absent_since or time.monotonic()
                if args.stop_when_inactive and time.monotonic() - absent_since >= args.stop_when_inactive:
                    return 0
            else:
                absent_since = None
            time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
