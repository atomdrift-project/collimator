#!/usr/bin/env python3
"""Remove legacy model data that no nightly or gate can read again.

    prune_legacy_models.py [--apply] [--out out] [--snapshot ID] [--min-age-days 7]

Dry run unless --apply. Run from the repository root after a nightly has finished;
it refuses while a nightly or autocollie sweep holds its lock. Four kinds of data go:

  superseded runs   out/models/azoth-runs/* other than the run out/models/azoth points
                    at and the run azoth-last-built was copied from
  stray bundles     directories directly under out/models that nothing names and
                    that have not been written for --min-age-days
  stale routes      the model directory of every route directory in the live bundle
                    and both fold bundles that its own specialists.json no longer
                    lists (routes dropped from training), and its cached route
                    feature matrices at any snapshot
  dead matrices     cached route feature matrices of a snapshot other than the
                    current one (out/nightly/resume/snapshot during a run, else
                    last-completed-snapshot, or --snapshot); every file of one
                    matrix goes together

Kept whatever their age: the live bundle, azoth-last-built, the fold bundles the next
train reuses, azoth_low_water_mark (autocollie's pinned regression reference), and
any path a process has open. Paths are never followed through symlinks.
"""
import argparse
import fcntl
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prune_caches import open_paths, size  # noqa: E402

# Directly under out/models. Anything else older than --min-age-days is a stray.
KEEP_BUNDLES = {
    "azoth",                  # the live bundle (a symlink into azoth-runs)
    "azoth-runs",             # pruned entry by entry, below
    "azoth-last-built",       # shipped by `make azoth-deploy-last-built`
    "azoth.oof-fold-a",       # fold bundles: rewritten by the next train, read by resume
    "azoth.oof-fold-b",
    "azoth_low_water_mark",   # autocollie's pinned reference for its regression gate
}
LOCKS = ("out/nightly.lock", "out/nightly-autocollie.lock")
MATRIX = re.compile(r"^(?P<route>.+)-(?P<snapshot>\d{8,})-(?P<key>[0-9a-f]+-[0-9a-f]+)\.")


def held_lock() -> str | None:
    """The first lock file another process holds, or None."""
    for name in LOCKS:
        try:
            fd = os.open(name, os.O_RDONLY)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return name
        finally:
            os.close(fd)
    return None


def current_snapshot(override: str | None) -> str | None:
    """The snapshot whose caches stay, or None when no file names one.

    nightly.sh writes "<db identity> <max_id>" to <state>/snapshot when it pins a
    snapshot and renames it to last-completed-snapshot when the run succeeds, so
    between runs only the latter exists. Never guess: a wrong id deletes live matrices.
    """
    if override:
        return override
    state = Path(os.environ.get("NIGHTLY_STATE_DIR", "out/nightly/resume"))
    for name in ("snapshot", "last-completed-snapshot"):
        try:
            fields = (state / name).read_text().split()
        except FileNotFoundError:
            continue
        if fields:
            return fields[-1]
    return None


def stale_routes(root: Path) -> set[str]:
    """Route directories under ``root`` that its specialists.json does not list.

    A bundle without a readable summary has no authority to call anything stale.
    """
    try:
        rows = json.loads((root / "specialists.json").read_text())["results"]
    except (FileNotFoundError, KeyError, ValueError):
        return set()
    listed = {"general"}
    for row in rows:
        if row.get("kind") in ("filegroup", "filetype"):
            listed.add(f"{row['kind']}s/{row['name']}")
    found = {
        f"{group}/{path.name}"
        for group in ("filegroups", "filetypes")
        if (root / group).is_dir()
        for path in (root / group).iterdir()
        if path.is_dir() and not path.is_symlink()
    }
    return found - listed if listed - {"general"} else set()


def kept_runs(models: Path) -> set[Path]:
    """Run directories that must stay: what the live bundle and last-built came from."""
    keep = set()
    live = models / "azoth"
    if live.is_symlink() or live.exists():
        keep.add(live.resolve())
    info = models / "azoth-last-built" / "info"
    if info.is_file():
        for line in info.read_text().splitlines():
            if line.startswith("source:"):
                keep.add(Path(line.split(":", 1)[1].strip()).resolve())
    return keep


def plan(out: Path, snapshot: str, min_age_days: float, now: float) -> list[tuple[str, list[Path]]]:
    """(reason, paths) groups; each group is removed or kept as a whole."""
    models, cache = out / "models", out / "cache" / "azoth-route-features"
    groups: list[tuple[str, list[Path]]] = []

    runs = models / "azoth-runs"
    keep = kept_runs(models)
    if runs.is_dir():
        for run in sorted(runs.iterdir()):
            if run.resolve() not in keep:
                groups.append(("superseded run", [run]))

    cutoff = now - min_age_days * 86400
    if models.is_dir():
        for entry in sorted(models.iterdir()):
            if entry.name in KEEP_BUNDLES or entry.is_symlink():
                continue
            newest = max(os.lstat(p).st_mtime for p in [entry, *entry.rglob("*")])
            if newest < cutoff:
                groups.append(("stray bundle", [entry]))

    stale: set[str] = set()
    for root in (models / "azoth", models / "azoth.oof-fold-a", models / "azoth.oof-fold-b"):
        for route in sorted(stale_routes(root)):
            groups.append(("stale route", [root / route]))
            stale.add(route)
    prefixes = {r.replace("/", "_") for r in stale}

    matrices: dict[tuple[str, str, str], list[Path]] = {}
    if cache.is_dir():
        for f in sorted(cache.iterdir()):
            if m := MATRIX.match(f.name):
                matrices.setdefault((m["route"], m["snapshot"], m["key"]), []).append(f)
    for (route, snap, _), files in matrices.items():
        if route in prefixes:
            groups.append(("stale route cache", files))
        elif snap != snapshot:
            groups.append(("dead matrix", files))
    return groups


def remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="delete; the default only reports")
    parser.add_argument("--out", type=Path, default=Path("out"))
    parser.add_argument("--snapshot", help="snapshot id whose caches stay (default: the pinned one)")
    parser.add_argument("--min-age-days", type=float, default=7.0)
    args = parser.parse_args()

    if name := held_lock():
        print(f"prune_legacy_models: {name} is held; a run is active. Try again when it ends.", file=sys.stderr)
        return 1
    snapshot = current_snapshot(args.snapshot)
    if snapshot is None:
        print("prune_legacy_models: no pinned or last-completed snapshot under "
              f"{os.environ.get('NIGHTLY_STATE_DIR', 'out/nightly/resume')}; pass --snapshot ID",
              file=sys.stderr)
        return 1
    held = open_paths()
    totals: dict[str, list[int]] = {}
    for reason, paths in plan(args.out, snapshot, args.min_age_days, time.time()):
        names = [str(p.resolve()) for p in paths]
        if any(h == n or h.startswith(n + "/") for h in held for n in names):
            totals.setdefault(f"{reason} (in use, kept)", [0, 0])[0] += 1
            continue
        freed = sum(size(p) for p in paths)
        label = paths[0] if len(paths) == 1 else f"{paths[0].name} (+{len(paths) - 1} files)"
        print(f"  {'rm' if args.apply else 'would rm'} {reason}: {label}  {freed / 1e9:.2f} GB")
        if args.apply:
            for p in paths:
                remove(p)
        entry = totals.setdefault(reason, [0, 0])
        entry[0] += 1
        entry[1] += freed
    verb = "freed" if args.apply else "would free"
    for reason, (count, freed) in sorted(totals.items()):
        print(f"prune_legacy_models: {reason}: {count} group(s), {verb} {freed / 1e9:.1f} GB")
    print(f"prune_legacy_models: {verb} {sum(v[1] for v in totals.values()) / 1e9:.1f} GB in total"
          f" (snapshot {snapshot} kept)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
