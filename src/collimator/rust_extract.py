"""Feature extraction with scan's serving extractor (rust/extract-rows).

The extractor that scores files at serving time also extracts training rows, so
a model's training features and the features it is served are one computation.
A worker passes each row's files as hopper stores them (placement plus the
compressed report) and gets sparse rows back; nothing is decoded in Python.

Rows the extractor does not read (stored generations before v8, reports that do
not decode) come back as None, and the caller extracts those the Python way.
See rust/extract-rows/src/main.rs for the wire format.

A mirror may have a document store beside it (``documents_for``): every file
parsed once by scan when the mirror was made. An extractor given the store reads
each file's document by sample id and never a report.
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

_NO_PARENT = 0xFFFFFFFF
# A mirror's document store: beside the mirror, named for it.
DOCUMENTS_SUFFIX = ".documents"


def binary() -> str | None:
    """COLLIMATOR_RUST_EXTRACTOR, else the repository's release build, else PATH."""
    configured = os.environ.get("COLLIMATOR_RUST_EXTRACTOR")
    if configured:
        return configured
    built = Path(__file__).resolve().parents[2] / "rust/target/release/collimator-extract-rows"
    if built.is_file():
        return str(built)
    return shutil.which("collimator-extract-rows")


@dataclass(frozen=True)
class StoredFile:
    """One file of a row: where it sat, and its report as stored (zstd JSON; b"" for none)."""
    id: int
    depth: int
    parent: int | None
    size: int
    path: str
    file_type: str
    sha: str
    report: bytes
    sample: int = -1  # the file's sample id: what a document store reads it by


@functools.lru_cache(maxsize=8)
def version(executable: str) -> dict:
    """What ``executable --version`` reports ({} for a build that reports nothing)."""
    try:
        done = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=60, check=False)
        return json.loads(done.stdout) if done.returncode == 0 else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def row_request(item: dict) -> tuple[bool, list[StoredFile]]:
    """A fetched row as the extractor reads it: whether it is a member graded alone, and its files."""
    from . import data  # noqa: PLC0415

    entries = item["cleave_result"]["files"]
    return entries[0]["depth"] == data.MEMBER_DEPTH, [
        StoredFile(e["id"], e["depth"], e.get("pid"), e["size"], e["path"], e["type"],
                   e["sha"], e[data.STORED_REPORT], e[data.STORED_SAMPLE]) for e in entries]


@dataclass(frozen=True)
class Extracted:
    columns: np.ndarray  # uint32
    values: np.ndarray   # float32
    risk: int            # the first file's risk: the row's score


def _string(value: str) -> bytes:
    data = value.encode("utf-8", "surrogatepass")
    return struct.pack("<I", len(data)) + data


def _encode(rows: list[tuple[int, list[StoredFile]]], documents: bool = False) -> bytes:
    """``rows`` are (flags, files): flag 1 marks a member row, graded alone.

    With ``documents`` each file is named by its sample id where its report would be.
    """
    parts = [struct.pack("<I", len(rows))]
    for flags, files in rows:
        parts.append(struct.pack("<BI", int(flags), len(files)))
        for f in files:
            parent = _NO_PARENT if f.parent is None else f.parent
            parts.append(struct.pack("<IIIQ", f.id, f.depth, parent, f.size))
            parts += [_string(f.path), _string(f.file_type), _string(f.sha)]
            if documents:
                if f.sample < 0:
                    raise ValueError(f"file {f.id} has no sample id for the document store")
                parts.append(struct.pack("<IQ", 8, f.sample))
            else:
                parts.append(struct.pack("<I", len(f.report)))
                parts.append(f.report)
    return b"".join(parts)


def documents_for(db: str | Path) -> Path | None:
    """The document store of mirror ``db``, if one was built from this very mirror."""
    from . import data  # noqa: PLC0415

    built = data.mirror_revision(db)
    if built is None:
        return None
    store = Path(str(db) + DOCUMENTS_SUFFIX)
    try:
        return store if (store / "revision").read_text().strip() == built else None
    except OSError:
        return None


class _Command:
    """One collimator-extract-rows process; use as a context manager."""

    documents = False

    def __init__(self, arguments: list[str], executable: str | None = None) -> None:
        executable = executable or binary()
        if executable is None:
            raise FileNotFoundError("collimator-extract-rows is not built: run `make rust`")
        self._process = subprocess.Popen(
            [executable, *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )

    def _send(self, rows: list[tuple[int, list[StoredFile]]]):
        stdin, stdout = self._process.stdin, self._process.stdout
        assert stdin is not None and stdout is not None
        stdin.write(_encode(rows, self.documents))
        stdin.flush()
        return stdout

    def _read(self, stdout, n: int) -> bytes:
        data = stdout.read(n)
        if len(data) < n:
            raise RuntimeError(f"collimator-extract-rows exited ({self._process.poll()})")
        return data

    def close(self) -> None:
        if self._process.poll() is None:
            assert self._process.stdin is not None
            self._process.stdin.write(struct.pack("<I", 0))
            self._process.stdin.close()
            self._process.wait(timeout=30)

    def abandon(self) -> None:
        """Stop a process that failed mid-answer: its pipes are out of step."""
        if self._process.poll() is None:
            self._process.kill()
            self._process.wait(timeout=30)

    def __enter__(self):
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class MultiRustExtractor(_Command):
    """One extractor process for several feature specs: each row is parsed once.

    Scan parses a row with every input any of the specs reads and projects the
    one parse into each, as serving scores one parse on many routes.
    """

    def __init__(self, spec_paths: list[str | Path], executable: str | None = None,
                 documents: str | Path | None = None) -> None:
        if not spec_paths:
            raise ValueError("an extractor needs at least one feature spec")
        self.specs = len(spec_paths)
        self.documents = documents is not None
        arguments = [str(path) for path in spec_paths]
        if documents is not None:
            arguments = ["--documents", str(documents), *arguments]
        super().__init__(arguments, executable)

    def extract_all(self, rows: list[tuple[bool, list[StoredFile]]]) -> list[list[Extracted | None]]:
        """Per spec, sparse features per row (``member`` rows are graded alone), None where not read."""
        out: list[list[Extracted | None]] = [[] for _ in range(self.specs)]
        if not rows:
            return out
        stdout = self._send([(1 if member else 0, files) for member, files in rows])
        for _ in rows:
            for per_spec in out:
                count, risk = struct.unpack("<iq", self._read(stdout, 12))
                if count < 0:
                    per_spec.append(None)
                    continue
                body = self._read(stdout, 8 * count)
                per_spec.append(Extracted(
                    np.frombuffer(body, dtype="<u4", count=count),
                    np.frombuffer(body, dtype="<f4", count=count, offset=4 * count),
                    risk,
                ))
        return out


class RustExtractor(MultiRustExtractor):
    """One extractor process for one feature spec."""

    def __init__(self, spec_path: str | Path, executable: str | None = None,
                 documents: str | Path | None = None) -> None:
        super().__init__([spec_path], executable, documents)

    def extract(self, rows: list[tuple[bool, list[StoredFile]]]) -> list[Extracted | None]:
        """Sparse features per row (``member`` rows are graded alone), None where not read."""
        return self.extract_all(rows)[0]



class KeywordCounter(_Command):
    """Keyword document frequencies of rows, from the words their documents hold."""

    documents = True

    def __init__(self, sources: tuple[str, ...] | list[str], documents: str | Path,
                 executable: str | None = None) -> None:
        self.sources = tuple(sources)
        super().__init__(["--documents", str(documents), "--count-keywords", *self.sources], executable)

    def count(self, rows: list[tuple[bool, list[StoredFile]]]) -> tuple[dict[str, dict[str, int]], list[int], int]:
        """Per source, the rows each word appears in; the indices of rows not read; and
        how many rows read have a finding with a blank description."""
        if not rows:
            return {source: {} for source in self.sources}, [], 0
        stdout = self._send([(1 if member else 0, files) for member, files in rows])
        (unread_count,) = struct.unpack("<I", self._read(stdout, 4))
        unread = list(struct.unpack(f"<{unread_count}I", self._read(stdout, 4 * unread_count)))
        (missing,) = struct.unpack("<I", self._read(stdout, 4))
        counts: dict[str, dict[str, int]] = {}
        for source in self.sources:
            (words,) = struct.unpack("<I", self._read(stdout, 4))
            table: dict[str, int] = {}
            for _ in range(words):
                (length,) = struct.unpack("<I", self._read(stdout, 4))
                word = self._read(stdout, length).decode("utf-8")
                (table[word],) = struct.unpack("<I", self._read(stdout, 4))
            counts[source] = table
        return counts, unread, missing
