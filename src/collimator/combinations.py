"""Exact counts of the most frequent token pairs or triples, by rust/combinations.

Vocabulary discovery keeps each document's token sets (see ``VocabularyCounts``)
and asks for combination counts only when it ranks them. Counting every pair
and triple of every document was most of discovery's time; almost none of them
can rank. A combination occurs in no more documents than each of its parts, so
the counter picks a threshold T >= minimum at which at least ``rank``
combinations reach T (or T = minimum when fewer exist) and counts only
combinations whose parts all reach T: every combination with count >= T,
exactly. Any top-``rank`` query over counts >= minimum is answered by those.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
from collections.abc import Iterable, Sequence
from itertools import combinations
from math import comb
from pathlib import Path

import numpy as np

_BINARY = "collimator-combinations"


def binary() -> str:
    """COLLIMATOR_COMBINATIONS_BIN, else the repository's release build, else PATH."""
    configured = os.environ.get("COLLIMATOR_COMBINATIONS_BIN")
    if configured:
        return configured
    built = Path(__file__).resolve().parents[2] / "rust/target/release" / _BINARY
    if built.is_file():
        return str(built)
    found = shutil.which(_BINARY)
    if found:
        return found
    raise FileNotFoundError(
        f"{_BINARY} is not built: run `make rust` (cargo build --release in rust/)")


Document = tuple[int, Sequence[Sequence[int]]]   # (weight, sets of token ids in token order)


def encode(weight: int, sets: Sequence[Sequence[int]]) -> bytes:
    """One document of a request: how many documents it stands for, and its token sets."""
    parts = [struct.pack("<QI", weight, len(sets))]
    for ids in sets:
        parts.append(struct.pack("<I", len(ids)))
        parts.append(np.asarray(ids, dtype="<u4").tobytes())
    return b"".join(parts)


def count(order: int, minimum: int, rank: int, tokens: Sequence[int], n_documents: int,
          documents: Iterable[bytes]) -> tuple[int, np.ndarray]:
    """(threshold, counts): counts is a structured array of ("key", packed big-endian ids) and ("n", u8).

    ``tokens`` lists every token id in token order, the order each set lists its ids;
    ``documents`` are ``n_documents`` encoded documents (``encode``).
    """
    process = subprocess.Popen([binary()], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdin is not None and process.stdout is not None
    try:
        process.stdin.write(struct.pack("<IQQI", order, minimum, min(rank, 2**63), len(tokens)))
        process.stdin.write(np.asarray(tokens, dtype="<u4").tobytes())
        process.stdin.write(struct.pack("<Q", n_documents))
        written = 0
        for document in documents:
            process.stdin.write(document)
            written += 1
        if written != n_documents:
            raise ValueError(f"{written} documents written, {n_documents} announced")
        process.stdin.close()
        output = process.stdout.read()
    finally:
        if not process.stdin.closed:
            process.stdin.close()
        returncode = process.wait()
    if returncode != 0:
        raise RuntimeError(f"{_BINARY} failed ({returncode})")
    threshold, found = struct.unpack_from("<QQ", output)
    dtype = np.dtype([("key", f"V{4 * order}"), ("n", "<u8")])
    if len(output) != 16 + found * dtype.itemsize:
        raise RuntimeError(f"{_BINARY} returned a truncated answer")
    return threshold, np.frombuffer(output, dtype=dtype, count=found, offset=16)


def reference(order: int, minimum: int, rank: int, tokens: Sequence[int],
              documents: Sequence[Document]) -> tuple[int, dict[bytes, int]]:
    """``count`` by brute force, for tests: every combination, then the same threshold rule."""
    totals: dict[tuple[int, ...], int] = {}
    for weight, sets in documents:
        keys = {key for ids in sets for key in combinations(ids, order)}
        for key in keys:
            totals[key] = totals.get(key, 0) + weight
    minimum = max(1, minimum)
    per_token: dict[int, int] = {}
    for weight, sets in documents:
        for token in {t for ids in sets for t in ids}:
            per_token[token] = per_token.get(token, 0) + weight
    ranked = sorted(per_token.values(), reverse=True)
    needed = next((p for p in range(order, len(ranked) + 1)
                   if comb(p, order) >= rank), None)
    threshold = minimum if needed is None else max(minimum, ranked[needed - 1])
    while True:
        found = {key: n for key, n in totals.items() if n >= threshold}
        if len(found) >= rank or threshold <= minimum:
            break
        threshold = max(minimum, threshold // 2)
    return threshold, {struct.pack(f">{order}I", *key): n for key, n in found.items()}
