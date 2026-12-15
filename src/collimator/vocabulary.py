"""Exact document frequencies with a bounded write cache and disk overflow.

N-grams use packed token IDs rather than repeating long taxonomy paths in every
SQLite key. Workers own disjoint documents; their files are merged by token
identity. No frequency counts are discarded under memory pressure.

Combination families (bigram, trigram, tiered n-grams) are kept as each
document's token sets, never expanded while counting: a malware PE row alone
holds about 150,000 triples, almost none of which can rank. Their counts are
made when a query needs them, by collimator-combinations (see combinations.py):
every combination counted at least ``floor`` times, exactly, with the floor set
so the query is answered; a query that needs more lowers the floor.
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
import time
from collections import OrderedDict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import combinations, islice
from pathlib import Path
import uuid

# Separates the sets of a multi-set document in its packed key; never a token id.
_SEPARATOR = 0xFFFFFFFF
# Orders kept as token sets and counted by collimator-combinations; others count directly.
_SET_ORDERS = (2, 3, 4)
# Combinations a set family's counts hold at least, when a query asks for fewer:
# the trigram shortlist pages through 4096 + 8192 + 16384 + 32768 of them.
_COMBINE_RANK = 65_536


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
            tokens = dict(db.execute("SELECT id, token FROM tokens"))
            state = db.execute("SELECT value FROM state WHERE key='readonly_sources'").fetchone()
            sources = [dict(alias="main", key="token", reverse=None, families={})]
            sources += _attach_count_sources(db, {token:i for i,token in tokens.items()}, json.loads(state[0]) if state else [])
            set_sources = _set_sources(db, sources, {token: i for i, token in tokens.items()})
            inputs = _set_inputs(db, set_sources, self.family)
            if inputs is not None:
                _, found = _combine(db, set_sources, tokens, self.family, inputs, 1, None)
                for key, n in found:
                    yield _name(bytes(key), tokens), int(n)
                return
            query,args = _frequency_query(db, sources, self.family)
            for key, n in db.execute(query,args):
                yield _name(key, tokens), n
        finally:
            db.close()


def _set_sources(db, sources, token_ids):
    """Each source's alias and its token id -> this database's id (None when identical)."""
    out = []
    for source in sources:
        alias = source["alias"]
        if alias == "main":
            out.append((alias, None))
            continue
        mapping = {old: token_ids[token] for old, token in db.execute(f"SELECT id, token FROM {alias}.tokens")}
        out.append((alias, None if all(old == new for old, new in mapping.items()) else mapping))
    return out


def _in_token_order(family: str, tokens: Iterable[str]) -> list[str]:
    """A set's tokens, which must be distinct and sorted: combination keys follow that order."""
    tokens = list(tokens)
    if any(a >= b for a, b in zip(tokens, tokens[1:])):
        raise ValueError(f"{family} token sets must list each token once, in sorted order: {tokens[:4]}")
    return tokens


def _has_table(db, alias, table):
    return db.execute(f"SELECT 1 FROM {alias}.sqlite_master WHERE type='table' AND name=?",
                      (table,)).fetchone() is not None


def _set_inputs(db, sources, family):
    """A set family's order and the size of its stored token sets, or None for other families."""
    orders, fingerprint, documents = set(), [], 0
    for alias, _ in sources:
        for table in ("signatures", "documents"):
            if not _has_table(db, alias, table):
                fingerprint.append([0, 0])
                continue
            rows = db.execute(f"SELECT gram_order, count(*), sum(n) FROM {alias}.{table} WHERE family=?"
                              " GROUP BY gram_order", (family,)).fetchall()
            orders.update(row[0] for row in rows)
            fingerprint.append([sum(row[1] for row in rows), sum(row[2] for row in rows)])
            documents += sum(row[1] for row in rows)
    if not orders:
        return None
    if len(orders) != 1:
        raise ValueError(f"{family} token sets have several orders: {sorted(orders)}")
    return dict(order=orders.pop(), documents=documents, fingerprint=fingerprint)


def _combine(db, sources, tokens, family, inputs, minimum, rank):
    """(threshold, counts) of ``family``'s combinations; see combinations.count."""
    import numpy as np
    from . import combinations as native

    def sets(blob, mapping):
        ids = np.frombuffer(blob, dtype=">u4")
        if mapping is not None:
            ids = np.fromiter((_SEPARATOR if i == _SEPARATOR else mapping[i] for i in ids.tolist()),
                              dtype=">u4", count=len(ids))
        cuts = np.flatnonzero(ids == _SEPARATOR)
        return np.split(ids, cuts + 1) if len(cuts) else [ids]

    def documents():
        for alias, mapping in sources:
            for table in ("signatures", "documents"):
                if not _has_table(db, alias, table):
                    continue
                rows = db.execute(f"SELECT token, n FROM {alias}.{table} WHERE family=?", (family,))
                for blob, n in rows:
                    parts = [ids[ids != _SEPARATOR] for ids in sets(blob, mapping)]
                    yield native.encode(n, parts)

    order = sorted(tokens, key=tokens.__getitem__)
    with profile("vocab-combine"):
        return native.count(inputs["order"], minimum, 2**62 if rank is None else rank, order,
                            inputs["documents"], documents())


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
                 stable_token_ids: bool = True) -> None:
        self.path = path
        self.buffer_size = max(1, buffer_size)
        # Per key: count, first document, last document since the last write.
        self.pending: OrderedDict[tuple[str, bytes], list] = OrderedDict()
        # A set family's documents, as token sets, by (family, order, packed sets):
        # single-set documents in `signatures`, multi-set ones in `documents`, each
        # with how many documents it stands for. Repeated sets are stored once.
        self.signatures: dict[tuple[str, int, bytes], int] = {}
        self.documents: dict[tuple[str, int, bytes], int] = {}
        self.signature_bytes = max(0, signature_bytes)
        self.signature_size = 0
        self.signature_documents = 0
        self.stable_token_ids = stable_token_ids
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
        for table in ("signatures", "documents"):
            self.db.execute(
                f"{create} {table} (family TEXT, gram_order INTEGER, token BLOB, n INTEGER NOT NULL,"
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
            while index in self.tokens or index == _SEPARATOR:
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

        ``token_sets`` are all of the document's token tuples (one per file), each in
        token order. The document is kept as its distinct sets (one set is kept as a
        signature) and combined when counts are read. ``document`` is accepted for
        symmetry; distinctness is within this call.
        """
        if order not in _SET_ORDERS:
            for tokens in token_sets:
                self.increment_combinations(family, tokens, order, document)
            return
        packed = sorted({struct.pack(f">{len(ids)}I", *ids) for ids in (
            [self._token_id(token) for token in _in_token_order(family, tokens)]
            for tokens in token_sets) if len(ids) >= order})
        if len(packed) <= 1:
            for key in packed:
                self._queue(self.signatures, (family, order, key), 1)
            return
        self._queue(self.documents, (family, order, struct.pack(">I", _SEPARATOR).join(packed)), 1)

    def _queue(self, table: dict, key: tuple[str, int, bytes], n: int) -> None:
        if key not in table:
            # Includes dict/tuple/bytes/int overhead, with conservative slack.
            self.signature_size += len(key[2]) + 256
        table[key] = table.get(key, 0) + n
        self.signature_documents += n
        if self.signature_size >= self.signature_bytes:
            self.flush_signatures()

    def group_combinations(self, family: str, tokens: Iterable[str], order: int,
                           *, n: int = 1) -> None:
        """Count n documents holding this one token set (in token order)."""
        if order not in _SET_ORDERS:
            self.increment_combinations(family, tokens, order, None, n=n)
            return
        ids = tuple(self._token_id(token) for token in _in_token_order(family, tokens))
        if len(ids) < order:
            return
        self._queue(self.signatures, (family, order, struct.pack(f">{len(ids)}I", *ids)), n)

    @timed("vocabulary.signatures")
    def flush_signatures(self) -> None:
        if not self.signatures and not self.documents:
            return
        event("vocabulary.signatures", "counts", documents=self.signature_documents,
              signatures=len(self.signatures) + len(self.documents), estimated_bytes=self.signature_size)
        for table, queued in (("signatures", self.signatures), ("documents", self.documents)):
            self.db.executemany(
                f"INSERT INTO {table} VALUES (?, ?, ?, ?) ON CONFLICT(family, gram_order, token)"
                " DO UPDATE SET n=n+excluded.n",
                ((*key, n) for key, n in queued.items()),
            )
            queued.clear()
        self.db.commit()
        self.signature_size = self.signature_documents = 0

    def materialize(self) -> None:
        """Write everything queued. Combination counts are made when read (see ``complete``)."""
        self.flush()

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
    def merge(self, view: CountView, *, consume: bool = True) -> None:
        """Add a closed shard's counts, token sets and batch receipts to this file."""
        self.flush()
        self.db.execute("ATTACH DATABASE ? AS vocab_batch",
                        (Path(view.path).resolve().as_uri() + "?mode=ro",))
        try:
            state = self.db.execute("SELECT value FROM vocab_batch.state WHERE key='readonly_sources'").fetchone()
            if state and json.loads(state[0]):
                raise ValueError("cannot merge a composite count view; attach its original sources")
            incoming = list(self.db.execute("SELECT id FROM vocab_batch.batches"))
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
            self.db.execute(
                "INSERT INTO counts"
                f" SELECT family, {key} AS mapped, n, NULL, NULL"
                f" FROM vocab_batch.counts WHERE true ORDER BY {ordering}"
                " ON CONFLICT(family, token) DO UPDATE SET n=n+excluded.n,"
                " first_document=NULL, document=NULL",
            )
            if key != "token":
                self.db.create_function("vocab_remap_sets", 1, _packed_remapper(
                    {**mapping, _SEPARATOR: _SEPARATOR}), deterministic=True)
            for table in ("signatures", "documents"):
                if not _has_table(self.db, "vocab_batch", table):
                    continue
                mapped = "token" if key == "token" else "vocab_remap_sets(token)"
                order = "family, gram_order, token" if key == "token" else "family, gram_order, mapped"
                self.db.execute(
                    f"INSERT INTO {table}"
                    f" SELECT family, gram_order, {mapped} AS mapped, n FROM vocab_batch.{table}"
                    f" WHERE true ORDER BY {order}"
                    " ON CONFLICT(family, gram_order, token) DO UPDATE SET n=n+excluded.n"
                )
            # Counts and their completion markers commit together. A killed
            # merge rolls both back, so a restart can safely repeat its batch.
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
            self.db.create_function("vocab_remap_sets", 1, None)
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
            selections, receipts = [], []
            sets = {"signatures": [], "documents": []}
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
                    key = set_key = "token"
                    if any(old != new for old, new in mapping.items()):
                        function = f"vocab_group_remap_{i}"
                        self.db.create_function(function, 1, _packed_remapper(mapping), deterministic=True)
                        self.db.create_function(f"{function}_sets", 1, _packed_remapper(
                            {**mapping, _SEPARATOR: _SEPARATOR}), deterministic=True)
                        functions += [function, f"{function}_sets"]
                        key, set_key = f"{function}(token)", f"{function}_sets(token)"
                    selections.append(f"SELECT family,{key} AS token,n FROM {alias}.counts")
                    receipts.append(alias)
                    for table, selected in sets.items():
                        if _has_table(self.db, alias, table):
                            selected.append(f"SELECT family,gram_order,{set_key} AS token,n FROM {alias}.{table}")
                if selections:
                    self.db.execute(
                        "INSERT INTO counts SELECT family,token,sum(n),NULL,NULL FROM (" +
                        " UNION ALL ".join(selections) + ") WHERE true GROUP BY family,token "
                        "ON CONFLICT(family,token) DO UPDATE SET n=n+excluded.n,first_document=NULL,document=NULL")
                for table, selected in sets.items():
                    if selected:
                        self.db.execute(
                            f"INSERT INTO {table} SELECT family,gram_order,token,sum(n) FROM (" +
                            " UNION ALL ".join(selected) + ") WHERE true GROUP BY family,gram_order,token "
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
                raise ValueError("a shared count source must not itself attach sources")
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

    def _combined(self, family: str, minimum: int, rank: int | None) -> dict | None:
        """Make ``family``'s counts answer a query over counts >= ``minimum``.

        ``rank``: the query takes the ``rank`` most frequent (None: all of them).
        Families counted directly hold all their counts; this returns None for them.
        For a set family, main.counts then holds exactly the combinations counted at
        least ``floor`` times, and this returns the state {floor, stored, inputs}. A
        query is answered exactly when floor <= minimum, or when it takes no more than
        the ``stored`` most frequent: callers lower the floor (``complete``) otherwise.
        """
        self.flush()
        minimum = max(1, int(minimum))
        sources = _set_sources(self.db, self._sources(), self.token_ids)
        inputs = _set_inputs(self.db, sources, family)
        if inputs is None:
            return None
        state_key = f"combined:{family}"
        state = self.state(state_key)
        if state is not None and state["inputs"] == inputs["fingerprint"] and (
                state["floor"] <= minimum or (rank is not None and state["stored"] >= rank)):
            return state
        if state is None and self.db.execute("SELECT 1 FROM counts WHERE family=? LIMIT 1", (family,)).fetchone():
            raise ValueError(f"{family} has both direct counts and token sets")
        started = time.monotonic()
        threshold, found = _combine(self.db, sources, self.tokens, family, inputs, minimum,
                                    None if rank is None else max(rank, _COMBINE_RANK))
        try:
            self.db.execute("DELETE FROM counts WHERE family=?", (family,))
            self.db.executemany("INSERT INTO counts VALUES (?, ?, ?, NULL, NULL)",
                                ((family, packed.tobytes(), int(n)) for packed, n in found))
            state = dict(floor=int(threshold), stored=len(found), inputs=inputs["fingerprint"])
            self.db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (state_key, json.dumps(state)))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        for cached in [k for k in self._qualified_frequencies if k[0] == family]:
            self.db.execute(f"DROP TABLE {self._qualified_frequencies.pop(cached)}")
        _log.info("vocab %s: %d documents -> %d combinations counted at least %d times (minimum %d) in %.1fs",
                  family, inputs["documents"], len(found), threshold, minimum, time.monotonic() - started)
        return state

    def complete(self, family: str, minimum: int) -> None:
        """Hold every count of ``family`` that is at least ``minimum``."""
        self._combined(family, minimum, None)

    def iter_counts(self, family=None):
        """Read the logical counts, including attached sources, for inspection."""
        self.materialize()
        sources = self._sources()
        families = [family] if family is not None else sorted({row[0] for source in sources
            for row in self.db.execute(f"SELECT DISTINCT family FROM {source['alias']}.counts")} | {
            row[0] for alias, _ in _set_sources(self.db, sources, self.token_ids)
            for table in ("signatures", "documents") if _has_table(self.db, alias, table)
            for row in self.db.execute(f"SELECT DISTINCT family FROM {alias}.{table}")})
        for name in families:
            self.complete(name, 1)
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
        self.complete(family, minimum)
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
        state = self._combined(family, minimum, limit)
        page = self._ranked_page(family, limit, minimum, after)
        if state is not None and len(page) < limit and state["floor"] > minimum:
            self.complete(family, minimum)  # the page reached past the stored counts
            page = self._ranked_page(family, limit, minimum, after)
        return page

    def _ranked_page(self, family, limit, minimum, after):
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
        self.complete(family, minimum)
        query,args = self._family_query(family,minimum)
        return sorted(_name(key, self.tokens) for key, in self.db.execute(
            f"SELECT token FROM ({query}) WHERE n>=?", (*args,minimum),
        ))

    def top(self, family: str, limit: int, minimum: int, *, benign_family: str = "",
            benign_ceiling: int = 0) -> list[str]:
        """Filter before ranking; resolve cutoff ties by names, not local IDs."""
        if limit <= 0:
            return []
        if benign_family:
            # Benign counts exist only for the candidates counted when they were made.
            self.complete(family, minimum)
        state = self._combined(family, minimum, limit)
        selected = self._top(family, limit, minimum, benign_family=benign_family, benign_ceiling=benign_ceiling)
        if state is not None and len(selected) < limit and state["floor"] > minimum:
            self.complete(family, minimum)  # fewer than limit were stored
            selected = self._top(family, limit, minimum, benign_family=benign_family, benign_ceiling=benign_ceiling)
        return selected

    def _top(self, family, limit, minimum, *, benign_family, benign_ceiling):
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
