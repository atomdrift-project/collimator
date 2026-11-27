"""A pinned corpus pass is computed once per snapshot and shared, and nothing else changes."""
import os
import sqlite3
import threading

import pytest

from collimator import data
from collimator.demo import create_demo_db


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "demo.db"
    create_demo_db(path, n_benign=25, n_malware=25, seed=3)
    monkeypatch.setenv(data.CORPUS_PASS_CACHE_ENV, str(tmp_path / "passes"))
    with sqlite3.connect(path) as conn:
        pin = conn.execute("SELECT MAX(id) FROM samples").fetchone()[0]
    return path, pin


def _passes(tmp_path):
    return sorted((tmp_path / "passes").glob("corpus-*.npz"))


@pytest.mark.parametrize("arguments", [
    dict(), dict(scores="all"), dict(scores="none"), dict(with_path=True),
    dict(min_score=3), dict(file_types=("python", "text")), dict(percent=None, ordered=False),
])
def test_a_cached_pass_returns_exactly_the_uncached_rows(db, tmp_path, arguments):
    path, pin = db
    expected = list(data._stream_corpus_uncached(path, max_id=pin, **arguments))
    first = list(data.stream_corpus(path, max_id=pin, **arguments))      # computes and saves
    assert len(_passes(tmp_path)) == 1
    second = list(data.stream_corpus(path, max_id=pin, **arguments))     # served from the file
    assert first == expected and second == expected
    assert all(type(value) is int for value in (second[0].row_id, second[0].label, second[0].score)) if second else True


def test_the_second_ask_never_touches_the_database(db, monkeypatch):
    path, pin = db
    expected = list(data.stream_corpus(path, max_id=pin))
    assert expected
    monkeypatch.setattr(data, "_stream_corpus_uncached",
                        lambda *a, **k: pytest.fail("a saved pass was recomputed"))
    assert list(data.stream_corpus(path, max_id=pin)) == expected


def test_it_is_off_without_the_setting_and_for_unpinned_or_limited_passes(db, tmp_path, monkeypatch):
    path, pin = db
    list(data.stream_corpus(path, max_id=0))
    list(data.stream_corpus(path, max_id=pin, limit=5))
    assert _passes(tmp_path) == []
    monkeypatch.delenv(data.CORPUS_PASS_CACHE_ENV)
    list(data.stream_corpus(path, max_id=pin))
    assert not (tmp_path / "passes").exists() or _passes(tmp_path) == []


def test_a_pass_that_stops_early_leaves_nothing_behind(db, tmp_path):
    path, pin = db
    stream = data.stream_corpus(path, max_id=pin)
    next(stream)
    stream.close()
    assert _passes(tmp_path) == []
    assert len(list(data.stream_corpus(path, max_id=pin))) > 1 and len(_passes(tmp_path)) == 1


def test_different_pins_and_filters_never_share_a_file(db, tmp_path):
    path, pin = db
    list(data.stream_corpus(path, max_id=pin))
    list(data.stream_corpus(path, max_id=pin + 1))
    list(data.stream_corpus(path, max_id=pin, scores="all"))
    list(data.stream_corpus(path, max_id=pin, file_types=("python",)))
    assert len(_passes(tmp_path)) == 4


def test_a_damaged_file_is_recomputed_not_trusted(db, tmp_path):
    path, pin = db
    expected = list(data.stream_corpus(path, max_id=pin))
    saved = _passes(tmp_path)[0]
    saved.write_bytes(b"not an archive")
    assert list(data.stream_corpus(path, max_id=pin)) == expected
    assert list(data.stream_corpus(path, max_id=pin)) == expected         # and it was rewritten


def test_concurrent_identical_passes_compute_once(db, monkeypatch):
    path, pin = db
    real, calls, results = data._stream_corpus_uncached, [], []

    def counting(*args, **kwargs):
        calls.append(1)
        yield from real(*args, **kwargs)

    monkeypatch.setattr(data, "_stream_corpus_uncached", counting)
    threads = [threading.Thread(target=lambda: results.append(list(data.stream_corpus(path, max_id=pin))))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(calls) == 1 and len(results) == 4 and all(r == results[0] for r in results) and results[0]


def test_old_files_are_pruned_when_a_new_pass_is_saved(db, tmp_path):
    path, pin = db
    directory = tmp_path / "passes"
    directory.mkdir()
    stale = directory / "corpus-stale.npz"
    stale.write_bytes(b"x")
    os.utime(stale, (1, 1))
    list(data.stream_corpus(path, max_id=pin))
    assert not stale.exists() and len(_passes(tmp_path)) == 1


def test_digests_ending_in_zero_bytes_survive_the_round_trip(tmp_path):
    """numpy's "S32" dtype drops trailing NULs, so a digest ending in 00 came back 31 bytes long."""
    from array import array

    columns = dict(row_id=array("q", [1, 2, 3]), sha256=bytearray(), label=array("b", [0, 1, 0]),
                   file_type_code=array("i", [0, 0, 1]), file_types=["python", "text"],
                   score=array("i", [0, 5, 2]), report_bytes=array("q", [10, 20, 30]), path=[])
    shas = ["ab" * 31 + "00", "00" * 32, "cd" * 30 + "0000"]
    for value in shas:
        columns["sha256"] += bytes.fromhex(value)
    target = tmp_path / "corpus-x.npz"
    data._write_corpus_pass(target, columns)
    rows = list(data._read_corpus_pass(target))
    assert [row.sha256 for row in rows] == shas
    assert all(len(row.sha256) == 64 for row in rows)
    assert [(r.row_id, r.label, r.file_type, r.score, r.path, r.report_bytes) for r in rows] == [
        (1, 0, "python", 0, "", 10), (2, 1, "python", 5, "", 20), (3, 0, "text", 2, "", 30)]


def test_paths_round_trip_including_unicode_and_empty(tmp_path):
    from array import array

    paths = ["a/b.zip", "", "dir/ünï/файл.exe", "x" * 5000]
    columns = dict(row_id=array("q", range(4)), sha256=bytearray(b"\x01" * 128), label=array("b", [0] * 4),
                   file_type_code=array("i", [0] * 4), file_types=["zip"], score=array("i", [0] * 4),
                   report_bytes=array("q", [0] * 4), path=paths)
    target = tmp_path / "corpus-p.npz"
    data._write_corpus_pass(target, columns)
    assert [row.path for row in data._read_corpus_pass(target)] == paths


def test_an_empty_pass_is_saved_and_served_empty(db, tmp_path, monkeypatch):
    path, pin = db
    assert list(data.stream_corpus(path, max_id=pin, file_types=("no-such-type",))) == []
    assert len(_passes(tmp_path)) == 1
    monkeypatch.setattr(data, "_stream_corpus_uncached", lambda *a, **k: pytest.fail("recomputed"))
    assert list(data.stream_corpus(path, max_id=pin, file_types=("no-such-type",))) == []
