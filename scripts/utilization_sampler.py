#!/usr/bin/env python3
"""Utilization sampler: one TSV row every INTERVAL s while a run is going.

Usage: utilization_sampler.py OUT.tsv [INTERVAL [WATCH_PID]]; exits when WATCH_PID is gone.

Columns: time, cpu busy/iowait/idle %, mem_available_gb, workers (spawned python procs),
worker anon GB sum/max/median, top worker pid, postgres connections total/active,
load1. Read-only; safe to run beside anything.
"""
import os, sys, time, statistics, glob

OUT, INTERVAL = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 10
WATCH = int(sys.argv[3]) if len(sys.argv) > 3 else 0
DSN = os.environ.get("SAMPLER_DSN", "postgres://hopper@localhost:5432/hopper")

def cpu():
    f = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    return f[3], f[4], sum(f[:8])

def mem_avail():
    for l in open("/proc/meminfo"):
        if l.startswith("MemAvailable"):
            return int(l.split()[1]) / 2**20

def workers():
    rows = []
    for d in glob.glob("/proc/[0-9]*"):
        try:
            cmd = open(d + "/cmdline", "rb").read()
            if b"multiprocessing.spawn" not in cmd or b"python" not in cmd:
                continue
            for l in open(d + "/status"):
                if l.startswith("RssAnon:"):
                    rows.append((int(l.split()[1]) / 2**20, int(d.rsplit("/", 1)[1])))
        except OSError:
            pass
    return rows

def pg():
    try:
        import psycopg
        with psycopg.connect(DSN, connect_timeout=3, autocommit=True) as c:
            return c.execute("select count(*), count(*) filter (where state='active') from pg_stat_activity").fetchone()
    except Exception:
        return (-1, -1)

with open(OUT, "w", buffering=1) as out:
    out.write("time\tbusy%\tiowait%\tidle%\tmem_avail_gb\tworkers\tanon_sum_gb\tanon_max_gb\tanon_med_gb\ttop_pid\tpg_total\tpg_active\tload1\n")
    prev = cpu(); pi = None
    while not WATCH or os.path.exists(f"/proc/{WATCH}"):
        time.sleep(INTERVAL)
        now = cpu(); (idle, iow, tot), (pidle, piow, ptot) = now, prev; prev = now
        d = max(1, tot - ptot)
        w = sorted(workers(), reverse=True)
        sizes = [x[0] for x in w] or [0.0]
        total, active = pg()
        out.write("\t".join(map(str, [time.strftime("%H:%M:%S"), round(100 * (1 - (idle + iow - pidle - piow) / d), 1),
            round(100 * (iow - piow) / d, 1), round(100 * (idle - pidle) / d, 1), round(mem_avail(), 1), len(w),
            round(sum(sizes), 1), round(max(sizes), 2), round(statistics.median(sizes), 2), w[0][1] if w else 0,
            total, active, os.getloadavg()[0]])) + "\n")
