"""A local copy of what collimator reads from hopper, for a run to read instead.

A nightly used to read hopper's PostgreSQL in every stage: listing the corpus
(about 2.5 h on 2026-12-13, mostly idle), then fetching each row's reports
about seven times over. Each read was a random row and TOAST lookup, one at a
time per backend, on the ZFS pool hopper itself runs on, so the machine waited
on single reads for hours.

``sync`` is the one stage that reads PostgreSQL. At one pinned snapshot it
copies every labeled sample, and every file of the archives among them, with
their atomscan reports, into one SQLite file on local disk, in id order. It
adds a narrow ``corpus`` table: one row per labeled sample with what a corpus
pass reads from its report (data.report_facts), computed here once, so listing
reads no report at all. Every other table keeps hopper's shape, and data.py
reads the mirror as it reads any SQLite hopper database.

The mirror is built under a temporary name and renamed into place when
complete, and never changes afterwards: readers open it immutable.

What it holds, as data.py reads it:

  samples    every labeled sample up to the pin, and every file data._members
             lists under one that hopper scanned on its own (the same walk).
  verdicts   atomscan's verdict of each (scanner 1 only), report last.
  scans      which of them hopper scanned on its own.
  contents   their archive listings (arrays as JSON text, as SQLite spells them).
  locations  each one's newest location, the one data.py picks.
  corpus     the labeled ones with an atomscan verdict, and report facts.
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path
from typing import Any

import numpy as np

from . import data

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE samples (
    id INTEGER PRIMARY KEY, sha256 BLOB NOT NULL, size_bytes INTEGER, file_type TEXT,
    label TEXT NOT NULL, label_source TEXT);
CREATE TABLE verdicts (
    sample_id INTEGER PRIMARY KEY, scanner_id INTEGER NOT NULL, formed_at TEXT, outcome TEXT,
    class TEXT, fires_at INTEGER, ruleset TEXT, digest BLOB, summary TEXT, detail BLOB);
CREATE TABLE scans (
    sample_id INTEGER PRIMARY KEY, scanned_at TEXT, ruleset TEXT, engine TEXT, flagged INTEGER);
CREATE TABLE contents (
    parent_id INTEGER PRIMARY KEY, listed_at TEXT, child_ids TEXT NOT NULL, paths TEXT NOT NULL);
CREATE TABLE locations (
    sample_id INTEGER PRIMARY KEY, path TEXT NOT NULL, source TEXT, feed TEXT, mtime TEXT, seen_at TEXT);
CREATE TABLE corpus (
    id INTEGER PRIMARY KEY, sha256 BLOB NOT NULL, label TEXT NOT NULL, label_source TEXT,
    file_type TEXT, scanned INTEGER NOT NULL, usable INTEGER NOT NULL, readable INTEGER NOT NULL,
    stub INTEGER NOT NULL, filler INTEGER NOT NULL, risk INTEGER NOT NULL, detail_bytes INTEGER);
CREATE TABLE mirror_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
_TABLES = ("samples", "verdicts", "scans", "contents", "locations", "corpus")
# Built after the rows are in: a route's pass reads corpus_route; lookup_sample reads sha256.
# No index on label: nearly every row is bad or good, and SQLite took one over
# corpus_route, walking all 66M rows for a route's pass (12 s, not 0.2).
_INDEXES = (
    "CREATE INDEX corpus_route ON corpus (file_type, id)",
    "CREATE UNIQUE INDEX samples_sha256 ON samples (sha256)",
)
# Most reports fit one page, so a row is one read and a corpus pass reads no report.
_PAGE_SIZE = 16384
SUFFIX = ".mirror.sqlite"
_UNIVERSE_RANGES = 256
_COPY_CHUNK = 400_000  # ids per copy task: one shard file each
_QUERY_IDS = 5_000  # ids per PostgreSQL array


def _text(value: Any) -> str | None:
    """A timestamp, enum or other scalar as text, as str() renders what psycopg returns."""
    return None if value is None else str(value)


def _array(value: Any) -> list[Any]:
    """An array as psycopg returns it, or as SQLite spells one (JSON text)."""
    return json.loads(value) if isinstance(value, str) else list(value)


def _json(value: Any) -> str | None:
    """jsonb as psycopg returns it (decoded), or JSON text, as JSON text."""
    return value if value is None or isinstance(value, str) else json.dumps(value, sort_keys=True)


# The sync's only links to PostgreSQL, apart from its SQL.


def _source(dsn: str, snapshot: str | None = None) -> Any:
    """One read-only connection, at ``snapshot`` when given."""
    return data._connect(dsn, repeatable_read=True, snapshot=snapshot)  # noqa: SLF001


def _export(owner: Any, max_id: int) -> tuple[str, list[int]]:
    """Export ``owner``'s snapshot for the workers; cut the labeled ids into ranges."""
    owner.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
    snapshot = owner.execute("SELECT pg_export_snapshot()").fetchone()[0]
    return snapshot, data._corpus_range_bounds(owner, max_id, _UNIVERSE_RANGES)  # noqa: SLF001


def _pool(workers: int) -> Any:
    from .worker_guard import exit_with_parent  # noqa: PLC0415

    return ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                               initializer=exit_with_parent)


def _create(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute(f"PRAGMA page_size = {_PAGE_SIZE}")
    conn.execute("PRAGMA journal_mode = OFF")
    conn.execute("PRAGMA synchronous = OFF")
    conn.execute("PRAGMA locking_mode = EXCLUSIVE")
    conn.executescript(SCHEMA)
    return conn


# --- phase 1: which files ----------------------------------------------------


def _universe_range(task: tuple[str, str, int, int]) -> tuple[bytes, bytes]:
    """One id range's labeled samples, and every file listed under its scanned ones."""
    dsn, snapshot, low, high = task
    with _source(dsn, snapshot) as conn:
        rows = conn.execute(
            "SELECT s.id, sc.sample_id IS NOT NULL AND v.outcome = 'ok' AND v.detail IS NOT NULL"
            " FROM samples s JOIN verdicts v ON v.sample_id = s.id AND v.scanner_id = %s"
            " LEFT JOIN scans sc ON sc.sample_id = s.id"
            " WHERE s.label IN ('bad', 'good') AND s.id > %s AND s.id <= %s",
            (data.ATOMSCAN, low, high),
        ).fetchall()
        labeled = np.fromiter((row_id for row_id, _ in rows), dtype=np.int64, count=len(rows))
        roots = [int(row_id) for row_id, rooted in rows if rooted]
        tree = data._members(conn, roots) if roots else {}  # noqa: SLF001
    members = np.fromiter(
        (fid for entries in tree.values() for fid, _p, _d, _r in entries[1:]), dtype=np.int64,
    )
    return labeled.tobytes(), np.unique(members).tobytes()


# --- phase 2: copy ---------------------------------------------------------------


def _copy_chunk(task: tuple[str, str, Path, bytes]) -> tuple[Path, dict[str, int]]:
    """Copy one chunk of ids into a shard file of its own."""
    dsn, snapshot, shard, raw_ids = task
    ids = np.frombuffer(raw_ids, dtype=np.int64).tolist()
    counts = dict.fromkeys(_TABLES, 0)
    shard.unlink(missing_ok=True)
    out = _create(shard)
    out.execute("BEGIN")
    try:
        with _source(dsn, snapshot) as conn:
            for part in data._chunks(ids, _QUERY_IDS):  # noqa: SLF001
                _copy_ids(conn, out, part, counts)
        out.execute("COMMIT")
    finally:
        out.close()
    return shard, counts


def _copy_ids(conn: Any, out: sqlite3.Connection, ids: list[int], counts: dict[str, int]) -> None:
    samples = {}
    for row_id, sha256, size, file_type, label, source in conn.execute(
        "SELECT id, sha256, size_bytes, file_type, label::text, label_source FROM samples"
        " WHERE id = ANY(%s) ORDER BY id", (ids,),
    ):
        samples[int(row_id)] = (int(row_id), bytes(sha256), size, file_type, label, source)
    out.executemany("INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?)", samples.values())
    counts["samples"] += len(samples)

    scanned = set()
    rows = []
    for row_id, scanned_at, ruleset, engine, flagged in conn.execute(
        "SELECT sample_id, scanned_at, ruleset, engine, flagged FROM scans WHERE sample_id = ANY(%s)"
        " ORDER BY sample_id", (ids,),
    ):
        scanned.add(int(row_id))
        rows.append((int(row_id), _text(scanned_at), ruleset, engine, int(bool(flagged))))
    out.executemany("INSERT INTO scans VALUES (?, ?, ?, ?, ?)", rows)
    counts["scans"] += len(rows)

    verdicts, corpus = [], []
    for (row_id, scanner, formed_at, outcome, klass, fires_at, ruleset, digest, summary,
         detail) in conn.execute(
        "SELECT sample_id, scanner_id, formed_at, outcome::text, class::text, fires_at, ruleset,"
        " digest, summary, detail FROM verdicts WHERE scanner_id = %s AND sample_id = ANY(%s)"
        " ORDER BY sample_id", (data.ATOMSCAN, ids),
    ):
        rid = int(row_id)
        detail = None if detail is None else bytes(detail)
        verdicts.append((
            rid, int(scanner), _text(formed_at), outcome, klass, fires_at, ruleset,
            None if digest is None else bytes(digest),
            _json(summary), detail,
        ))
        sample = samples.get(rid)
        if sample is None or sample[4] not in ("bad", "good"):
            continue
        usable = outcome == "ok" and detail is not None
        readable, stub, filler, risk = data.report_facts(detail) if detail is not None else (False, False, False, 0)
        corpus.append((
            rid, sample[1], sample[4], sample[5], sample[3], int(rid in scanned), int(usable),
            int(readable), int(stub), int(filler), int(risk), None if detail is None else len(detail),
        ))
    out.executemany("INSERT INTO verdicts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", verdicts)
    out.executemany("INSERT INTO corpus VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", corpus)
    counts["verdicts"] += len(verdicts)
    counts["corpus"] += len(corpus)
    del verdicts

    rows = [
        (int(parent), _text(listed_at), json.dumps([int(c) for c in _array(child_ids)]),
         json.dumps(_array(paths)))
        for parent, listed_at, child_ids, paths in conn.execute(
            "SELECT parent_id, listed_at, child_ids, paths FROM contents WHERE parent_id = ANY(%s)"
            " ORDER BY parent_id", (ids,),
        )
    ]
    out.executemany("INSERT INTO contents VALUES (?, ?, ?, ?)", rows)
    counts["contents"] += len(rows)

    # The location data.py reads: the newest by seen_at, then the first path.
    rows = [
        (int(row_id), path, source, feed, _text(mtime), _text(seen_at))
        for row_id, path, source, feed, mtime, seen_at in conn.execute(
            "SELECT DISTINCT ON (sample_id) sample_id, path, source, feed, mtime, seen_at"
            " FROM locations WHERE sample_id = ANY(%s) ORDER BY sample_id, seen_at DESC, path",
            (ids,),
        )
    ]
    out.executemany("INSERT INTO locations VALUES (?, ?, ?, ?, ?, ?)", rows)
    counts["locations"] += len(rows)


# --- the whole sync ------------------------------------------------------------


def mirror_path(directory: Path, max_id: int) -> Path:
    return directory / f"hopper-{max_id}{SUFFIX}"


def sync(dsn: str, directory: Path, max_id: int, workers: int = 48) -> Path:
    """Build the mirror of ``dsn`` at pin ``max_id`` in ``directory``; return its path.

    An existing complete mirror of the same pin is kept as it is.
    """
    if max_id <= 0:
        raise ValueError("sync needs a pinned max_id")
    final = mirror_path(directory, max_id)
    if final.exists():
        log.info("mirror %s exists; keeping it", final)
        return final
    build = directory / f"build-{max_id}"
    shutil.rmtree(build, ignore_errors=True)
    build.mkdir(parents=True)
    started = time.monotonic()
    with _source(dsn) as owner:
        # Every worker reads this one snapshot, whatever hopper writes meanwhile.
        snapshot, bounds = _export(owner, max_id)
        with _pool(workers) as pool:
            labeled_parts, member_parts = [], []
            tasks = [(dsn, snapshot, low, high) for low, high in itertools.pairwise(bounds)]
            for labeled, members in pool.map(_universe_range, tasks):
                labeled_parts.append(np.frombuffer(labeled, dtype=np.int64))
                member_parts.append(np.frombuffer(members, dtype=np.int64))
            labeled = np.concatenate(labeled_parts)
            universe = np.unique(np.concatenate([labeled, *member_parts]))
            log.info("mirror %d: %d labeled samples, %d files in all (%.0fs)",
                     max_id, len(labeled), len(universe), time.monotonic() - started)
            del labeled_parts, member_parts

            size = max(1, min(_COPY_CHUNK, -(-len(universe) // (8 * workers))))
            chunks = [universe[i:i + size] for i in range(0, len(universe), size)]
            shards = [build / f"shard-{i:05d}.sqlite" for i in range(len(chunks))]
            copy_started = time.monotonic()
            totals = dict.fromkeys(_TABLES, 0)
            final_tmp = build / "hopper.sqlite"
            merged = _create(final_tmp)
            # The corpus rows gather in a file of their own and go in last, so the
            # table every pass walks is contiguous. Merged shard by shard among the
            # reports, its 7.6 GB spanned all 450 GB: one listing took 7 minutes.
            corpus_build = build / "corpus.sqlite"
            corpus = _create(corpus_build)
            done: dict[int, Path] = {}
            futures: dict[Any, int] = {}
            pending: set[Any] = set()
            submitted = next_index = 0
            # Shards wait on disk until every earlier one is merged: at most 2x workers
            # of them, so the copy never holds much more disk than the mirror itself.
            window = 2 * workers
            while next_index < len(chunks):
                while submitted < len(chunks) and submitted < next_index + window:
                    future = pool.submit(_copy_chunk, (dsn, snapshot, shards[submitted],
                                                       chunks[submitted].tobytes()))
                    futures[future] = submitted
                    pending.add(future)
                    submitted += 1
                finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in finished:
                    shard, counts = future.result()
                    done[futures[future]] = shard
                    for name, count in counts.items():
                        totals[name] += count
                # Append shards in id order as they become available.
                while next_index in done:
                    _append(merged, corpus, done.pop(next_index))
                    next_index += 1
                    if next_index % 25 == 0 or next_index == len(chunks):
                        log.info("mirror %d: %d of %d chunks copied (%.0fs)",
                                 max_id, next_index, len(chunks), time.monotonic() - copy_started)
    corpus.close()
    merged.execute("ATTACH DATABASE ? AS staged", (str(corpus_build),))
    merged.execute("INSERT INTO main.corpus SELECT * FROM staged.corpus")
    merged.execute("DETACH DATABASE staged")
    corpus_build.unlink()
    for statement in _INDEXES:
        merged.execute(statement)
    meta = {
        "revision": uuid.uuid4().hex, "max_id": str(max_id), "source": dsn,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "counts": json.dumps(totals),
    }
    merged.executemany("INSERT INTO mirror_meta VALUES (?, ?)", meta.items())
    # Statistics for the one table read by anything but its key, counted in full:
    # sampled, corpus_route looked as unselective as a whole-table scan.
    merged.execute("ANALYZE corpus")
    merged.close()
    os.replace(final_tmp, final)
    shutil.rmtree(build, ignore_errors=True)
    log.info("mirror %d: %s in %.0fs: %s", max_id, final, time.monotonic() - started, totals)
    return final


def _append(merged: sqlite3.Connection, corpus: sqlite3.Connection, shard: Path) -> None:
    """Append one shard's rows; shards come in id order, so every insert is an append."""
    for target, tables in ((merged, [t for t in _TABLES if t != "corpus"]), (corpus, ["corpus"])):
        target.execute("ATTACH DATABASE ? AS shard", (str(shard),))
        try:
            target.execute("BEGIN")
            for table in tables:
                target.execute(f"INSERT INTO main.{table} SELECT * FROM shard.{table}")  # noqa: S608
            target.execute("COMMIT")
        finally:
            target.execute("DETACH DATABASE shard")
    shard.unlink()


def build_documents(path: Path, threads: int | None = None) -> Path:
    """Parse every file of mirror ``path`` once into its document store; return the store.

    The store sits beside the mirror (rust_extract.documents_for) and records the
    mirror's revision, so it is read only with the mirror it was made from. An
    existing store of this very mirror is kept.
    """
    from . import rust_extract  # noqa: PLC0415

    store = Path(str(path) + rust_extract.DOCUMENTS_SUFFIX)
    built = revision(path)
    if built is None:
        raise ValueError(f"{path} is not a mirror")
    executable = rust_extract.binary()
    if executable is None:
        raise FileNotFoundError("collimator-extract-rows is not built: run `make rust`")
    if rust_extract.documents_for(path) is not None:
        # A store this build cannot read, or one an older build left files of unread.
        check = subprocess.run([executable, "check-documents", str(store)], capture_output=True, text=True)
        if check.returncode == 0:
            log.info("documents %s exist; keeping them", store)
            return store
        log.info("documents %s are another build's (%s); rebuilding", store, check.stderr.strip()[-300:])
    partial = Path(str(store) + ".build")
    shutil.rmtree(partial, ignore_errors=True)
    shutil.rmtree(store, ignore_errors=True)
    partial.mkdir(parents=True)
    started = time.monotonic()
    command = [executable, "build-documents", str(path), str(partial)]
    if threads:
        command += ["--threads", str(threads)]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    (partial / "revision").write_text(built + "\n")
    os.replace(partial, store)
    log.info("documents %s in %.0fs: %s", store, time.monotonic() - started, result.stdout.strip())
    return store


def prune(directory: Path, keep: Path) -> None:
    """Remove every mirror, its documents, and every build in ``directory`` but ``keep``'s."""
    kept = {keep.resolve(), Path(str(keep) + ".documents").resolve()}
    for old in itertools.chain(directory.glob(f"hopper-*{SUFFIX}"), directory.glob(f"hopper-*{SUFFIX}.documents*"),
                               directory.glob("build-*")):
        if old.resolve() in kept:
            continue
        log.info("removing old mirror %s", old)
        if old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
        else:
            old.unlink(missing_ok=True)


def _meta(path: Path | str, key: str) -> str | None:
    if not str(path).endswith(SUFFIX):
        return None
    with sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True) as conn:
        row = conn.execute("SELECT value FROM mirror_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row[0])


def revision(path: Path | str) -> str | None:
    """A mirror's build revision, or None for a SQLite file that is not one."""
    return data.mirror_revision(path)


def live_dsn(db: Path | str) -> str:
    """The PostgreSQL ``db`` reads from: itself, or the source a mirror was copied from.

    For the few questions a mirror cannot answer, such as the unlabeled population.
    """
    return str(db) if data._is_pg(db) else (_meta(db, "source") or str(db))  # noqa: SLF001


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", required=True, help="hopper's PostgreSQL DSN")
    parser.add_argument("--max-id", type=int, required=True, help="the run's pinned snapshot max_id")
    parser.add_argument("--dir", type=Path, default=Path("out/mirror"))
    parser.add_argument("--workers", type=int, default=int(os.getenv("COLLIMATOR_MIRROR_WORKERS", "48")))
    parser.add_argument("--prune", action="store_true", help="remove every other mirror first")
    parser.add_argument("--rebuild", action="store_true",
                        help="copy again even if a mirror of this pin exists (labels may have moved)")
    parser.add_argument("--documents", action="store_true",
                        help="also parse every file once into the mirror's document store")
    args = parser.parse_args(argv)
    if not data._is_pg(args.db):  # noqa: SLF001
        parser.error("--db must be hopper's PostgreSQL: a mirror copies from one")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    target = mirror_path(args.dir, args.max_id)
    if args.rebuild:
        target.unlink(missing_ok=True)
    if args.prune:
        # Before the copy: an older pin's mirror is never read again, and both may not fit.
        prune(args.dir, target)
    path = sync(args.db, args.dir, args.max_id, args.workers)
    if args.documents:
        build_documents(path)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
