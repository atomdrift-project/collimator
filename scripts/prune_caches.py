#!/usr/bin/env python3
"""Remove training caches that the current nightly snapshot can never read again.

    prune_caches.py [--dry-run] [--fresh] SNAPSHOT_FILE CHECKPOINT_DIR

Every cache below belongs to one snapshot or one run. SNAPSHOT_FILE was last written
when the current snapshot was taken, so anything last written before it is dead:

  out/cache/experiment/*/matrix_<key>_*   cached feature matrices (all files of a key go together)
  $COLLIMATOR_MATRIX_DISK_DIR/matrix-*    disk-matrix scratch of finished or killed runs
  $COLLIMATOR_VOCAB_TMPDIR/count-*        vocabulary-count scratch of finished or killed runs

and every checkpoint directory beside CHECKPOINT_DIR (earlier snapshots' receipts and
shared vocabularies) is dead whatever its age. Paths any process has open or mapped
are kept. Run from the repository root after the sweep has stopped.

--fresh is for a run that must reread labels (NIGHTLY_FRESH=1). The new snapshot id is
often the old one, because it is the newest *labeled* sample, so an earlier attempt's
caches would answer with the labels of that time. It also removes CHECKPOINT_DIR itself,
every saved corpus pass and scratch directory, and whatever was written in the last
FRESH_DAYS days to the experiment caches (cohorts, matrices, vocabularies) and the
route-feature cache.
"""
import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path

FRESH_DAYS = 7


def open_paths() -> set[str]:
    """Every path a process on this machine has open or mapped."""
    held = set()
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            for fd in (proc / "fd").iterdir():
                try:
                    held.add(os.readlink(fd))
                except OSError:
                    pass
            for line in (proc / "maps").read_text().splitlines():
                parts = line.split(None, 5)
                if len(parts) == 6 and parts[5].startswith("/"):
                    held.add(parts[5].removesuffix(" (deleted)"))
        except OSError:
            pass
    return held


def files(path: Path) -> list[Path]:
    if path.is_dir() and not path.is_symlink():
        return [Path(root, name) for root, _, names in os.walk(path) for name in names]
    return [path]


def newest(paths: list[Path]) -> float:
    # The path itself counts, so a scratch directory created but still empty is new.
    return max(os.lstat(f).st_mtime for p in paths for f in [p, *files(p)])


def size(path: Path) -> int:
    return sum(os.lstat(f).st_size for f in files(path))


def dead(snapshot_file: Path, checkpoint_dir: Path, fresh: bool = False) -> list[list[Path]]:
    """Groups of paths to remove; a group goes only as a whole."""
    cutoff = snapshot_file.stat().st_mtime
    recent = time.time() - FRESH_DAYS * 86400

    def stale(group: list[Path]) -> bool:
        return newest(group) < cutoff or (fresh and newest(group) >= recent)

    groups: dict[str, list[Path]] = {}
    for f in Path("out/cache/experiment").glob("*/matrix_*"):
        if key := re.match(r"matrix_([0-9a-f]+)_", f.name):
            groups.setdefault(f"{f.parent}/{key.group(1)}", []).append(f)
    scratch = [*Path(os.getenv("COLLIMATOR_MATRIX_DISK_DIR", "out/cache/matrix-scratch")).glob("matrix-*"),
               *Path(os.getenv("COLLIMATOR_VOCAB_TMPDIR", "out/cache/vocabulary")).glob("count-*")]
    old = [g for g in groups.values() if stale(g)]
    old += [[p] for p in scratch if fresh or newest([p]) < cutoff]
    current = checkpoint_dir.resolve()
    old += [[d] for d in checkpoint_dir.parent.parent.glob("*/*")
            if d.is_dir() and (fresh or d.resolve() != current)]
    if fresh:
        keyed = [p for pattern in ("corpus_*", "shared_matrix_*", "vocabulary_*")
                 for p in Path("out/cache/experiment").glob(f"*/{pattern}")]
        keyed += Path("out/cache/azoth-route-features").glob("*")
        old += [[p] for p in keyed if newest([p]) >= recent]
        passes = Path(os.getenv("COLLIMATOR_CORPUS_PASS_CACHE_DIR") or "out/cache/corpus-passes")
        old += [[p] for p in passes.glob("*")]
    return old


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--fresh", action="store_true", help="also remove what could repeat old labels")
    parser.add_argument("snapshot_file", type=Path)
    parser.add_argument("checkpoint_dir", type=Path)
    args = parser.parse_args()

    held = open_paths()
    freed = kept = 0
    for group in dead(args.snapshot_file, args.checkpoint_dir, args.fresh):
        names = [str(p.resolve()) for p in group]
        if any(h == n or h.startswith(n + "/") for h in held for n in names):
            kept += 1
            continue
        for path in group:
            freed += size(path)
            if not args.dry_run:
                shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
    verb = "would free" if args.dry_run else "freed"
    print(f"prune_caches: {verb} {freed / 1e9:.0f} GB; kept {kept} group(s) still in use")
    return 0


if __name__ == "__main__":
    sys.exit(main())
