"""The collimator-extract-rows client: framing, rows it does not read, and process lifetime."""

import struct
import sys
import textwrap

import numpy as np

from collimator.rust_extract import RustExtractor, StoredFile, _encode

# Answers each row with its file count as one feature, risk 7, and refuses rows of member files.
FAKE = textwrap.dedent('''
    import struct, sys
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    def u32(): return struct.unpack("<I", stdin.read(4))[0]
    def skip(): stdin.read(u32())
    while True:
        rows = u32()
        if rows == 0:
            break
        answers = []
        for _ in range(rows):
            member, files = struct.unpack("<BI", stdin.read(5))
            for _ in range(files):
                stdin.read(20)
                for _ in range(4):
                    skip()
            if member:
                answers.append(struct.pack("<iq", -1, 0))
            else:
                answers.append(struct.pack("<iq", 1, 7) + struct.pack("<I", 3) + struct.pack("<f", files))
        stdout.write(b"".join(answers))
        stdout.flush()
''')


def _file(i, parent=None, report=b"\x28\xb5\x2f\xfd"):
    return StoredFile(i, 0 if parent is None else 1, parent, 10 * i, f"a.zip!!{i}", "zip", "ab" * 32, report)


def test_encoding_carries_every_field():
    encoded = _encode([(True, [_file(1, parent=0, report=b"xyz")])])
    rows, member, files = struct.unpack_from("<IBI", encoded)
    assert (rows, member, files) == (1, 1, 1)
    assert struct.unpack_from("<IIIQ", encoded, 9) == (1, 1, 0, 10)
    assert encoded.endswith(struct.pack("<I", 3) + b"xyz")
    assert struct.unpack_from("<IIIQ", _encode([(False, [_file(0)])]), 9)[2] == 0xFFFFFFFF


def test_rows_come_back_in_order_and_unread_rows_are_none(tmp_path):
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE)
    executable = tmp_path / "collimator-extract-rows"
    executable.write_text(f"#!/bin/sh\nexec {sys.executable} {fake} \"$@\"\n")
    executable.chmod(0o755)
    with RustExtractor(tmp_path / "spec.json", executable=str(executable)) as extractor:
        first = extractor.extract([(False, [_file(0), _file(1, 0)]), (True, [_file(2, 0)])])
        second = extractor.extract([(False, [_file(0)])])
        assert extractor.extract([]) == []
    assert first[1] is None
    assert first[0].risk == 7
    assert first[0].columns.tolist() == [3] and first[0].values.dtype == np.float32
    assert first[0].values.tolist() == [2.0]
    assert second[0].values.tolist() == [1.0]


# --- Training extraction through the extractor (features._stream_rows) ---

import sqlite3  # noqa: E402

import pytest  # noqa: E402

from collimator import data, features, rust_extract  # noqa: E402
from collimator.demo import add_sample, create_demo_db, create_schema  # noqa: E402


def _fake_extractor(tmp_path, script=FAKE):
    fake = tmp_path / "fake.py"
    fake.write_text(script)
    executable = tmp_path / "collimator-extract-rows"
    executable.write_text(f"#!/bin/sh\nexec {sys.executable} {fake} \"$@\"\n")
    executable.chmod(0o755)
    return str(executable)


def _archive_corpus(tmp_path):
    """Two archives, one loose file and one member that was never scanned alone."""
    path = tmp_path / "corpus.db"
    with sqlite3.connect(path) as conn:
        create_schema(conn)
        member = add_sample(conn, sha256="0" * 63 + "9", label="good", file_type="python",
                            report={"traits": [{"id": "m/x", "crit": 3, "conf": 1}]}, scanned=False)
        rows = [add_sample(conn, sha256=f"{a + 1:064x}", label="bad", file_type="zip",
                           report={"mol": "H", "risk": 5, "traits": [{"id": "a/x", "crit": 5, "conf": 1}]},
                           path=f"a{a}.zip", members=[(member, "m.py")]) for a in range(2)]
        rows.append(add_sample(conn, sha256="f" * 64, label="good", file_type="text",
                               report={"risk": 1, "traits": [{"id": "t/x", "crit": 2, "conf": 1}]}))
    return path, [*rows, member]


def test_stored_reports_keep_placement_and_bytes(tmp_path):
    path, ids = _archive_corpus(tmp_path)
    decoded = data.fetch_cleave_results(path, ids)
    stored = {rid: item for _, batch in data.iter_cleave_result_batches(path, ids, stored=True)
              for rid, item in batch.items()}
    assert stored.keys() == decoded.keys()
    assert {rid: data.decode_stored(item) for rid, item in stored.items()} == decoded
    for rid, item in stored.items():
        for kept, full in zip(item["cleave_result"]["files"], decoded[rid]["cleave_result"]["files"], strict=True):
            raw = kept.pop(data.STORED_REPORT)
            assert isinstance(kept.pop(data.STORED_SAMPLE), int)  # what a document store reads it by
            report = data.decode_report(raw) if raw else {}
            assert {**report, **kept} == full
    with pytest.raises(ValueError, match="digest"):
        list(data.iter_cleave_result_batches(path, ids, stored=True, evaluation_labels={ids[0]: 1}))


def test_extracted_rows_merge_with_python_rows_in_order(tmp_path, monkeypatch):
    """The fake reads scanned rows; the member row and an evaluated row are extracted in Python."""
    monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", "1")
    monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTOR", _fake_extractor(tmp_path))
    path, ids = _archive_corpus(tmp_path)
    spec = features.FeatureSpec()
    rows = [(rid, i) for i, rid in enumerate([*ids, 10_000])]  # 10,000 has no report
    found = set()
    try:
        out = list(features._stream_rows(path, rows, lambda row: row[0], found, spec=spec,
                                         evaluation_labels={ids[1]: 1}))
    finally:
        features._close_rust_extractors()
    assert [row for row, _ in out] == rows[:4]
    native = [features.NATIVE_FEATURES in item for _, item in out]
    assert native == [True, False, True, False]  # evaluated archive and unscanned member: Python
    assert found == set(ids)
    assert out[0][1]["score"] == 7 and "evaluation_digest" in out[1][1]
    assert features._row_features(out[0][1], None, np.zeros(4, dtype=np.float32)) == ([3], [2.0])


def test_a_failing_extractor_leaves_the_batch_to_python(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", "1")
    monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTOR", _fake_extractor(tmp_path, "import sys; sys.exit(3)\n"))
    path, ids = _archive_corpus(tmp_path)
    found = set()
    try:
        out = list(features._stream_rows(path, [(rid,) for rid in ids], lambda row: row[0], found,
                                         spec=features.FeatureSpec()))
    finally:
        features._close_rust_extractors()
    assert [row[0] for row, _ in out] == ids
    assert not any(features.NATIVE_FEATURES in item for _, item in out)
    assert "extracting the rest in Python" in caplog.text


@pytest.mark.skipif(rust_extract.binary() is None, reason="collimator-extract-rows is not built (make rust)")
@pytest.mark.parametrize("fetch_files", [10_000_000, 20])  # one fetch group, or several per batch
def test_scan_extracts_the_rows_python_extracts(tmp_path, monkeypatch, fetch_files):
    """The real extractor and the Python walk give the same training matrix on v8-shaped archives."""
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", str(fetch_files))

    monkeypatch.setattr(features, "MIN_PATH_FREQ", 1)  # scan refuses a spec without presence paths
    # Every route turns clusters off: Python sets cluster:0 from a constant cluster_id, scan does not.
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    features.feature_config_from_env.cache_clear()
    try:
        path, ids, by_id = _corpus(tmp_path)
        labels = [(rid, by_id[rid]) for rid in ids]
        spec = features.build_vocab_from_db(path, labels, n_workers=1)
        spec.bind_metric_contract()

        def extract(mode):
            monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", mode)
            return features._extract_labeled_db_batch_worker((0, path, labels, spec))

        python = extract("0")
        read = []
        real = rust_extract.RustExtractor.extract

        def counted(self, rows):
            out = real(self, rows)
            read.extend(r is not None for r in out)
            return out

        monkeypatch.setattr(rust_extract.RustExtractor, "extract", counted)
        try:
            native = extract("1")
        finally:
            features._close_rust_extractors()
        assert read and all(read), "every v8 row should be read by the extractor"
        # Same rows, columns and labels; values agree to float32 rounding (scan rounds a
        # few logs and ratios in the last bit, as it does when it serves them).
        (rows, cols, vals, y), (py_rows, py_cols, py_vals, py_y) = native, python
        assert (rows, cols, y) == (py_rows, py_cols, py_y)
        assert np.allclose(vals, py_vals, rtol=1e-6, atol=0)
    finally:
        features.feature_config_from_env.cache_clear()


# Reports as hopper still stores them for files last scanned by older cleave
# generations, with the shapes the corpus holds (v4 `ts`/`ms`/`is`, v5 `ff`, v7
# `find`/`fact` and context windows in Z85 `b` or plain `t`).
_OLDER_REPORTS = (
    {"ts": [{"i": "objectives/execution/shell::sh", "l": 4, "c": 0.9, "d": "Runs a shell command",
             "a": "T1059", "m": "E1059", "e": [[0, 4]], "el": 3},
            {"i": "micro-behaviors/os/sysinfo::hostname", "l": 2, "c": 0.8, "d": "Reads the host name"}],
     "x": 7, "f": "H(Sh)", "ms": {"text": {"total_lines": 5.0}, "file": {"size": 40.0}},
     "is": ["malloc", "NSLog", "GetProcAddress"], "ss": [[0, "echo hi"]], "k": {"pe.timestamp": 3}},
    {"ts": [{"i": "objectives/execution/shell::sh", "l": 4, "c": 0.9, "d": "Runs a shell command"},
            {"i": "anti-analysis/debugger::isdebuggerpresent", "l": 3, "c": 1.0, "d": "Checks for a debugger"}],
     "ff": {"id": "pe", "m": {"file": {"size": 5.0}, "pe": {"section_count": 3.0}},
            "i": [["kernel32.dll", "CreateFileW"], ["user32.dll", "MessageBoxA", 7]],
            "x": [["ExportedFn"], "Other"], "fn": [["main", 16], "helper"], "ct": ["window"], "mc": ["document.cookie"]},
     "x": 5, "f": "O(Ad)"},
    {"find": [{"id": "metadata/document/office/container::office-encrypted", "crit": 3, "conf": 0.8,
               "desc": "Office document is encrypted", "src": "x"},
              {"id": "objectives/execution/shell::sh", "crit": 4, "conf": 0.9, "desc": "Runs a shell command"}],
     "fact": {"met": {"file": {"size": 9.0}, "text": {"total_lines": 2.0}}, "imp": [["libc.so.6", "system"]]},
     "risk": 4, "mol": "O",
     "ctx": [{"a": 0, "b": "nm=QN", "l": 1, "n": [{"c": 3, "d": "x", "i": "a::b", "o": 0, "z": 4}]},
             {"a": 5, "t": "curl http evil payload", "l": 2}]},
)


@pytest.mark.skipif(rust_extract.binary() is None, reason="collimator-extract-rows is not built (make rust)")
def test_older_generations_extract_as_python_reads_them(tmp_path, monkeypatch):
    """v4-v7 stored reports, alone and as archive members, read by scan as the Python walk reads them."""
    monkeypatch.setattr(features, "MIN_PATH_FREQ", 1)
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    for knob in ("COLLIMATOR_SYMBOL_VOCAB", "COLLIMATOR_KV_VOCAB", "COLLIMATOR_CONTEXT_KEYWORDS",
                 "COLLIMATOR_DESCRIPTION_KEYWORDS", "COLLIMATOR_RULE_KEYWORDS"):
        monkeypatch.setenv(knob, "1")
    monkeypatch.setenv("COLLIMATOR_KEYWORD_MIN_FREQ", "1")
    features.feature_config_from_env.cache_clear()
    try:
        path = tmp_path / "older.db"
        labels = []
        with sqlite3.connect(path) as conn:
            create_schema(conn)
            for copy in range(6):
                members = []
                for g, report in enumerate(_OLDER_REPORTS):
                    label = "bad" if (copy + g) % 2 else "good"
                    row = add_sample(conn, sha256=f"{copy * 16 + g + 1:064x}", label=label, file_type="pe", report=report)
                    labels.append((row, int(label == "bad")))
                    members.append((row, f"m{g}"))
                row = add_sample(conn, sha256=f"{900 + copy:064x}", label="bad" if copy % 2 else "good",
                                 file_type="zip", report={"traits": [{"id": "arch/x", "crit": 3, "conf": 1}]},
                                 path=f"a{copy}.zip", members=members)
                labels.append((row, copy % 2))
        spec = features.build_vocab_from_db(path, labels, n_workers=1)
        spec.bind_metric_contract()
        assert any(name.startswith(("symbol:", "contextword:")) for name in spec.feature_names)

        def extract(mode):
            monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", mode)
            return features._extract_labeled_db_batch_worker((0, path, labels, spec))

        python = extract("0")
        read = []
        real = rust_extract.RustExtractor.extract

        def counted(self, rows):
            out = real(self, rows)
            read.extend(r is not None for r in out)
            return out

        monkeypatch.setattr(rust_extract.RustExtractor, "extract", counted)
        try:
            native = extract("1")
        finally:
            features._close_rust_extractors()
        assert read and all(read), "every older-generation row should be read by the extractor"
        (rows, cols, vals, y), (py_rows, py_cols, py_vals, py_y) = native, python
        assert (rows, cols, y) == (py_rows, py_cols, py_y)
        assert np.allclose(vals, py_vals, rtol=1e-6, atol=0)
    finally:
        features.feature_config_from_env.cache_clear()


@pytest.mark.skipif(rust_extract.binary() is None, reason="collimator-extract-rows is not built (make rust)")
def test_shared_decode_scoring_extracts_alike_with_scan(tmp_path, monkeypatch):
    """Stage 6's multi-spec worker: two specs over one fetch give the same matrices and risks either way."""
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "20")
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    monkeypatch.setattr(features, "MIN_PATH_FREQ", 1)
    features.feature_config_from_env.cache_clear()
    try:
        path, ids, by_id = _corpus(tmp_path)
        labels = [(rid, by_id[rid]) for rid in ids]
        jobs = []
        for name, rows in (("all", labels), ("half", labels[::2])):
            spec = features.build_vocab_from_db(path, rows, n_workers=1)
            spec.bind_metric_contract()
            spec.save(tmp_path / f"{name}.json")
            jobs.append((name, str(tmp_path / f"{name}.json"), spec.total_features))
        metadata = [(rid, "0" * 64, f"/{rid}", 0, label) for rid, label in labels]

        def score(mode):
            monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", mode)
            kept, results, _stats = features._extract_multi_spec_db_batch_worker((path, metadata, tuple(jobs)))
            structure = {key: (rows, cols, y) for key, rows, cols, _vals, y, _sec in results}
            return kept, structure, {key: vals for key, _rows, _cols, vals, _y, _sec in results}

        python = score("0")
        read = []
        native_batches = features._iter_native_metadata_batches

        def counting(*args):
            for meta, reports in native_batches(*args):
                read.extend(features._JOB_FEATURES in item for item in reports.values())
                yield meta, reports

        monkeypatch.setattr(features, "_iter_native_metadata_batches", counting)
        try:
            native = score("1")
        finally:
            features._close_rust_extractors()
        assert read and all(read)
        assert native[0] == python[0]  # rows kept, each with its report's risk
        assert native[1] == python[1]
        for key, vals in python[2].items():
            assert np.allclose(native[2][key], vals, rtol=1e-6, atol=0)
    finally:
        features.feature_config_from_env.cache_clear()


@pytest.mark.skipif(rust_extract.binary() is None, reason="collimator-extract-rows is not built (make rust)")
def test_one_parse_for_several_specs_is_each_specs_own(tmp_path, monkeypatch):
    """A row parsed once with every spec's inputs projects into each exactly as it extracts alone."""
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    monkeypatch.setattr(features, "MIN_PATH_FREQ", 1)
    path, ids, by_id = _corpus(tmp_path)
    labels = [(rid, by_id[rid]) for rid in ids]
    paths = []
    # Specs that read different inputs: context keywords and kv shapes on one, a deeper path on another.
    for name, env in (("plain", {}), ("context", {"COLLIMATOR_CONTEXT_KEYWORDS": "1", "COLLIMATOR_KV_VOCAB": "1",
                                                  "COLLIMATOR_KV_SHAPE_FEATURES": "1"}),
                      ("deep", {"COLLIMATOR_TRAIT_PATH_DEPTH": "5"})):
        with monkeypatch.context() as scoped:
            for key, value in env.items():
                scoped.setenv(key, value)
            features.feature_config_from_env.cache_clear()
            spec = features.build_vocab_from_db(path, labels, n_workers=1)
            spec.bind_metric_contract()
            paths.append(tmp_path / f"{name}.json")
            spec.save(paths[-1])
    features.feature_config_from_env.cache_clear()
    requests = []
    for _, result in data.iter_cleave_result_batches(path, ids, stored=True):
        for item in result.values():
            entries = item["cleave_result"]["files"]
            requests.append((entries[0]["depth"] == data.MEMBER_DEPTH, [
                rust_extract.StoredFile(e["id"], e["depth"], e.get("pid"), e["size"], e["path"], e["type"],
                                        e["sha"], e[data.STORED_REPORT]) for e in entries]))
    with rust_extract.MultiRustExtractor(paths) as multi:
        together = multi.extract_all(requests)
    for spec_path, rows in zip(paths, together, strict=True):
        with RustExtractor(spec_path) as alone:
            expected = alone.extract(requests)
        assert any(row is not None for row in rows)
        for got, want in zip(rows, expected, strict=True):
            assert (got is None) == (want is None)
            if got is not None:
                assert got.risk == want.risk
                assert np.array_equal(got.columns, want.columns)
                assert np.array_equal(got.values, want.values)
