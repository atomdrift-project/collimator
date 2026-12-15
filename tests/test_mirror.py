"""The mirror answers every question data.py asks as the database it copies does.

The sync runs on a SQLite hopper database through a connection that reads its
PostgreSQL spelling, in threads in place of spawned workers.
"""

import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from collimator import cache_identity, data, demo, mirror

_LOCATIONS = (
    "SELECT sample_id, path, source, feed, mtime, seen_at FROM ("
    " SELECT *, row_number() OVER (PARTITION BY sample_id ORDER BY seen_at DESC, path) AS n"
    " FROM locations WHERE sample_id IN (SELECT value FROM json_each(?))) WHERE n = 1 ORDER BY sample_id"
)


class PostgresSpelling(sqlite3.Connection):
    """SQLite that runs the sync's PostgreSQL queries; data.py's own pass through."""

    def execute(self, sql, params=()):
        if "%s" not in sql:
            return super().execute(sql, params)
        params = [json.dumps(p) if isinstance(p, list) else p for p in params]
        if "DISTINCT ON" in sql:
            return super().execute(_LOCATIONS, params)
        sql = re.sub(r"= ANY\(%s\)", "IN (SELECT value FROM json_each(%s))", sql.replace("::text", ""))
        return super().execute(sql.replace("%s", "?"), params)


def _archive(row_id, label, *, nested=True):
    files = [{"type": "zip", "risk": 2},
             {"id": 1, "path": "lib/a.js", "type": "javascript", "risk": 3, "size": 10},
             {"id": 2, "path": "lib/b.py", "type": "python", "risk": 1, "size": 20}]
    if nested:
        files.append({"id": 3, "pid": 1, "path": "inner.sh", "type": "shell", "risk": 4})
    return {"id": row_id, "label": label, "report": {"files": files}, "path": f"{label}/archive-{row_id}.zip"}


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "hopper.db"
    demo.create_demo_db(path, n_benign=40, n_malware=40)
    with sqlite3.connect(path) as conn:
        for row in (_archive(500, "bad"), _archive(501, "good", nested=False), _archive(502, "bad")):
            row = dict(row)
            demo.add_report(conn, row.pop("id"), row.pop("report"), **row)
        demo.add_sample(conn, sha256="a1" * 32, label="bad", outcome="error", file_type="pe", path="bad/e")
        demo.add_sample(conn, sha256="a2" * 32, label="good", outcome=None, file_type="pe")
        demo.add_sample(conn, sha256="a3" * 32, label="good", label_source="conflict",
                        report={"risk": 1}, file_type="pe")
        demo.add_sample(conn, sha256="a4" * 32, label="unknown", report={"risk": 1}, file_type="pe")
        demo.add_sample(conn, sha256="a5" * 32, label="bad", report=None, file_type="pe")
        # Two locations: the newest is the one data.py reads.
        last = demo.add_sample(conn, sha256="a6" * 32, label="bad", report={"risk": 2}, file_type="pe",
                               path="bad/old", mtime="2026-01-01")
        conn.execute("INSERT INTO locations (path, sample_id, seen_at) VALUES ('bad/new', ?, '2099-01-01')",
                     (last,))
    return path


def _sync(monkeypatch, source, directory, max_id):
    monkeypatch.setattr(mirror, "_source", lambda dsn, snapshot=None: sqlite3.connect(
        dsn, factory=PostgresSpelling, check_same_thread=False))
    monkeypatch.setattr(mirror, "_export", lambda owner, max_id: ("snapshot", [0, max_id // 2, max_id]))
    monkeypatch.setattr(mirror, "_pool", lambda workers: ThreadPoolExecutor(workers))
    monkeypatch.setattr(mirror, "_COPY_CHUNK", 7)  # many shards, merged in order
    return mirror.sync(str(source), directory, max_id, workers=3)


@pytest.fixture
def built(monkeypatch, source, tmp_path):
    max_id = data.snapshot_max_id(source)
    return _sync(monkeypatch, source, tmp_path / "mirror", max_id), max_id


@pytest.mark.parametrize("arguments", [
    {"scores": "none"}, {"scores": "bad"}, {"scores": "all", "with_path": True},
    {"scores": "none", "file_types": ("pe", "zip")}, {"min_score": 3}, {"partitions": ("train",)},
])
def test_listing_is_the_sources(source, built, monkeypatch, arguments):
    monkeypatch.delenv(data.CORPUS_PASS_CACHE_ENV, raising=False)
    path, max_id = built
    expected = list(data.stream_corpus(source, max_id=max_id, **arguments))
    assert expected
    assert list(data.stream_corpus(path, max_id=max_id, **arguments)) == expected


@pytest.mark.parametrize("arguments", [
    {}, {"file_types": ("pe", "zip")}, {"file_types": ("javascript",)}, {"min_score": 3},
])
def test_counts_are_what_the_pass_yields(source, built, monkeypatch, arguments):
    monkeypatch.delenv(data.CORPUS_PASS_CACHE_ENV, raising=False)
    path, max_id = built
    with sqlite3.connect(path) as conn:  # rows of every kind the pass drops, on the mirror itself
        conn.execute("UPDATE corpus SET stub = 1, scanned = 0 WHERE id = (SELECT min(id) FROM corpus"
                     " WHERE label = 'good')")
        conn.execute("UPDATE corpus SET filler = 1, scanned = 0 WHERE id = (SELECT min(id) FROM corpus"
                     " WHERE label = 'bad')")
        conn.execute("UPDATE corpus SET readable = 0, scanned = 0 WHERE id = (SELECT max(id) FROM corpus"
                     " WHERE label = 'bad')")
    for db in (source, path):
        expected = {}
        for row in data.stream_corpus(db, max_id=max_id, scores="none", **arguments):
            expected[(row.file_type, row.label)] = expected.get((row.file_type, row.label), 0) + 1
        assert data.corpus_counts(db, max_id=max_id, **arguments) == expected


def test_reports_are_the_sources(source, built):
    path, max_id = built
    ids = [row.row_id for row in data.stream_corpus(source, max_id=max_id, scores="none")]
    assert {500, 501, 502} <= set(ids)
    for stored in (False, True):
        expected = {k: v for _, rows in data.iter_cleave_result_batches(source, ids, stored=stored)
                    for k, v in rows.items()}
        got = {k: v for _, rows in data.iter_cleave_result_batches(path, ids, stored=stored)
               for k, v in rows.items()}
        assert got == expected
    assert len(got[500]["cleave_result"]["files"]) == 4


def test_mirror_holds_the_labeled_and_their_members_only(built):
    path, _ = built
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        labels = dict(conn.execute("SELECT label, count(*) FROM samples GROUP BY label"))
        assert labels["unknown"] == 3 + 2 + 3  # the archives' members, not the unlabeled sample
        assert conn.execute("SELECT path FROM locations WHERE path LIKE 'bad/%' AND path IN"
                            " ('bad/old', 'bad/new')").fetchall() == [("bad/new",)]
        assert conn.execute("SELECT count(*) FROM corpus WHERE NOT usable").fetchone()[0] == 2
        meta = dict(conn.execute("SELECT key, value FROM mirror_meta"))
    assert json.loads(meta["counts"])["corpus"] > 0
    assert mirror.live_dsn(path) == meta["source"]


def test_a_rebuild_is_a_new_corpus_and_a_resume_is_not(monkeypatch, source, built, tmp_path):
    path, max_id = built
    first = (cache_identity.database_revision(path), cache_identity.pinned_corpus_identity(path))
    assert _sync(monkeypatch, source, path.parent, max_id) == path  # kept as it is
    assert (cache_identity.database_revision(path), cache_identity.pinned_corpus_identity(path)) == first
    path.unlink()
    again = _sync(monkeypatch, source, path.parent, max_id)
    assert cache_identity.database_revision(again) != first[0]
    assert cache_identity.pinned_corpus_identity(again) != first[1]


def test_prune_keeps_only_the_named_mirror(tmp_path):
    keep = mirror.mirror_path(tmp_path, 9)
    for name in ("hopper-7.mirror.sqlite", "hopper-9.mirror.sqlite", "other.db"):
        (tmp_path / name).write_text("")
    (tmp_path / "build-8").mkdir()
    mirror.prune(tmp_path, keep)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hopper-9.mirror.sqlite", "other.db"]


def test_the_sync_reads_only_postgres():
    with pytest.raises(SystemExit):
        mirror.main(["--db", str(Path("x.db")), "--max-id", "5"])


def test_the_corpus_table_is_contiguous(built):
    path, _ = built
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        try:
            pages = [row[0] for row in conn.execute(
                "SELECT pageno FROM dbstat WHERE name = 'corpus' ORDER BY pageno")]
        except sqlite3.OperationalError:
            pytest.skip("this SQLite has no dbstat")
    assert pages == list(range(pages[0], pages[0] + len(pages)))


def test_a_rebuilt_mirror_does_not_reuse_saved_passes(monkeypatch, source, built, tmp_path):
    path, max_id = built
    monkeypatch.setenv(data.CORPUS_PASS_CACHE_ENV, str(tmp_path / "passes"))
    first = list(data.stream_corpus(path, max_id=max_id, scores="none"))
    key = data._pass_cache_key(path, {"max_id": max_id})
    path.unlink()
    again = _sync(monkeypatch, source, path.parent, max_id)
    assert again == path and data._pass_cache_key(path, {"max_id": max_id}) != key
    assert list(data.stream_corpus(path, max_id=max_id, scores="none")) == first


# An older stored report the extractor leaves to Python: an import given as an object.
_UNMAPPED = {"ts": [{"i": "old/x", "l": 4, "c": 1}], "ff": {"i": [{"n": "CreateFileW"}]}, "x": 2}


@pytest.mark.skipif(__import__("collimator.rust_extract").rust_extract.binary() is None,
                    reason="collimator-extract-rows is not built (make rust)")
def test_documents_extract_as_the_reports_do(tmp_path, monkeypatch):
    """Every file parsed once into the store: rows put back together from it extract bit for bit as from reports."""
    from collimator import features, rust_extract  # noqa: PLC0415
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    source, _ids, _labels = _corpus(tmp_path)  # archives sharing members, and loose rows
    with sqlite3.connect(source) as conn:  # and an older report in a shape the extractor does not map
        demo.add_sample(conn, sha256="e7" * 32, label="bad", file_type="text", report=_UNMAPPED)
    max_id = data.snapshot_max_id(source)
    path = _sync(monkeypatch, source, tmp_path / "mirror", max_id)
    assert rust_extract.documents_for(path) is None
    store = mirror.build_documents(path, threads=2)
    assert rust_extract.documents_for(path) == store
    assert mirror.build_documents(path) == store  # kept as it is
    monkeypatch.setattr(features, "MIN_PATH_FREQ", 1)
    ids = [row.row_id for row in data.stream_corpus(path, max_id=max_id, scores="none")]
    labels = [(row.row_id, row.label) for row in data.stream_corpus(path, max_id=max_id, scores="none")]
    specs = []
    for name, env in (("plain", {}), ("context", {"COLLIMATOR_CONTEXT_KEYWORDS": "1", "COLLIMATOR_KV_VOCAB": "1",
                                                  "COLLIMATOR_KV_SHAPE_FEATURES": "1"}),
                      ("deep", {"COLLIMATOR_TRAIT_PATH_DEPTH": "5", "COLLIMATOR_DESCRIPTION_KEYWORDS": "1"})):
        with monkeypatch.context() as scoped:
            for key, value in env.items():
                scoped.setenv(key, value)
            features.feature_config_from_env.cache_clear()
            spec = features.build_vocab_from_db(path, labels, n_workers=1)
            spec.bind_metric_contract()
            specs.append(tmp_path / f"{name}.json")
            spec.save(specs[-1])
    features.feature_config_from_env.cache_clear()
    requests = [rust_extract.row_request(item)
                for _, result in data.iter_cleave_result_batches(path, ids, stored=True)
                for item in result.values()]
    assert any(len(files) > 1 for _, files in requests)  # archives, put back together from their members
    with rust_extract.MultiRustExtractor(specs) as reports:
        expected = reports.extract_all(requests)
    with rust_extract.MultiRustExtractor(specs, documents=store) as documents:
        got = documents.extract_all(requests)
    for want_rows, got_rows in zip(expected, got, strict=True):
        assert sum(row is not None for row in want_rows) > len(want_rows) // 2
        assert any(row is None for row in want_rows)  # the unmapped report: refused either way
        for want, have in zip(want_rows, got_rows, strict=True):
            assert (want is None) == (have is None)
            if want is not None:
                assert have.risk == want.risk
                assert np.array_equal(have.columns, want.columns)
                assert np.array_equal(have.values.view(np.uint32), want.values.view(np.uint32))


# Keyword inputs of every kind: descriptions with Unicode case folding, a blank
# description, a finding under the confidence gate, a slash-style ID, context windows.
_WORDY = (
    {"traits": [{"id": "objectives/exec::Run-Shell2", "crit": 4, "conf": 0.9,
                 "desc": "Runs \u0130stanbul KELVIN \u212ashell 42 x1"},
                {"id": "legacy/slash/LeafWord", "crit": 3, "conf": 0.7, "desc": "  "},
                {"id": "low/conf::hidden", "crit": 5, "conf": 0.6, "desc": "never counted"}]},
    {"traits": [{"id": "objectives/exec::Run-Shell2", "crit": 4, "conf": 0.9, "desc": "runs again"}],
     "ctx": [{"ln": 1, "s": "curl http evil payload"}]},
    {"find": [{"id": "metadata/doc::office-encrypted", "crit": 3, "conf": 0.8, "desc": "Office doc encrypted"}],
     "risk": 3, "ctx": [{"a": 0, "b": "nm=QN", "l": 1}, {"a": 5, "t": "wget http payload", "l": 2}]},
)


@pytest.mark.skipif(__import__("collimator.rust_extract").rust_extract.binary() is None,
                    reason="collimator-extract-rows is not built (make rust)")
@pytest.mark.parametrize("workers", [1, 2])
def test_keyword_counts_from_documents_are_pythons(tmp_path, monkeypatch, workers):
    """Each word once per row, from the words documents hold: exactly what decoding every report counts."""
    from collimator import features, rust_extract  # noqa: PLC0415
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    source, _ids, _labels = _corpus(tmp_path)
    with sqlite3.connect(source) as conn:
        loose = [demo.add_sample(conn, sha256=f"{0xd0 + i:02x}" * 32, label="bad", file_type="text", report=r)
                 for i, r in enumerate(_WORDY)]
        demo.add_sample(conn, sha256="d8" * 32, label="bad", file_type="zip", report={"risk": 1},
                        members=[(fid, f"m{i}.txt") for i, fid in enumerate(loose + loose[:1])], path="w.zip")
        demo.add_sample(conn, sha256="e7" * 32, label="bad", file_type="text", report=_UNMAPPED)
    max_id = data.snapshot_max_id(source)
    path = _sync(monkeypatch, source, tmp_path / "mirror", max_id)
    mirror.build_documents(path, threads=2)
    for key in ("RULE_KEYWORDS", "DESCRIPTION_KEYWORDS", "FULL_RULE_KEYWORDS",
                "RULE_DESCRIPTION_KEYWORDS", "CONTEXT_KEYWORDS"):
        monkeypatch.setenv("COLLIMATOR_" + key, "1")
    features.feature_config_from_env.cache_clear()
    monkeypatch.setattr(features, "_MIN_POOL_ROWS", 0)
    monkeypatch.setattr(features, "_KEYWORD_BATCH_ROWS", 7)
    try:
        sources = features._keyword_sources()
        assert len(sources) == 5
        rows = [(row.row_id, row.label) for row in data.stream_corpus(path, max_id=max_id, scores="none")]
        monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", "0")
        python = features.count_keyword_documents(path, rows, sources, workers)
        monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", "1")
        counted = []
        real = rust_extract.KeywordCounter.count

        def spy(self, requests):
            out = real(self, requests)
            counted.append((len(requests), len(out[1])))
            return out

        monkeypatch.setattr(rust_extract.KeywordCounter, "count", spy)
        native = features.count_keyword_documents(path, rows, sources, workers)
        assert {s: dict(c) for s, c in native.items()} == {s: dict(c) for s, c in python.items()}
        assert all(python[s] for s in sources)  # every source has words to agree on
        assert python["descword"]["istanbul"] == 0 and python["descword"]["stanbul"] >= 1
        if workers == 1:  # in this process: the store read all but the unmapped row
            assert sum(n for n, _ in counted) == len(rows) and sum(u for _, u in counted) == 1
    finally:
        held = features._keyword_counter_held
        if held is not None:
            held[2].close()
            features._keyword_counter_held = None
        features.feature_config_from_env.cache_clear()

@pytest.mark.skipif(__import__("collimator.rust_extract").rust_extract.binary() is None,
                    reason="collimator-extract-rows is not built (make rust)")
def test_training_paths_read_documents_alike(tmp_path, monkeypatch):
    """Single-spec batches and stage 6's multi-spec worker give the same matrices with the store as without."""
    import scipy.sparse as sp  # noqa: PLC0415

    from collimator import features  # noqa: PLC0415
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    source, _ids, _labels = _corpus(tmp_path)
    with sqlite3.connect(source) as conn:  # a row the extractor refuses: fetched decoded, extracted in Python
        demo.add_sample(conn, sha256="e7" * 32, label="bad", file_type="text", report=_UNMAPPED)
    max_id = data.snapshot_max_id(source)
    path = _sync(monkeypatch, source, tmp_path / "mirror", max_id)
    mirror.build_documents(path, threads=2)
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "20")
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    monkeypatch.setattr(features, "MIN_PATH_FREQ", 1)
    features.feature_config_from_env.cache_clear()
    try:
        monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", "1")  # the suite extracts in Python by default
        native_rows = []
        stream = features._stream_native_rows

        def native(*args, **kwargs):
            for row, item in stream(*args, **kwargs):
                native_rows.append(features.NATIVE_FEATURES in item)
                yield row, item

        monkeypatch.setattr(features, "_stream_native_rows", native)
        rows = [(row.row_id, row.label) for row in data.stream_corpus(path, max_id=max_id, scores="none")]
        jobs = []
        for name, chosen in (("all", rows), ("half", rows[::2])):
            spec = features.build_vocab_from_db(path, chosen, n_workers=1)
            spec.bind_metric_contract()
            spec.save(tmp_path / f"{name}.json")
            jobs.append((name, str(tmp_path / f"{name}.json"), spec.total_features))
        metadata = [(rid, "0" * 64, f"/{rid}", 0, label) for rid, label in rows]

        modes = []
        batches = data.iter_cleave_result_batches

        def recording(dsn, ids, **kw):
            modes.append(kw.get("stored", False))
            return batches(dsn, ids, **kw)

        monkeypatch.setattr(data, "iter_cleave_result_batches", recording)

        def run(documents):
            monkeypatch.setenv("COLLIMATOR_DOCUMENTS", documents)
            assert (features._documents(str(path)) is not None) == (documents == "1")
            try:
                kept, results, _stats = features._extract_multi_spec_db_batch_worker((str(path), metadata, tuple(jobs)))
                spec = features.FeatureSpec.load(tmp_path / "all.json")
                single = [m.toarray() for m, _ in features.extract_labeled_from_db_batches(
                    str(path), rows, spec, n_workers=1)]
            finally:
                features._close_rust_extractors()
            multi = {key: (r, c, v, y) for key, r, c, v, y, _sec in results}
            return kept, multi, np.vstack(single)

        without = run("0")
        assert data.PLACEMENT not in modes and True in modes  # reports fetched as stored
        modes.clear()
        with_store = run("1")
        assert data.PLACEMENT in modes and True not in modes  # no stored report fetched
        assert sum(native_rows) == len(native_rows) - 2  # every row but the refused one, both runs, natively
        assert with_store[0] == without[0]
        for key in without[1]:
            for a, b in zip(with_store[1][key], without[1][key], strict=True):
                assert np.array_equal(np.asarray(a), np.asarray(b))
        assert np.array_equal(with_store[2], without[2])
        assert len(without[0]) == len(rows)  # the refused row too, extracted in Python
        assert sp.issparse(sp.csr_matrix(with_store[2]))
    finally:
        features.feature_config_from_env.cache_clear()


@pytest.mark.skipif(__import__("collimator.rust_extract").rust_extract.binary() is None,
                    reason="collimator-extract-rows is not built (make rust)")
def test_a_store_another_build_wrote_is_built_again(tmp_path, monkeypatch):
    """Same mirror, store from a build that reads it differently (its probe differs): rebuilt, not kept."""
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    source, _ids, _labels = _corpus(tmp_path)
    path = _sync(monkeypatch, source, tmp_path / "mirror", data.snapshot_max_id(source))
    store = mirror.build_documents(path, threads=1)
    index = store / "index.bin"
    kept = index.stat().st_mtime_ns
    assert mirror.build_documents(path, threads=1) == store and index.stat().st_mtime_ns == kept  # its own: kept
    raw = bytearray(index.read_bytes())
    raw[40] ^= 0xFF  # inside the probe record
    index.write_bytes(bytes(raw))
    assert mirror.build_documents(path, threads=1) == store
    assert index.stat().st_mtime_ns != kept and index.read_bytes() != bytes(raw)
    assert rust_extract_check(store) == 0


def rust_extract_check(store):
    import subprocess  # noqa: PLC0415

    from collimator import rust_extract  # noqa: PLC0415

    return subprocess.run([rust_extract.binary(), "check-documents", str(store)], capture_output=True).returncode


def test_row_paths_and_parents_come_from_a_mirror(tmp_path):
    """12-15: the leverage feed's path lookup was PostgreSQL SQL and failed on the mirror."""
    import sqlite3
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import mislabeled_by_scope as scope

    path = tmp_path / "x.mirror.sqlite"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE samples (id INTEGER PRIMARY KEY, sha256 BLOB NOT NULL, size_bytes INTEGER, file_type TEXT,
                              label TEXT NOT NULL, label_source TEXT);
        CREATE TABLE locations (sample_id INTEGER PRIMARY KEY, path TEXT NOT NULL, source TEXT, feed TEXT,
                                mtime TEXT, seen_at TEXT);
        CREATE TABLE contents (parent_id INTEGER PRIMARY KEY, listed_at TEXT, child_ids TEXT NOT NULL,
                               paths TEXT NOT NULL);
        CREATE TABLE verdicts (sample_id INTEGER);
        INSERT INTO samples VALUES (1, x'aa01', 5, 'zip', 'good', NULL), (2, x'bb02', 5, 'pe', 'bad', 'conflict'),
                                   (3, x'cc03', 5, 'pe', 'good', NULL), (9, x'dd09', 5, 'zip', 'good', NULL);
        INSERT INTO locations VALUES (2, '/in/a.exe', 's', 'f', NULL, NULL), (9, '/in/a.zip', 's', 'f', NULL, NULL);
        INSERT INTO contents VALUES (9, NULL, '[2, 3]', '["a.exe", "b.exe"]'), (1, NULL, '[2]', '["a.exe"]');
    """)
    db.commit()
    db.close()
    found = scope._load_paths(str(path), [2, 3, 7])
    assert found == {2: ("bb02", "/in/a.exe", "aa01", "bad", "conflict"),  # lowest parent id wins
                     3: ("cc03", "", "dd09", "good", "")}
