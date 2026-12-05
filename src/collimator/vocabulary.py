"""Exact document frequencies with a bounded write cache and disk overflow.

N-grams use packed token IDs rather than repeating long taxonomy paths in every
SQLite key. Workers own disjoint documents; their files are merged by token
identity. No frequency counts are discarded under memory pressure.
"""

from __future__ import annotations

from .profiling import event, profile, timed

import heapq
import hashlib
import json
import logging
import os
import sqlite3
import struct
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from itertools import chain, combinations, islice, repeat
from math import comb
import multiprocessing
from pathlib import Path
import tempfile
import uuid

_SIGNATURE_REDUCE_KEYS = 262_144
_PARALLEL_MATERIALIZE_KEYS = 1_000_000


def _token_hash(token: str) -> int:
    return int.from_bytes(hashlib.blake2s(token.encode(), digest_size=4).digest(), "big")


def _ids(key: bytes) -> tuple[int, ...]:
    return struct.unpack(f">{len(key) // 4}I", key)


def _name(key: bytes, tokens: dict[int, str]) -> str:
    return " + ".join(tokens[i] for i in _ids(key))


def _packed_remapper(mapping: dict[int, int]):
    """Remap packed IDs without unpacking/repacking each combination in Python.

    The source B-tree visits adjacent keys with the same prefix. Retain just
    that prefix, so most triples need one token lookup and one concatenation.
    The cache is constant-sized and remains correct for unordered input too.
    """
    pack = struct.Struct(">I").pack
    words = {pack(old): pack(new) for old, new in mapping.items()}
    last_prefix = None
    last_mapped = b""

    def remap(key: bytes) -> bytes:
        nonlocal last_prefix, last_mapped
        prefix = key[:-4]
        if prefix != last_prefix:
            last_mapped = b"".join(words[prefix[i:i + 4]] for i in range(0, len(prefix), 4))
            last_prefix = prefix
        return last_mapped + words[key[-4:]]

    return remap


def _source_identity(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def _attach_count_sources(db, token_ids, entries):
    """Attach immutable counts and normalize only token dictionaries in RAM."""
    sources = []
    try:
        for i, entry in enumerate(entries):
            if _source_identity(entry["path"]) != entry["identity"]:
                raise ValueError("shared count source was replaced or changed; use a new checkpoint")
            alias = f"shared_counts_{i}"
            db.execute(f"ATTACH DATABASE ? AS {alias}",
                       (Path(entry["path"]).resolve().as_uri() + "?mode=ro",))
            source = dict(alias=alias, key="token", reverse=None, families={})
            sources.append(source)
            actual = [row[0] for row in db.execute(f"SELECT id FROM {alias}.batches ORDER BY id")]
            if actual != entry["receipts"]:
                raise ValueError("shared count source receipts changed")
            mapping = {old:token_ids[token] for old, token in db.execute(f"SELECT id,token FROM {alias}.tokens")}
            if any(old != new for old,new in mapping.items()):
                function = f"shared_remap_{i}"
                db.create_function(function, 1, _packed_remapper(mapping), deterministic=True)
                source.update(key=f"{function}(token)", reverse={new:old for old,new in mapping.items()})
    except BaseException:
        for source in sources:
            db.execute(f"DETACH DATABASE {source['alias']}")
        raise
    return sources


def _frequency_query(db, sources, family, prefix=None):
    """Sum full frequencies before filtering; never truncate a source top-k.

    Range predicates use each source's own token IDs, preserving indexed
    prefix lookup even when collision handling assigned different local IDs.
    """
    selections, parameters = [], []
    for source in sources:
        alias = source["alias"]
        present = source["families"]
        if family not in present:
            present[family] = db.execute(f"SELECT 1 FROM {alias}.counts WHERE family=? LIMIT 1", (family,)).fetchone() is not None
        if not present[family]:
            continue
        query = f"SELECT {source['key']} AS token,n FROM {alias}.counts WHERE family=?"
        args = [family]
        if prefix is not None:
            local_prefix = prefix
            if source["reverse"] is not None:
                try:
                    local_prefix = struct.pack(">II", *(source["reverse"][i] for i in _ids(prefix)))
                except KeyError:
                    continue
            query += " AND token>=? AND token<=?"
            args.extend((local_prefix+b"\0"*4, local_prefix+b"\xff"*4))
        selections.append(query)
        parameters.extend(args)
    if not selections:
        return "SELECT token,n FROM main.counts WHERE 0", ()
    if len(selections) == 1:
        return selections[0], tuple(parameters)
    return "SELECT token,SUM(n) AS n FROM (" + " UNION ALL ".join(selections) + ") GROUP BY token", tuple(parameters)


@dataclass(frozen=True)
class CountView:
    """A completed worker's counts, transferred by filename rather than IPC."""
    path: str
    family: str

    def items(self):
        db = sqlite3.connect(Path(self.path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='signatures'").fetchone() and db.execute(
                "SELECT 1 FROM signatures LIMIT 1"
            ).fetchone():
                raise ValueError("deferred vocabulary must be materialized before reading counts")
            tokens = dict(db.execute("SELECT id, token FROM tokens"))
            state = db.execute("SELECT value FROM state WHERE key='readonly_sources'").fetchone()
            sources = [dict(alias="main", key="token", reverse=None, families={})]
            sources += _attach_count_sources(db, {token:i for i,token in tokens.items()}, json.loads(state[0]) if state else [])
            query,args = _frequency_query(db, sources, self.family)
            for key, n in db.execute(query,args):
                yield _name(key, tokens), n
        finally:
            db.close()


def _materialize_partition(source: str, output: str, partition: int, partitions: int, marker: str):
    """Expand a disjoint signature partition into an independently written DB."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cache_mib = int(os.getenv("COLLIMATOR_VOCAB_REDUCE_CACHE_MIB", "256"))
    if not 1 <= cache_mib <= 1024:
        raise ValueError("COLLIMATOR_VOCAB_REDUCE_CACHE_MIB must be between 1 and 1024")
    with sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True) as db:
        with VocabularyCounts(output, cache_size_mib=cache_mib) as counts:
            counts.tokens = dict(db.execute("SELECT id, token FROM tokens"))
            counts.token_ids = {token: i for i, token in counts.tokens.items()}
            counts.db.executemany("INSERT INTO tokens VALUES (?,?)", counts.tokens.items())
            strategy = os.getenv("COLLIMATOR_VOCAB_REDUCER", "sorted")
            if strategy not in ("upsert", "sorted"):
                raise ValueError("COLLIMATOR_VOCAB_REDUCER must be upsert or sorted")
            started = last_progress = time.monotonic()
            expanded = selected = 0
            counts._reduce_keys = int(os.getenv("COLLIMATOR_VOCAB_REDUCE_KEYS", "1048576"))
            if not 1 <= counts._reduce_keys <= 4194304:
                raise ValueError("COLLIMATOR_VOCAB_REDUCE_KEYS must be between 1 and 4194304")
            counts._expansion_progress = (partition, partitions, started)
            if strategy == "sorted":
                from .vocabulary_runs import SignatureRuns
                counts._signature_runs = SignatureRuns(Path(output).parent)
            for family, order, packed, n in db.execute("SELECT family, gram_order, token, n FROM signatures"):
                bucket = int.from_bytes(hashlib.blake2s(
                    family.encode() + bytes([order]) + packed, digest_size=4).digest(), "big") % partitions
                if bucket != partition:
                    continue
                selected += 1
                expanded += comb(len(packed) // 4, order)
                counts.signatures[family, order, packed] = n
                counts.signature_size += len(packed) + 256
                counts.signature_documents += n
                if counts.signature_size >= counts.signature_bytes:
                    counts.flush_signatures()
                    now = time.monotonic()
                    if now - last_progress >= 30:
                        logging.getLogger(__name__).info(
                            "vocab expansion partition %d/%d: %d sets, %d combinations, %.1fs elapsed",
                            partition + 1, partitions, selected, expanded, now - started)
                        last_progress = now
            counts.flush()
            if counts._signature_runs is not None:
                counts._signature_runs.finish(counts.db)
                counts._signature_runs.close()
                counts._signature_runs = None
            counts.record_batch(marker, None, 0)
            logging.getLogger(__name__).info(
                "vocab expansion partition %d/%d complete: %d sets, %d combinations, %.1fs elapsed",
                partition + 1, partitions, selected, expanded, time.monotonic() - started)
    return CountView(output, "")


# Keys of one flush window that are held as packed arrays before they are
# reduced and written; ~12 bytes each for trigrams, so this is ~100 MB.
_BULK_FLUSH_KEYS = 8_000_000
# Raw combinations of one document held before they are reduced to distinct ones.
_BULK_DOCUMENT_KEYS = 4_000_000


@lru_cache(maxsize=256)
def _combination_indices(size: int, order: int):
    """Every index combination of ``size`` items, in itertools.combinations order."""
    import numpy as np

    return np.fromiter(chain.from_iterable(combinations(range(size), order)),
                       dtype=np.int16, count=comb(size, order) * order).reshape(-1, order)


class VocabularyCounts:
    """Count contiguous documents; never revisit a document after the next one.

    ``merge`` consumes all families in a completed worker file, then removes
    it. The caller owns scratch-directory cleanup on failure. Token dictionaries
    scale with individual paths; only the much larger combination table spills.
    """

    def __init__(self, path: str = "", buffer_size: int = 100_000,
                 *, check_same_thread: bool = True, durable: bool = False,
                 resume: bool = False, cache_size_mib: int = 32,
                 signature_bytes: int = 8 * 1024 * 1024,
                 bulk_signatures: bool = True, stable_token_ids: bool = True,
                 defer_signatures: bool = False, materialize_workers: int = 1,
                 materialize_merge_size: int = 1) -> None:
        self.path = path
        self._signature_runs = None
        self._reduce_keys = _SIGNATURE_REDUCE_KEYS
        self._expansion_progress = None
        self._expanded_combinations = 0
        self._last_expansion_log = time.monotonic()
        self.buffer_size = max(1, buffer_size)
        # Per key: count, first document, last document since the last write.
        self.pending: OrderedDict[tuple[str, bytes], list] = OrderedDict()
        # Distinct per-document combinations awaiting one bulk write, per family.
        self._bulk: dict[tuple[str, int], list] = {}
        self._bulk_keys = 0
        # Retain compact token-set signatures across fetch batches. Expanding
        # one repeated set once is much cheaper than aggregating its millions
        # of repeated combinations. This cache is independent of report size.
        self.signatures: dict[tuple[str, int, bytes], int] = {}
        self.signature_bytes = max(0, signature_bytes)
        self.signature_size = 0
        self.signature_documents = 0
        self.bulk_signatures = bulk_signatures
        self.stable_token_ids = stable_token_ids
        self.defer_signatures = defer_signatures
        self.materialize_workers = max(1, materialize_workers)
        self.materialize_merge_size = max(1, min(8, materialize_merge_size))
        self._readonly_sources = None
        self._qualified_frequencies = {}
        self.token_ids: dict[str, int] = {}
        self.tokens: dict[int, str] = {}
        self.db = sqlite3.connect(path, uri=True, check_same_thread=check_same_thread)
        self.db.execute(f"PRAGMA cache_size={-1024 * max(1, int(cache_size_mib))}")
        self.db.execute("PRAGMA temp_store=FILE")
        self.db.execute(f"PRAGMA journal_mode={'WAL' if durable else 'OFF'}")
        self.db.execute(f"PRAGMA synchronous={'FULL' if durable else 'OFF'}")
        create = "CREATE TABLE IF NOT EXISTS" if resume else "CREATE TABLE"
        self.db.execute(f"{create} tokens (id INTEGER PRIMARY KEY, token TEXT NOT NULL)")
        self.db.execute(
            f"{create} counts (family TEXT, token BLOB, n INTEGER NOT NULL,"
            " first_document INTEGER, document INTEGER, PRIMARY KEY (family, token)) WITHOUT ROWID"
        )
        self.db.execute(f"{create} batches (id TEXT PRIMARY KEY, summary TEXT, n_rows INTEGER)")
        self.db.execute(f"{create} state (key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute(
            f"{create} signatures (family TEXT, gram_order INTEGER, token BLOB, n INTEGER NOT NULL,"
            " PRIMARY KEY (family, gram_order, token)) WITHOUT ROWID"
        )
        if resume:
            self.tokens = dict(self.db.execute("SELECT id, token FROM tokens"))
            self.token_ids = {token: i for i, token in self.tokens.items()}

    def record_batch(self, batch_id: str, summary, n_rows: int) -> None:
        # CountView descriptors aren't needed to restore scalar summaries.
        scalar = [None if isinstance(value, CountView) else value for value in summary] if summary else None
        self.db.execute("INSERT INTO batches VALUES (?, ?, ?)",
                        (batch_id, json.dumps(scalar), n_rows))

    def completed_batches(self, prefix: str):
        return self.db.execute("SELECT id, summary, n_rows FROM batches WHERE id LIKE ?",
                               (prefix + ":%",))

    def state(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_state(self, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, json.dumps(value)))
        self.db.commit()

    def __enter__(self) -> VocabularyCounts:
        return self

    def __exit__(self, *exc) -> None:
        if exc[0] is not None:
            self.db.close()
            if self._signature_runs is not None:
                self._signature_runs.close()
                self._signature_runs = None
            return
        self.close()

    def close(self) -> None:
        try:
            self.flush()
        finally:
            self.db.close()

    def _token_id(self, token: str) -> int:
        index = self.token_ids.get(token)
        if index is None:
            # Common token identities now agree across workers. This makes the
            # usual merge a sorted INSERT SELECT, with no Python remap callback
            # or external sort. A hash is only an allocation hint: retain full
            # strings and resolve collisions, never conflate their counts.
            index = _token_hash(token) if self.stable_token_ids else len(self.token_ids)
            while index in self.tokens:
                index = (index + 1) & 0xFFFFFFFF
            self.token_ids[token] = index
            self.tokens[index] = token
            self.db.execute("INSERT INTO tokens VALUES (?, ?)", (index, token))
        return index

    def increment(self, family: str, token: str | tuple[str, ...], n: int = 1,
                  *, document: int | None = None) -> None:
        parts = token.split(" + ") if isinstance(token, str) else token
        key = (family, struct.pack(f">{len(parts)}I", *(self._token_id(p) for p in parts)))
        self._increment_key(key, n, document)

    def increment_combinations(self, family: str, tokens: Iterable[str], order: int,
                               document: int | None, benign_family: str = "", *, n: int = 1) -> None:
        """Count a file, or add n pre-aggregated samples when document is None."""
        # Resolve paths once per file rather than for every pair/triple.
        ids = [self._token_id(token) for token in tokens]
        pack = struct.Struct(f">{order}I").pack
        for parts in combinations(ids, order):
            packed = pack(*parts)
            self._increment_key((family, packed), n, document)
            if benign_family:
                self._increment_key((benign_family, packed), n, document)

    def increment_document_combinations(self, family: str, token_sets: Iterable[Iterable[str]],
                                        order: int, document: int | None = None) -> None:
        """Count one document: each distinct combination once, however many sets list it.

        ``token_sets`` are all of the document's token tuples (one per file). This is
        exactly ``increment_combinations`` for each set with the same ``document``,
        whose per-key bookkeeping already counted a key once per document, but it
        forms the distinct keys in numpy and writes a whole window of documents with
        one upsert instead of making a Python call per combination per set.
        ``document`` is accepted for symmetry; distinctness is within this call.
        """
        import numpy as np

        ids_by_token: dict[str, int] = {}
        parts, pending_keys = [], 0
        for tokens in token_sets:
            ids = []
            for token in tokens:
                index = ids_by_token.get(token)
                if index is None:
                    index = ids_by_token[token] = self._token_id(token)
                ids.append(index)
            if len(ids) < order:
                continue
            picked = np.asarray(ids, dtype=np.uint32)[_combination_indices(len(ids), order)]
            # Big-endian, as struct.pack(">{order}I", ...), one opaque row per key.
            parts.append(np.ascontiguousarray(picked.astype(">u4")).view(
                np.dtype((np.void, 4 * order))).reshape(-1))
            pending_keys += len(picked)
            if pending_keys >= _BULK_DOCUMENT_KEYS:
                parts = [np.unique(np.concatenate(parts))]
                # The reduced union can exceed the window size by itself.
                # Wait for another window of new keys before sorting it again.
                pending_keys = 0
        if not parts:
            return
        keys = np.unique(np.concatenate(parts))
        self._bulk.setdefault((family, order), []).append(keys)
        self._bulk_keys += len(keys)
        if self._bulk_keys >= _BULK_FLUSH_KEYS:
            self._flush_bulk()

    def _flush_bulk(self) -> None:
        """Reduce the window's per-document keys to document frequencies and write them."""
        if not self._bulk:
            return
        import numpy as np

        windows, self._bulk, self._bulk_keys = self._bulk, {}, 0
        for (family, _order), arrays in windows.items():
            keys, counts = np.unique(np.concatenate(arrays), return_counts=True)
            self.db.executemany(
                "INSERT INTO counts VALUES (?, ?, ?, NULL, NULL)"
                " ON CONFLICT(family, token) DO UPDATE SET n=n+excluded.n,"
                " first_document=NULL, document=NULL",
                ((family, key.tobytes(), int(n)) for key, n in zip(keys, counts.tolist())),
            )
        self.db.commit()

    def group_combinations(self, family: str, tokens: Iterable[str], order: int,
                           *, n: int = 1) -> None:
        """Queue n distinct single-set documents; multi-file unions stay explicit."""
        ids = tuple(self._token_id(token) for token in tokens)
        if len(ids) < order:
            return
        packed = struct.pack(f">{len(ids)}I", *ids)
        key = family, order, packed
        if key not in self.signatures:
            # Includes dict/tuple/bytes/int overhead, with conservative slack.
            self.signature_size += len(packed) + 256
        self.signatures[key] = self.signatures.get(key, 0) + n
        self.signature_documents += n
        if self.signature_size >= self.signature_bytes:
            self.flush_signatures()

    @timed("vocabulary.signatures")
    def flush_signatures(self) -> None:
        if not self.signatures:
            return
        event("vocabulary.signatures", "counts", documents=self.signature_documents,
              signatures=len(self.signatures), estimated_bytes=self.signature_size)
        if self.defer_signatures:
            if self.state("materialization"):
                raise ValueError("finish interrupted materialization before adding signatures")
            # A signature represents complete, distinct single-set documents.
            # Merge these weights globally before expanding any combinations.
            self.db.executemany(
                "INSERT INTO signatures VALUES (?, ?, ?, ?) ON CONFLICT(family, gram_order, token)"
                " DO UPDATE SET n=n+excluded.n",
                ((*key, n) for key, n in self.signatures.items()),
            )
            self.db.commit()
            self.signatures.clear()
            self.signature_size = self.signature_documents = 0
            return
        if self.bulk_signatures:
            self._flush_pending()
            self._reduce_signatures()
            self.signature_size = self.signature_documents = 0
            return
        while self.signatures:
            (family, order, packed), n = self.signatures.popitem()
            pack = struct.Struct(f">{order}I").pack
            for parts in combinations(_ids(packed), order):
                self._increment_key((family, pack(*parts)), n, None)
        self.signature_size = self.signature_documents = 0

    def _reduce_signatures(self, *, commit: bool = True) -> None:
        """Expand and sort bounded packed arrays in native code, then bulk UPSERT.

        Each queued signature represents complete, distinct documents. Explicit
        multi-file unions have already been flushed, so adding these weights
        must not participate in the last-document deduplication bookkeeping.
        """
        import numpy as np

        limit = self._reduce_keys
        families = sorted({(family, order) for family, order, _ in self.signatures})
        for family, order in families:
            arrays, weights, buffered = [], [], 0

            def write():
                nonlocal arrays, weights, buffered
                if not buffered:
                    return
                keys = np.concatenate(arrays)
                values = np.concatenate(weights)
                permutation = np.argsort(keys)
                keys, values = keys[permutation], values[permutation]
                starts = np.r_[0, np.flatnonzero(keys[1:] != keys[:-1]) + 1]
                totals = np.add.reduceat(values, starts)
                self._expanded_combinations += buffered
                if self._expansion_progress is not None and time.monotonic() - self._last_expansion_log >= 30:
                    part, parts, started = self._expansion_progress
                    logging.getLogger(__name__).info(
                        "vocab expansion partition %d/%d: %d combinations reduced, %.1fs elapsed",
                        part + 1, parts, self._expanded_combinations, time.monotonic() - started)
                    self._last_expansion_log = time.monotonic()
                if self._signature_runs is not None:
                    self._signature_runs.add(family, keys[starts], totals)
                    arrays, weights, buffered = [], [], 0
                    return
                self.db.executemany(
                    "INSERT INTO counts VALUES (?, ?, ?, NULL, NULL)"
                    " ON CONFLICT(family, token) DO UPDATE SET n=n+excluded.n,"
                    " first_document=NULL, document=NULL",
                    zip(repeat(family), keys[starts].tolist(), totals.tolist()),
                )
                if commit:
                    self.db.commit()
                arrays, weights, buffered = [], [], 0

            # Copy only signature references, never the expanded combinations.
            for key in [key for key in self.signatures if key[:2] == (family, order)]:
                n = self.signatures.pop(key)
                ids = _ids(key[2])
                remaining = comb(len(ids), order)
                parts = combinations(ids, order)
                while remaining:
                    size = min(remaining, limit - buffered)
                    array = np.fromiter(islice(parts, size), dtype=np.dtype((">u4", order)), count=size)
                    arrays.append(array.view(f"V{4 * order}").reshape(-1))
                    weights.append(np.full(size, n, dtype=np.int64))
                    buffered += size
                    remaining -= size
                    if buffered == limit:
                        write()
            write()

    @timed("vocabulary.materialize")
    def materialize(self) -> None:
        """Expand globally reduced signatures, with atomic recovery per batch.

        Count increments and removal of their source signatures commit together.
        A killed expansion can therefore be repeated without double counting.
        Explicit multi-file document unions remain on the existing exact path.
        """
        self.flush()
        total, documents = self.db.execute("SELECT count(*), COALESCE(sum(n),0) FROM signatures").fetchone()
        if not total:
            return
        event("vocabulary.materialize", "counts", signatures=total, documents=documents)
        plan = self.state("materialization")
        expansion_keys = sum(comb(size // 4, order) for size, order in self.db.execute(
            "SELECT length(token), gram_order FROM signatures"))
        if plan or (self.path and self.materialize_workers > 1 and expansion_keys >= _PARALLEL_MATERIALIZE_KEYS):
            self._materialize_parallel(plan, total, documents)
            return
        completed, last_log = 0, 0.0
        while available := self.db.execute(
            "SELECT family, gram_order, token, n FROM signatures ORDER BY 1,2,3 LIMIT 256"
        ).fetchall():
            batch, combinations_pending = [], 0
            for row in available:
                batch.append(row)
                combinations_pending += comb(len(row[2]) // 4, row[1])
                if combinations_pending >= _SIGNATURE_REDUCE_KEYS:
                    break
            self.signatures = {(family, order, key): n for family, order, key, n in batch}
            try:
                self.db.execute("BEGIN")
                self._reduce_signatures(commit=False)
                self.db.executemany("DELETE FROM signatures WHERE family=? AND gram_order=? AND token=?",
                                    (row[:3] for row in batch))
                self.db.commit()
                completed += len(batch)
                now = time.monotonic()
                if now - last_log >= 30 or completed == total:
                    logging.getLogger(__name__).info(
                        "vocab signature expansion: %d/%d unique sets (%d document occurrences)",
                        completed, total, documents)
                    last_log = now
            except BaseException:
                self.db.rollback()
                raise
            finally:
                self.signatures.clear()
                self.signature_size = self.signature_documents = 0

    def _materialize_parallel(self, plan, total, documents):
        if not plan:
            plan = {"id": uuid.uuid4().hex, "partitions": min(total, self.materialize_workers)}
            self.set_state("materialization", plan)
        parts = plan["partitions"]
        markers = {part: f"materialize:{plan['id']}:{part}" for part in range(parts)}
        remaining = [part for part, marker in markers.items()
                     if not self.db.execute("SELECT 1 FROM batches WHERE id=?", (marker,)).fetchone()]
        logging.getLogger(__name__).info(
            "vocab parallel expansion: %d sets (%d document occurrences), %d/%d partitions remaining",
            total, documents, len(remaining), parts)
        if remaining:
            # Persistent signatures are retained until every partition commits.
            # Each final merge atomically records its unique receipt with counts.
            with tempfile.TemporaryDirectory(prefix="materialize-", dir=Path(self.path).resolve().parent) as scratch:
                from .worker_guard import exit_with_parent
                with ProcessPoolExecutor(max_workers=min(self.materialize_workers, len(remaining)),
                                         initializer=exit_with_parent,
                                         mp_context=multiprocessing.get_context("spawn")) as pool:
                    jobs = {pool.submit(_materialize_partition, self.path, str(Path(scratch)/f"{part}.sqlite"),
                                        part, parts, markers[part]): part for part in remaining}
                    ready = []
                    pending = set(jobs)
                    committed = parts - len(remaining)
                    started = time.monotonic()
                    while pending:
                        done, pending = wait(pending, timeout=30, return_when=FIRST_COMPLETED)
                        if not done:
                            logging.getLogger(__name__).info(
                                "vocab expansion: %d/%d partitions checkpointed; %d running/queued, %.1fs elapsed",
                                committed, parts, len(pending), time.monotonic() - started)
                        for job in done:
                            ready.append(job.result())
                            if len(ready) == self.materialize_merge_size:
                                logging.getLogger(__name__).info(
                                    "vocab expansion: merging %d completed partitions (%d/%d checkpointed)",
                                    len(ready), committed, parts)
                                self.merge_many(ready)
                                committed += len(ready)
                                logging.getLogger(__name__).info(
                                    "vocab expansion: %d/%d partitions checkpointed, %.1fs elapsed",
                                    committed, parts, time.monotonic() - started)
                                ready.clear()
                    if ready:
                        logging.getLogger(__name__).info(
                            "vocab expansion: merging %d completed partitions (%d/%d checkpointed)",
                            len(ready), committed, parts)
                        self.merge_many(ready)
                        committed += len(ready)
                        logging.getLogger(__name__).info(
                            "vocab expansion: %d/%d partitions checkpointed, %.1fs elapsed",
                            committed, parts, time.monotonic() - started)
        self.db.execute("DELETE FROM signatures")
        self.db.execute("DELETE FROM state WHERE key='materialization'")
        self.db.commit()

    def _increment_key(self, key: tuple[str, bytes], n: int, document: int | None) -> None:
        pending = self.pending.get(key)
        if pending is None:
            self.pending[key] = [n if document is None else 1, document, document]
        else:
            if document is None or pending[2] is None or pending[2] != document:
                pending[0] += n if document is None else 1
            pending[2] = document
            self.pending.move_to_end(key)
        if len(self.pending) >= self.buffer_size:
            # Keep recently used keys, including counts accumulated across
            # documents. Flushing by document would rewrite common keys often.
            self._flush_pending(max(1, self.buffer_size // 4))

    def flush(self, limit: int | None = None) -> None:
        self._flush_bulk()
        self.flush_signatures()
        self._flush_pending(limit)

    def _flush_pending(self, limit: int | None = None) -> None:
        def rows():
            for _ in range(len(self.pending) if limit is None else min(limit, len(self.pending))):
                (family, key), (n, first, last) = self.pending.popitem(last=False)
                yield family, key, n, first, last

        self.db.executemany(
            "INSERT INTO counts VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(family, token) DO UPDATE SET"
            " n=n+excluded.n-CASE WHEN document=excluded.first_document THEN 1 ELSE 0 END,"
            " first_document=excluded.first_document, document=excluded.document",
            rows(),
        )
        self.db.commit()

    def view(self, family: str, *, flush: bool = True):
        # Active shards transfer only descriptors. Their owner flushes before
        # sealing, so keep the write cache warm between input batches.
        if flush or not self.path:
            self.materialize()
        if self.path:
            return CountView(self.path, family)
        return {_name(key, self.tokens): n for _,key,n in self.iter_counts(family)}

    @timed("vocabulary.merge")
    def merge(self, view: CountView, *, consume: bool = True, key_range=None, receipts: bool = True) -> None:
        """Add a closed shard's counts to this file.

        ``key_range`` is ``(low, high)``, each a ``(family, token)`` pair or None:
        only keys with low <= key < high are taken (RangedMerge gives each of its
        writers one slice). ``receipts=False`` leaves the shard's signatures and
        batch receipts for the writer that owns them.
        """
        self.flush()
        self.db.execute("ATTACH DATABASE ? AS vocab_batch",
                        (Path(view.path).resolve().as_uri() + "?mode=ro",))
        try:
            state = self.db.execute("SELECT value FROM vocab_batch.state WHERE key='readonly_sources'").fetchone()
            if state and json.loads(state[0]):
                raise ValueError("cannot merge a composite count view; attach its original sources")
            incoming = list(self.db.execute("SELECT id FROM vocab_batch.batches")) if receipts else []
            seen = sum(self.db.execute("SELECT 1 FROM batches WHERE id=?", row).fetchone()
                       is not None for row in incoming)
            if seen:
                if seen != len(incoming):
                    raise ValueError("overlapping vocabulary checkpoint batches")
                return  # An already committed shard must never count twice.
            mapping = {i: self._token_id(token) for i, token in self.db.execute(
                "SELECT id, token FROM vocab_batch.tokens",
            )}
            if all(old == new for old, new in mapping.items()):
                # Identical dictionaries already have destination key order.
                # Avoid a Python callback per row and an external re-sort.
                key, ordering = "token", "family, token"
            else:
                self.db.create_function("vocab_remap", 1, _packed_remapper(mapping), deterministic=True)
                key, ordering = "vocab_remap(token)", "family, mapped"
            # Different worker dictionaries need a sort after remapping so
            # destination B-tree pages are visited sequentially. SQLite spills
            # the sort to disk instead of materializing it in Python.
            predicate, bounds = "true", []
            low, high = key_range or (None, None)
            if low is not None:
                predicate += f" AND (family, {key}) >= (?, ?)"
                bounds.extend(low)
            if high is not None:
                predicate += f" AND (family, {key}) < (?, ?)"
                bounds.extend(high)
            self.db.execute(
                "INSERT INTO counts"
                f" SELECT family, {key} AS mapped, n, NULL, NULL"
                f" FROM vocab_batch.counts WHERE {predicate} ORDER BY {ordering}"
                " ON CONFLICT(family, token) DO UPDATE SET n=n+excluded.n,"
                " first_document=NULL, document=NULL",
                bounds,
            )
            if receipts and self.db.execute(
                "SELECT 1 FROM vocab_batch.sqlite_master WHERE type='table' AND name='signatures'"
            ).fetchone():
                if self.state("materialization") and self.db.execute(
                    "SELECT 1 FROM vocab_batch.signatures LIMIT 1"
                ).fetchone():
                    raise ValueError("finish interrupted materialization before merging signatures")
                signature_order = "family, gram_order, token" if key == "token" else "family, gram_order, mapped"
                self.db.execute(
                    "INSERT INTO signatures"
                    f" SELECT family, gram_order, {key} AS mapped, n FROM vocab_batch.signatures"
                    f" WHERE true ORDER BY {signature_order}"
                    " ON CONFLICT(family, gram_order, token) DO UPDATE SET n=n+excluded.n"
                )
            # Counts and their completion markers commit together. A killed
            # merge rolls both back, so a restart can safely repeat its batch.
            if receipts:
                self.db.execute("INSERT INTO batches SELECT * FROM vocab_batch.batches")
            self.db.commit()
            event("vocabulary.merge", "counts", batches=len(incoming),
                  phase=incoming[0][0].split(":")[0] if incoming else "unknown",
                  token_dictionary=len(mapping), source_bytes=Path(view.path).stat().st_size,
                  remapped=any(old != new for old, new in mapping.items()))
        except BaseException:
            self.db.rollback()
            raise
        finally:
            self.db.execute("DETACH DATABASE vocab_batch")
            self.db.create_function("vocab_remap", 1, None)
        if consume:
            Path(view.path).unlink()

    @timed("vocabulary.merge_many")
    def merge_many(self, views: Iterable[CountView]) -> None:
        """Sort/reduce up to eight closed shards before touching the large DB.

        Counts, signatures and receipts commit together for each bounded group.
        Completed groups may be retried; partial receipt overlap is an error.
        The SQL sort spills to disk under SQLite's configured memory budget.
        """
        source = iter(views)
        while batch := list(islice(source, 8)):
            if len(batch) == 1:
                self.merge(batch[0])
                continue
            self.flush()
            attached, functions, consumed = [], [], []
            selections, signatures, receipts = [], [], []
            incoming_ids = set()
            try:
                for i, view in enumerate(batch):
                    alias = f"vocab_group_{i}"
                    self.db.execute(f"ATTACH DATABASE ? AS {alias}",
                                    (Path(view.path).resolve().as_uri() + "?mode=ro",))
                    attached.append(alias)
                    state = self.db.execute(f"SELECT value FROM {alias}.state WHERE key='readonly_sources'").fetchone()
                    if state and json.loads(state[0]):
                        raise ValueError("cannot merge a composite count view; attach its original sources")
                    ids = {row[0] for row in self.db.execute(f"SELECT id FROM {alias}.batches")}
                    seen = sum(marker in incoming_ids or self.db.execute(
                        "SELECT 1 FROM batches WHERE id=?", (marker,)).fetchone() is not None for marker in ids)
                    if seen and seen != len(ids):
                        raise ValueError("overlapping vocabulary checkpoint batches")
                    consumed.append(view)
                    if seen:
                        continue
                    incoming_ids.update(ids)
                    mapping = {old: self._token_id(token) for old, token in self.db.execute(
                        f"SELECT id, token FROM {alias}.tokens")}
                    key = "token"
                    if any(old != new for old, new in mapping.items()):
                        function = f"vocab_group_remap_{i}"
                        self.db.create_function(function, 1, _packed_remapper(mapping), deterministic=True)
                        functions.append(function)
                        key = f"{function}(token)"
                    selections.append(f"SELECT family,{key} AS token,n FROM {alias}.counts")
                    receipts.append(alias)
                    if self.db.execute(f"SELECT 1 FROM {alias}.sqlite_master WHERE name='signatures'").fetchone():
                        if self.state("materialization") and self.db.execute(
                            f"SELECT 1 FROM {alias}.signatures LIMIT 1"
                        ).fetchone():
                            raise ValueError("finish interrupted materialization before merging signatures")
                        signatures.append(f"SELECT family,gram_order,{key} AS token,n FROM {alias}.signatures")
                if selections:
                    self.db.execute(
                        "INSERT INTO counts SELECT family,token,sum(n),NULL,NULL FROM (" +
                        " UNION ALL ".join(selections) + ") WHERE true GROUP BY family,token "
                        "ON CONFLICT(family,token) DO UPDATE SET n=n+excluded.n,first_document=NULL,document=NULL")
                if signatures:
                    self.db.execute(
                        "INSERT INTO signatures SELECT family,gram_order,token,sum(n) FROM (" +
                        " UNION ALL ".join(signatures) + ") WHERE true GROUP BY family,gram_order,token "
                        "ON CONFLICT(family,gram_order,token) DO UPDATE SET n=n+excluded.n")
                for alias in receipts:
                    self.db.execute(f"INSERT INTO batches SELECT * FROM {alias}.batches")
                self.db.commit()
                event("vocabulary.merge_many", "counts", shards=len(receipts), batches=len(incoming_ids))
            except BaseException:
                self.db.rollback()
                # Newly allocated token IDs were part of the rolled-back merge.
                self.tokens = dict(self.db.execute("SELECT id, token FROM tokens"))
                self.token_ids = {token: i for i, token in self.tokens.items()}
                raise
            finally:
                for alias in attached:
                    self.db.execute(f"DETACH DATABASE {alias}")
                for function in functions:
                    self.db.create_function(function, 1, None)
            for path in {view.path for view in consumed}:
                Path(path).unlink(missing_ok=True)

    @timed("vocabulary.attach_shared")
    def attach_shared(self, view: CountView) -> None:
        """Register an immutable source and its receipt without copying counts.

        Only dictionaries, source locations and completion receipts are stored
        locally. Their transaction can be retried after interruption.
        """
        self.flush()
        path = str(Path(view.path).resolve())
        entries = self.state("readonly_sources", [])
        for entry in entries:
            if entry["path"] == path:
                if _source_identity(path) != entry["identity"]:
                    raise ValueError("shared count source was replaced or changed; use a new checkpoint")
                return
        if len(entries) >= 2:
            raise ValueError("shared vocabulary supports two hash folds")
        if self._readonly_sources is not None:
            for source in self._readonly_sources:
                self.db.execute(f"DETACH DATABASE {source['alias']}")
            self._readonly_sources = None
        source = sqlite3.connect(Path(path).as_uri()+"?mode=ro", uri=True)
        try:
            state = source.execute("SELECT value FROM state WHERE key='readonly_sources'").fetchone()
            if state and json.loads(state[0]):
                raise ValueError("shared count source must be materialized")
            if source.execute("SELECT 1 FROM signatures LIMIT 1").fetchone():
                raise ValueError("shared count source must be materialized")
            receipts = source.execute("SELECT id,summary,n_rows FROM batches ORDER BY id").fetchall()
            if not receipts or any(self.db.execute("SELECT 1 FROM batches WHERE id=?", (r[0],)).fetchone() for r in receipts):
                raise ValueError("overlapping shared count sources")
            for _, token in source.execute("SELECT id,token FROM tokens"):
                self._token_id(token)
            self.db.executemany("INSERT INTO batches VALUES (?,?,?)", receipts)
            entries.append(dict(path=path, receipts=[r[0] for r in receipts], identity=_source_identity(path)))
            self.set_state("readonly_sources", entries)
        except BaseException:
            self.db.rollback()
            self.tokens = dict(self.db.execute("SELECT id,token FROM tokens"))
            self.token_ids = {token:i for i,token in self.tokens.items()}
            raise
        finally:
            source.close()

    def _sources(self):
        if self._readonly_sources is None:
            self._readonly_sources = _attach_count_sources(self.db, self.token_ids, self.state("readonly_sources", []))
        # Local benign counts can grow between queries, so do not cache their
        # family-presence test. Shared sources are immutable.
        return [dict(alias="main", key="token", reverse=None, families={})] + self._readonly_sources

    def iter_counts(self, family=None):
        """Read the logical counts, including attached sources, for inspection."""
        self.materialize()
        sources = self._sources()
        families = [family] if family is not None else sorted({row[0] for source in sources
            for row in self.db.execute(f"SELECT DISTINCT family FROM {source['alias']}.counts")})
        for name in families:
            query, args = _frequency_query(self.db, sources, name)
            for token,n in self.db.execute(query, args):
                yield name,token,n

    def _family_query(self, family, minimum=0):
        sources = self._sources()
        query,args = _frequency_query(self.db, sources, family)
        if len(self._readonly_sources) < 2 or self.db.execute(
            "SELECT 1 FROM main.counts WHERE family=? LIMIT 1", (family,)
        ).fetchone():
            return query,args
        # Production would otherwise repeat a full two-fold aggregation for
        # candidate discovery and both top-k queries. Cache only the eligible
        # frequencies in a bounded-memory SQLite temporary store. Fold readers
        # use their one indexed source directly; benign counts remain local.
        reusable = [(floor,table) for (name,floor),table in self._qualified_frequencies.items()
                    if name == family and floor <= minimum]
        if reusable:
            _,table = max(reusable)
        else:
            table = f"qualified_frequency_{len(self._qualified_frequencies)}"
            self.db.execute(f"CREATE TEMP TABLE {table}(token BLOB PRIMARY KEY,n INTEGER) WITHOUT ROWID")
            try:
                ranged = self._qualified_in_ranges(sources, family, minimum)
                if ranged is None:
                    self.db.execute(f"INSERT INTO {table} SELECT token,n FROM ({query}) WHERE n>=?", (*args,minimum))
                else:
                    # Disjoint slices in token order: each is a sorted append.
                    for part in ranged:
                        self.db.commit()
                        self.db.execute("ATTACH DATABASE ? AS query_range", (str(part),))
                        try:
                            self.db.execute(f"INSERT INTO {table} SELECT token,n FROM query_range.q ORDER BY token")
                            self.db.commit()
                        finally:
                            self.db.execute("DETACH DATABASE query_range")
                            part.unlink(missing_ok=True)
                self.db.commit()
            except BaseException:
                self.db.rollback()
                self.db.execute(f"DROP TABLE {table}")
                raise
            self._qualified_frequencies[family,minimum] = table
        return f"SELECT token,n FROM {table}", ()

    def _qualified_in_ranges(self, sources, family, minimum):
        """Sum a family across the attached folds in parallel token ranges.

        Returns one scratch file per range, in token order, each holding table
        ``q(token, n)`` of the keys with n >= minimum (the caller appends and removes
        them; tens of millions of keys qualify, so they never pass through Python), or
        None when the counts have no file to put scratch beside, a source needs its token ids remapped (ranges would not line up) or
        COLLIMATOR_VOCAB_QUERY_RANGES is 1. Summing two folds of a large route in one
        statement sorts every key of both on one thread (134 s for archives at a 10%
        sample, 2026-12-04; 27 s in 8 ranges, 20 s in 16, same page). Token ids are 32-bit hashes, so equal slices of the first
        id are equal shares of the work; each thread reads the fold files through its
        own read-only connection.
        """
        try:
            ranges = int(os.getenv("COLLIMATOR_VOCAB_QUERY_RANGES", "16"))
        except ValueError:
            ranges = 8
        present = [source for source in sources if source["families"].get(family)]
        if (ranges < 2 or len(present) < 2 or not self.path or self.path.startswith(("file:", ":"))
                or any(source["key"] != "token" for source in present)):
            return None
        files = {name: path for _, name, path in self.db.execute("PRAGMA database_list")}
        paths = [files.get(source["alias"]) for source in present]
        if not all(paths):
            return None
        edges = [struct.pack(">I", (i << 32) // ranges) for i in range(1, ranges)]
        directory = Path(self.path).resolve().parent
        parts = [directory / f"query-range-{i}-{uuid.uuid4().hex}.sqlite" for i in range(ranges)]
        bounds = list(zip(parts, [None, *edges], [*edges, None]))

        def scan(bound):
            part, low, high = bound
            db = sqlite3.connect(part.as_uri(), uri=True)
            try:
                db.execute("PRAGMA journal_mode=OFF")
                db.execute("PRAGMA synchronous=OFF")
                db.execute("PRAGMA cache_size=-65536")
                db.execute("CREATE TABLE q(token BLOB PRIMARY KEY,n INTEGER) WITHOUT ROWID")
                selections, args = [], []
                for i, path in enumerate(paths):
                    db.execute(f"ATTACH DATABASE ? AS fold_{i}", (Path(path).resolve().as_uri() + "?mode=ro",))
                    selection = f"SELECT token,n FROM fold_{i}.counts WHERE family=?"
                    args.append(family)
                    if low is not None:
                        selection += " AND token>=?"
                        args.append(low)
                    if high is not None:
                        selection += " AND token<?"
                        args.append(high)
                    selections.append(selection)
                db.execute(
                    "INSERT INTO q SELECT token,SUM(n) AS n FROM (" + " UNION ALL ".join(selections) +
                    ") GROUP BY token HAVING SUM(n)>=? ORDER BY token", (*args, minimum))
                db.commit()
                return part
            finally:
                db.close()

        try:
            with ThreadPoolExecutor(max_workers=ranges, thread_name_prefix="vocab-query") as pool:
                return list(pool.map(scan, bounds))
        except BaseException:
            for part in parts:
                part.unlink(missing_ok=True)
            raise

    def count_at_least(self, family: str, minimum: int) -> int:
        self.materialize()
        query,args = self._family_query(family,minimum)
        return self.db.execute(f"SELECT count(*) FROM ({query}) WHERE n>=?", (*args,minimum)).fetchone()[0]

    def token_parts(self, key: bytes) -> tuple[str, ...]:
        return tuple(self.tokens[i] for i in _ids(key))

    @timed("vocabulary.ranked_page")
    def ranked_page(self, family: str, limit: int, minimum: int, after=None):
        """Bounded exact page in (-frequency, name, packed-key) order.

        Numeric cutoff selection avoids decoding every qualifying key. Only
        the cutoff band needs names; nsmallest bounds RAM even for huge ties.
        The packed key disambiguates tokens containing the name separator.
        """
        if limit < 1:
            raise ValueError("ranked page size must be positive")
        self.materialize()
        query, args = self._family_query(family, minimum)
        predicate = "n>=?"
        values = [minimum]
        if after is not None:
            frequency, name, packed = after
            self.db.create_function("vocab_token_name", 1, lambda key: _name(key, self.tokens))
            predicate += (" AND (n<? OR (n=? AND (vocab_token_name(token)>? OR "
                          "(vocab_token_name(token)=? AND token>?))))")
            values.extend((frequency, frequency, name, name, bytes.fromhex(packed)))
        filtered = f"SELECT token,n FROM ({query}) WHERE {predicate}"
        parameters = (*args, *values)
        cutoff = self.db.execute(filtered + " ORDER BY n DESC LIMIT 1 OFFSET ?",
                                 (*parameters, limit - 1)).fetchone()
        if cutoff is not None:
            filtered += " AND n>=?"
            parameters += (cutoff[1],)
        rows = self.db.execute(filtered, parameters)
        try:
            best = heapq.nsmallest(limit, ((-n, _name(key, self.tokens), key) for key,n in rows))
        finally:
            rows.close()
        return [(key, -negative) for negative, _, key in best]

    def at_least(self, family: str, minimum: int) -> list[str]:
        self.materialize()
        query,args = self._family_query(family,minimum)
        return sorted(_name(key, self.tokens) for key, in self.db.execute(
            f"SELECT token FROM ({query}) WHERE n>=?", (*args,minimum),
        ))

    def top(self, family: str, limit: int, minimum: int, *, benign_family: str = "",
            benign_ceiling: int = 0) -> list[str]:
        """Filter before ranking; resolve cutoff ties by names, not local IDs."""
        if limit <= 0:
            return []
        self.materialize()
        positive, positive_args = self._family_query(family,minimum)
        cte = f"WITH frequency AS ({positive})"
        base_args = positive_args
        if benign_family:
            negative, negative_args = self._family_query(benign_family)
            cte += f", benign AS ({negative})"
            base_args += negative_args

        def selection(minimum):
            if benign_family:
                return (
                    " FROM frequency c LEFT JOIN benign b ON b.token=c.token"
                    " WHERE c.n>=? AND COALESCE(b.n, 0)<=?",
                    (*base_args, minimum, benign_ceiling),
                )
            return " FROM frequency c WHERE c.n>=?", (*base_args, minimum)

        query, args = selection(minimum)
        cutoff = self.db.execute(
            cte + " SELECT c.n" + query + " ORDER BY c.n DESC LIMIT 1 OFFSET ?", (*args, limit - 1),
        ).fetchone()
        if cutoff:
            query, args = selection(max(minimum, cutoff[0]))
        rows = self.db.execute(cte + " SELECT c.token, c.n" + query, args)
        # Only the top frequency band needs decoding. nsmallest bounds memory
        # even when millions of eligible features tie at the cutoff.
        best = heapq.nsmallest(limit, ((-n, _name(key, self.tokens)) for key, n in rows))
        return sorted(name for _, name in best)


_log = logging.getLogger(__name__)


class TieredMerge:
    """Merge many closed shard files into ``destination`` without upserting into its B-tree.

    Merging a shard into a populated table costs about 10 us per key (measured: 86-160k
    keys/s whatever the table's size, because every key is looked up and its page rewritten),
    and one writer thread does it for every shard. Appending keys in sorted order to an
    empty table runs at over 2M keys/s. So shards are combined eight at a time into fresh,
    empty "runs" by a sorted ``UNION ALL ... GROUP BY`` (``merge_many``), runs are combined the
    same way, and the destination is built from the last few runs. Merger threads run in
    parallel (sqlite3 releases the GIL), every key is rewritten about log8(shards) times at the
    fast rate instead of once at the slow one, and counts are exactly the sums a sequential
    merge would give. Batch receipts travel with the counts into the destination.

    Nothing here is durable: runs live in the destination's directory, which the caller
    discards on failure, so use it only where the destination is scratch (no checkpoint).
    """

    MAX_FAN_IN = 8      # merge_many sorts up to eight sources per pass

    def __init__(self, destination: VocabularyCounts, *, fan_in: int = 8, threads: int = 4,
                 sorter_threads: int = 2, max_unmerged: int | None = None) -> None:
        self.destination = destination
        self.directory = Path(destination.path).resolve().parent
        self.fan_in = max(2, min(self.MAX_FAN_IN, int(fan_in)))
        self.threads = max(1, int(threads))
        self.sorter_threads = max(0, int(sorter_threads))
        self.max_unmerged = max_unmerged or self.fan_in * (self.threads + 1)
        self._cond = threading.Condition()
        self._levels: dict[int, list[CountView]] = {}
        self._running = 0
        self._outstanding = 0           # shards accepted but not yet merged into a run
        self._failure: BaseException | None = None
        self._accepted = self._merged = 0
        self._started = time.monotonic()
        self._last_log = self._started
        self._pool = ThreadPoolExecutor(max_workers=self.threads, thread_name_prefix="vocab-tier")
        self._finished = False

    # -- producers -----------------------------------------------------------------
    def add(self, view: CountView) -> None:
        """Accept one sealed shard; blocks while too many shards await merging."""
        with self._cond:
            waited_since = None
            while self._outstanding >= self.max_unmerged and self._failure is None:
                waited_since = waited_since or time.monotonic()
                self._cond.wait(5)
            self._raise_failure()
            if waited_since is not None:
                event("vocabulary.tiered_merge", "backpressure", wall_seconds=time.monotonic() - waited_since)
            self._outstanding += 1
            self._accepted += 1
            self._levels.setdefault(0, []).append(view)
            self._schedule()
            self._progress()

    def finish(self) -> None:
        """Wait for the tiers, then build the destination from what remains."""
        with self._cond:
            while self._running and self._failure is None:
                self._cond.wait(5)
            self._raise_failure()
            remaining = [v for level in sorted(self._levels) for v in self._levels[level]]
            self._levels = {}
        started = time.monotonic()
        remaining = self._reduce(remaining)
        if remaining:
            with self._bulk_load(), profile("vocab-merge"):
                self.destination.merge_many(remaining)
        _log.info("vocab tiered merge: %d shards -> destination in %.0fs total (final merge of %d run(s) %.0fs)",
                  self._accepted, time.monotonic() - self._started, len(remaining), time.monotonic() - started)
        self._shutdown()

    def abort(self) -> None:
        """Stop merging; used when counting failed. Never raises."""
        with self._cond:
            if self._failure is None:
                self._failure = RuntimeError("vocabulary merge aborted")
            self._cond.notify_all()
        self._shutdown()

    # -- internals -----------------------------------------------------------------
    def _raise_failure(self) -> None:
        if self._failure is not None:
            raise self._failure

    def _shutdown(self) -> None:
        if not self._finished:
            self._finished = True
            self._pool.shutdown(wait=True, cancel_futures=True)

    def _schedule(self) -> None:
        """Claim full groups, lowest level first. Caller holds the lock."""
        if self._failure is not None:
            return
        for level in sorted(self._levels):
            pool = self._levels[level]
            while len(pool) >= self.fan_in:
                group = pool[:self.fan_in]
                del pool[:self.fan_in]
                self._running += 1
                self._pool.submit(self._merge_group, level, group)

    def _new_run(self, group: list[CountView], level: int) -> CountView:
        path = self.directory / f"run-{level}-{uuid.uuid4().hex}.sqlite"
        try:
            run = VocabularyCounts(str(path), cache_size_mib=256)
            try:
                if self.sorter_threads:
                    run.db.execute(f"PRAGMA threads={self.sorter_threads}")
                run.merge_many(group)
            finally:
                run.close()
        except BaseException:
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(path) + suffix).unlink(missing_ok=True)
            raise
        return CountView(str(path), "trigram")

    def _merge_group(self, level: int, group: list[CountView]) -> None:
        try:
            started = time.monotonic()
            with profile("vocab-merge"):
                run = self._new_run(group, level + 1)
            event("vocabulary.tiered_merge", "run", level=level + 1, shards=len(group),
                  wall_seconds=time.monotonic() - started, run_bytes=Path(run.path).stat().st_size)
            with self._cond:
                self._running -= 1
                self._levels.setdefault(level + 1, []).append(run)
                if level == 0:
                    self._outstanding -= len(group)
                    self._merged += len(group)
                self._schedule()
                self._progress()
                self._cond.notify_all()
        except BaseException as exc:  # noqa: BLE001 - surfaced to the producer
            with self._cond:
                self._running -= 1
                if self._failure is None:
                    self._failure = exc
                self._cond.notify_all()

    def _reduce(self, views: list[CountView]) -> list[CountView]:
        """Merge the smallest leftovers, in parallel, until at most ``fan_in`` remain."""
        def size(view):
            return Path(view.path).stat().st_size

        level = 99
        while len(views) > self.fan_in:
            views = sorted(views, key=size)
            excess = len(views) - self.fan_in
            groups = []
            while excess > 0:
                take = min(self.fan_in, excess + 1)
                groups.append(views[:take])
                views = views[take:]
                excess -= take - 1
            futures = [self._pool.submit(self._new_run, group, level) for group in groups]
            views = views + [future.result() for future in futures]
        return views

    @contextmanager
    def _bulk_load(self):
        """An empty destination needs no write-ahead log: appending sorted keys is its only writer."""
        db = self.destination.db
        if db.execute("SELECT 1 FROM counts LIMIT 1").fetchone() is not None:
            yield
            return
        db.commit()
        # Only main: an unqualified journal_mode applies to every attached database,
        # and on a read-only WAL source (shared fold counts) it fails "disk I/O error".
        mode = db.execute("PRAGMA main.journal_mode").fetchone()[0]
        synchronous = db.execute("PRAGMA main.synchronous").fetchone()[0]
        if self.sorter_threads:
            db.execute(f"PRAGMA threads={self.sorter_threads}")
        db.execute("PRAGMA main.journal_mode=OFF")
        db.execute("PRAGMA main.synchronous=OFF")
        try:
            yield
        finally:
            db.execute(f"PRAGMA main.journal_mode={mode}")
            db.execute(f"PRAGMA main.synchronous={synchronous}")

    def _progress(self) -> None:
        now = time.monotonic()
        if now - self._last_log < 60:
            return
        self._last_log = now
        levels = {level: len(views) for level, views in sorted(self._levels.items()) if views}
        _log.info("vocab tiered merge: %d shards accepted, %d merged into runs, %d merges running, "
                  "waiting by level %s, %.0fs elapsed", self._accepted, self._merged, self._running,
                  levels, now - self._started)


class RangedMerge:
    """Merge closed shards through several writers, each owning one slice of the key space.

    One writer upserting every shard into one growing file is the limit on a large count:
    a shard's keys span the whole file, so each merge costs more as the file grows. On 54
    real archive shards (10% sample, 224M keys, 14.9 GiB) that writer took 581 s and
    TieredMerge 579 s, for shards counted in 115 s. Here the key space is cut into ranges
    at the first shard's quantiles; each range has its own file and thread, and every shard
    is read by all of them at once, each taking its slice by an index range scan. The
    slices are disjoint and ordered, so the destination is built at the end by appending
    them in order, which needs no lookups. Counts are exactly the sums a sequential merge
    gives. Receipts and signatures travel through the first writer.

    Like TieredMerge, nothing is durable until the final append commits: an interrupted
    count starts over.
    """

    def __init__(self, destination: VocabularyCounts, *, ranges: int = 8, max_unmerged: int | None = None) -> None:
        self.destination = destination
        self.directory = Path(destination.path).resolve().parent
        self.ranges = max(1, int(ranges))
        self.max_unmerged = max_unmerged or 2 * self.ranges
        self._cond = threading.Condition()
        self._shards: list[CountView] = []
        self._done = [0] * self.ranges        # shards each writer has finished
        self._released = 0
        self._closing = False
        self._failure: BaseException | None = None
        self._bounds: list | None = None
        self._paths = [self.directory / f"range-{i}-{uuid.uuid4().hex}.sqlite" for i in range(self.ranges)]
        self._threads: list[threading.Thread] = []
        self._started = time.monotonic()

    def add(self, view: CountView) -> None:
        """Accept one sealed shard; blocks while too many shards await the writers."""
        if self._bounds is None:
            self._bounds = self._cut(view)
            self._threads = [threading.Thread(target=self._write, args=(i,), name=f"vocab-range-{i}", daemon=True)
                             for i in range(self.ranges)]
            for thread in self._threads:
                thread.start()
        with self._cond:
            waited_since = None
            while len(self._shards) - min(self._done) >= self.max_unmerged and self._failure is None:
                waited_since = waited_since or time.monotonic()
                self._cond.wait(5)
            self._raise_failure()
            if waited_since is not None:
                event("vocabulary.ranged_merge", "backpressure", wall_seconds=time.monotonic() - waited_since)
            self._shards.append(view)
            self._cond.notify_all()

    def finish(self) -> None:
        """Wait for the writers, then append their slices to the destination in key order."""
        with self._cond:
            self._closing = True
            self._cond.notify_all()
        for thread in self._threads:
            thread.join()
        self._raise_failure()
        written = time.monotonic()
        db = self.destination.db
        empty = db.execute("SELECT 1 FROM counts LIMIT 1").fetchone() is None
        if empty:
            # Appending sorted, disjoint slices to an empty file needs no write-ahead log.
            db.commit()
            mode = db.execute("PRAGMA main.journal_mode").fetchone()[0]
            synchronous = db.execute("PRAGMA main.synchronous").fetchone()[0]
            db.execute("PRAGMA main.journal_mode=OFF")
            db.execute("PRAGMA main.synchronous=OFF")
        try:
            with profile("vocab-merge"):
                for path in self._paths if self._threads else ():
                    self.destination.merge(CountView(str(path), "trigram"))
        finally:
            if empty:
                db.execute(f"PRAGMA main.journal_mode={mode}")
                db.execute(f"PRAGMA main.synchronous={synchronous}")
        _log.info("vocab ranged merge: %d shards through %d writers in %.0fs, appended in %.0fs",
                  len(self._shards), self.ranges, written - self._started, time.monotonic() - written)

    def abort(self) -> None:
        """Stop merging; used when counting failed. Never raises."""
        with self._cond:
            if self._failure is None:
                self._failure = RuntimeError("vocabulary merge aborted")
            self._closing = True
            self._cond.notify_all()
        for thread in self._threads:
            thread.join()
        for path in self._paths:
            path.unlink(missing_ok=True)

    def _raise_failure(self) -> None:
        if self._failure is not None:
            raise self._failure

    def _cut(self, view: CountView) -> list:
        """Key-range bounds for each writer, from the first shard's quantiles."""
        db = sqlite3.connect(Path(view.path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            total = db.execute("SELECT count(*) FROM counts").fetchone()[0]
            cuts = []
            for i in range(1, self.ranges):
                row = db.execute("SELECT family, token FROM counts ORDER BY family, token LIMIT 1 OFFSET ?",
                                 (total * i // self.ranges,)).fetchone()
                if row is not None and (not cuts or row != cuts[-1]):
                    cuts.append(row)
        finally:
            db.close()
        edges = [None, *cuts, None]
        bounds = list(zip(edges, edges[1:]))
        # A tiny first shard can give fewer cuts; the spare writers then own nothing.
        return bounds + [(("\U0010ffff", b""), ("\U0010ffff", b""))] * (self.ranges - len(bounds))

    def _write(self, index: int) -> None:
        try:
            part = VocabularyCounts(str(self._paths[index]), check_same_thread=False, cache_size_mib=128)
            try:
                position = 0
                while True:
                    with self._cond:
                        while position >= len(self._shards) and not self._closing and self._failure is None:
                            self._cond.wait(5)
                        if self._failure is not None or position >= len(self._shards):
                            break
                        view = self._shards[position]
                    with profile("vocab-merge"):
                        part.merge(view, consume=False, key_range=self._bounds[index], receipts=index == 0)
                    position += 1
                    with self._cond:
                        self._done[index] = position
                        finished = min(self._done)
                        while self._released < finished:   # every writer has read these shards
                            Path(self._shards[self._released].path).unlink(missing_ok=True)
                            self._released += 1
                        self._cond.notify_all()
            finally:
                part.close()
        except BaseException as exc:  # noqa: BLE001 - surfaced to the producer
            with self._cond:
                if self._failure is None:
                    self._failure = exc
                self._cond.notify_all()


@dataclass(frozen=True)
class TrigramSource:
    path: str
    minimum: int


class DiskTrigramCandidates:
    """Look up packed triples in the shared counts DB with a bounded cache.

    Worker startup loads only the token dictionary, never the candidate list.
    SQLite's (family, token) primary key supports a range lookup per token pair.
    """

    def __init__(self, source: TrigramSource, cache_bytes: int = 16 * 1024 * 1024):
        self.db = sqlite3.connect(Path(source.path).resolve().as_uri() + "?mode=ro", uri=True,
                                 timeout=120)
        self.db.execute("PRAGMA cache_size=-8192")
        self.minimum = source.minimum
        self.token_ids = {token: i for i, token in self.db.execute("SELECT id, token FROM tokens")}
        state = self.db.execute("SELECT value FROM state WHERE key='readonly_sources'").fetchone()
        self.sources = [dict(alias="main",key="token",reverse=None,families={})]
        self.sources += _attach_count_sources(self.db, self.token_ids, json.loads(state[0]) if state else [])
        self.cache: OrderedDict[bytes, tuple[int, ...]] = OrderedDict()
        self.cache_bytes = cache_bytes
        self.used_bytes = 0

    def close(self):
        self.db.close()

    def _suffixes(self, prefix: bytes):
        if prefix in self.cache:
            self.cache.move_to_end(prefix)
            yield from self.cache[prefix]
            return
        values = []
        size = 128
        query,args = _frequency_query(self.db, self.sources, "trigram", prefix)
        rows = self.db.execute(f"SELECT token FROM ({query}) WHERE n>=?", (*args,self.minimum))
        try:
            for (key,) in rows:
                value = struct.unpack(">I", key[8:])[0]
                if size <= self.cache_bytes:
                    values.append(value)
                    size += 40  # int plus tuple slot, with room for cache overhead
                yield value
        finally:
            rows.close()
        if size <= self.cache_bytes:
            while self.cache and self.used_bytes + size > self.cache_bytes:
                _, evicted = self.cache.popitem(last=False)
                self.used_bytes -= 128 + len(evicted) * 40
            self.cache[prefix] = tuple(values)
            self.used_bytes += size

    def matches(self, paths):
        present = {self.token_ids[path]: path for path in paths if path in self.token_ids}
        ordered = sorted(present, key=present.__getitem__)
        for a, b in combinations(ordered, 2):
            prefix = struct.pack(">II", a, b)
            for c in self._suffixes(prefix):
                if c in present:
                    yield present[a], present[b], present[c]
