#!/usr/bin/env python3
"""Replay multiple model routes while keeping each route's candidates in order."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys


def read_plan(path: Path) -> dict[str, list[tuple[str, str]]]:
    routes: dict[str, list[tuple[str, str]]] = {}
    with path.open() as stream:
        for line in stream:
            key, route, idea = line.rstrip("\n").split("\t", 2)
            if not re.fullmatch(r"[0-9a-f]{16}", key) or not route:
                raise ValueError(f"Invalid replay plan row for {key!r}")
            routes.setdefault(route, []).append((key, idea))
    return routes


def replay_route(route: str, candidates: list[tuple[str, str]], command: list[str], logs: Path) -> None:
    recorder = Path(__file__).with_name("autocollie_record_replay.py")
    for key, idea in candidates:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%f")
        log_path = logs / f"{stamp}-{key}.log"
        print(f"Starting {route} {key} ({idea}). Log {log_path}", flush=True)
        with log_path.open("x") as log:
            result = subprocess.run([*command, f"KEY={key}"], stdout=log, stderr=subprocess.STDOUT)
        print(f"Finished {route} {key} with exit status {result.returncode}", flush=True)
        recorded = subprocess.run([sys.executable, str(recorder), "--auto-detect", "--key", key,
                                   "--route", route, "--promote-log", str(log_path), "--confirm-log", str(log_path)])
        if recorded.returncode:
            print(f"Could not record {route} {key}. See {log_path}", file=sys.stderr, flush=True)


def run_plan(path: Path, concurrency: int, command: list[str], logs: Path) -> None:
    routes = read_plan(path)
    logs.mkdir(parents=True, exist_ok=True)
    print(f"Replaying up to {concurrency} model routes at a time", flush=True)
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        jobs = [executor.submit(replay_route, route, runs, command, logs) for route, runs in routes.items()]
        for job in jobs:
            job.result()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.concurrency < 1:
        parser.error("a replay command and positive concurrency are required")
    run_plan(args.plan, args.concurrency, command, Path("out/autocollie/replays"))


if __name__ == "__main__":
    main()
