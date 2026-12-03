"""memory_profile.py samples a run's memory from /proc and cgroups without touching either."""
import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "memory_profile.py"
spec = importlib.util.spec_from_file_location("memory_profile", SCRIPT)
profile = importlib.util.module_from_spec(spec)
sys.modules["memory_profile"] = profile
spec.loader.exec_module(profile)

GIB = 2 ** 30


def _process(proc: Path, pid: int, command: str, anon_kib: int) -> None:
    (proc / str(pid)).mkdir(parents=True)
    (proc / str(pid) / "status").write_text(f"Name:\tpython\nRssAnon:\t{anon_kib} kB\nRssFile:\t99 kB\n")
    (proc / str(pid) / "cmdline").write_bytes(command.replace(" ", "\0").encode())


def _tree(tmp_path: Path):
    proc, cgroups = tmp_path / "proc", tmp_path / "cgroup"
    proc.mkdir()
    (proc / "meminfo").write_text("MemTotal: 263192576 kB\nMemFree: 2097152 kB\nMemAvailable: 6291456 kB\n"
                                  "Cached: 4194304 kB\nShmem: 1048576 kB\nAnonPages: 8388608 kB\n")
    (proc / "spl/kstat/zfs").mkdir(parents=True)
    (proc / "spl/kstat/zfs/arcstats").write_text("13 1 0x01 98 4704 1 2\nname type data\nsize 4 3221225472\nc_max 4 6442450944\n")
    service = cgroups / "svc"
    service.mkdir(parents=True)
    (service / "memory.stat").write_text(f"anon {10 * GIB}\nfile {2 * GIB}\nkernel 1\n")
    (service / "memory.events").write_text("low 0\nhigh 7\nmax 0\noom 0\noom_kill 1\n")
    (cgroups / "system.slice/postgresql.service").mkdir(parents=True)
    (cgroups / "system.slice/postgresql.service/memory.current").write_text(str(3 * GIB))
    _process(proc, 11, "python -c from multiprocessing.spawn import spawn_main", 2 * 2 ** 20)
    _process(proc, 12, "python -c from multiprocessing.spawn import spawn_main", 6 * 2 ** 20)
    _process(proc, 13, "python scripts/azoth_oof_score_routes.py", 1 * 2 ** 20)
    (service / "cgroup.procs").write_text("11\n12\n13\n99\n")  # 99 exited before it could be read
    return proc, cgroups, service


def test_a_sample_splits_workers_from_the_main_processes(tmp_path):
    proc, cgroups, service = _tree(tmp_path)
    row = profile.sample(proc, cgroups, service, 1000.4)
    assert row["host_available"] == 6 and row["host_free"] == 2 and row["host_anon"] == 8
    assert row["zfs_arc"] == 3 and row["postgres_cgroup"] == 3
    assert row["svc_anon"] == 10 and row["svc_file"] == 2
    assert row["svc_high_events"] == 7 and row["svc_oom_kill"] == 1
    assert (row["worker_n"], row["worker_sum"], row["worker_max"], row["worker_p90"]) == (2, 8, 6, 6)
    assert (row["main_n"], row["main_sum"], row["main_max"]) == (1, 1, 1)


def test_missing_pieces_leave_blanks_instead_of_failing(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    row = profile.sample(proc, tmp_path / "cgroup", None, 5.0)
    assert row == {"epoch": 5}
    fields = profile.format_row(row).split("\t")
    assert len(fields) == len(profile.COLUMNS) and fields[0] == "5" and set(fields[1:]) == {""}


def test_rows_line_up_with_the_header(tmp_path):
    proc, cgroups, service = _tree(tmp_path)
    fields = profile.format_row(profile.sample(proc, cgroups, service, 1000.0)).split("\t")
    named = dict(zip(profile.COLUMNS, fields))
    assert named["worker_n"] == "2" and named["svc_oom_kill"] == "1" and named["worker_sum"] == "8.00"


def test_the_command_line_writes_a_header_once_and_appends(tmp_path, monkeypatch):
    proc, cgroups, service = _tree(tmp_path)
    monkeypatch.setattr(profile, "service_cgroup", lambda root, name: service)
    out = tmp_path / "out" / "profile.tsv"
    for _ in range(2):
        monkeypatch.setattr(sys, "argv", ["memory_profile.py", "--once", "--out", str(out),
                                          "--proc", str(proc), "--cgroup-root", str(cgroups)])
        assert profile.main() == 0
    lines = out.read_text().splitlines()
    assert lines[0].split("\t") == list(profile.COLUMNS) and len(lines) == 3
