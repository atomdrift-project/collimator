"""Fetching archives stays bounded by member count, not row count, and changes nothing."""
import sqlite3

import pytest

from collimator import data, features
from collimator.demo import add_sample, create_schema
from collimator.vocabulary import VocabularyCounts


def _sha(n: int) -> str:
    return f"{n:064x}"


def _corpus(tmp_path, *, archives=12, members=9, plain=10):
    """Archives sharing a few members, plus loose rows; returns (db, ids, labels)."""
    path = tmp_path / "bounded.db"
    ids, labels = [], {}
    with sqlite3.connect(path) as conn:
        create_schema(conn)
        shared = [add_sample(conn, sha256=_sha(900 + i), label="good", file_type="javascript",
                             report={"traits": [{"id": f"shared/{i}", "crit": 3, "conf": 1}]},
                             scanned=False) for i in range(3)]
        for a in range(archives):
            own = [add_sample(conn, sha256=_sha(1000 + a * 100 + m), label="good", file_type="python",
                              report={"traits": [{"id": f"own/{a}/{m}", "crit": 4, "conf": 1},
                                                 {"id": f"cat/{m % 4}", "crit": 4, "conf": 1}]},
                              scanned=False) for m in range(members)]
            listed = [(fid, f"m{i}.py") for i, fid in enumerate(own + shared)]
            label = "bad" if a % 3 == 0 else "good"
            row = add_sample(conn, sha256=_sha(a + 1), label=label, file_type="zip", size=10 + a,
                             report={"mol": "H", "risk": 5,
                                     "traits": [{"id": "arch/x", "crit": 5, "conf": 1},
                                                {"id": "cat/1", "crit": 4, "conf": 1}]},
                             path=f"a{a}.zip", members=listed)
            ids.append(row)
            labels[row] = 1 if label == "bad" else 0
        for p in range(plain):
            row = add_sample(conn, sha256=_sha(5000 + p), label="bad" if p % 2 else "good",
                             file_type="text", report={"risk": 1, "traits": [
                                 {"id": f"plain/{p}", "crit": 4, "conf": 1}, {"id": "cat/2", "crit": 4, "conf": 1}]})
            ids.append(row)
            labels[row] = 1 if p % 2 else 0
    return path, ids, labels


def test_bounded_iteration_returns_exactly_what_a_single_fetch_returns(tmp_path, monkeypatch):
    db, ids, labels = _corpus(tmp_path)
    expected = data.fetch_cleave_results(db, ids, evaluation_labels=labels)
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "20")
    stats = {}
    got = dict(data.iter_cleave_results(db, ids, evaluation_labels=labels, stats=stats))
    assert got == expected
    assert stats["rows"] == len(expected)
    assert stats["files"] == sum(len(item["cleave_result"]["files"]) for item in expected.values())


def test_groups_never_exceed_the_limit_unless_one_archive_does(tmp_path, monkeypatch):
    db, ids, _ = _corpus(tmp_path)
    real = data._reports
    seen = []

    def spy(conn, chunk, labels=None, **kw):
        result = real(conn, chunk, labels, **kw)
        seen.append((len(chunk), sum(len(i["cleave_result"]["files"]) for i in result.values())))
        return result

    monkeypatch.setattr(data, "_reports", spy)
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "40")
    list(data.iter_cleave_results(db, ids))
    assert len(seen) > 1
    assert all(files <= 40 for _rows, files in seen)           # archives are 13 files each
    assert sum(rows for rows, _ in seen) == len(ids)            # nothing skipped or repeated
    seen.clear()
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "5")       # smaller than one archive
    list(data.iter_cleave_results(db, ids))
    assert any(rows == 1 and files > 5 for rows, files in seen)  # an oversized archive runs alone
    seen.clear()
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "1000000")
    list(data.iter_cleave_results(db, ids))
    assert len(seen) == 1


def test_iteration_skips_unknown_ids_and_handles_empty_input(tmp_path):
    db, ids, _ = _corpus(tmp_path)
    assert list(data.iter_cleave_results(db, [])) == []
    got = dict(data.iter_cleave_results(db, [*ids[:3], 10_000_000]))
    assert set(got) == set(ids[:3])


def test_limit_must_be_positive(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "0")
    with pytest.raises(ValueError):
        data._fetch_file_limit()


def _counts(path, db, ids, labels, monkeypatch, limit):
    monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", str(limit))
    counts = VocabularyCounts(str(path))
    result = features._count_labeled_vocab_batch(db, [(rid, labels[rid]) for rid in ids], counts)
    table = sorted(counts.iter_counts())
    tokens = sorted(counts.db.execute("SELECT id, token FROM tokens"))
    counts.close()
    return result[0], result[1], result[2], result[4], result[5], result[6], table, tokens


def test_vocabulary_counts_do_not_depend_on_how_the_fetch_is_split(tmp_path, monkeypatch):
    db, ids, labels = _corpus(tmp_path)
    whole = _counts(tmp_path / "whole.sqlite", db, ids, labels, monkeypatch, 10_000_000)
    split = _counts(tmp_path / "split.sqlite", db, ids, labels, monkeypatch, 15)
    assert whole == split
    assert whole[6], "the fixture must actually produce n-gram counts"


def test_placement_fetch_spans_several_member_chunks(tmp_path, monkeypatch):
    """Members past one IN-list chunk: every chunk reads placements, no report."""
    db, ids, labels = _corpus(tmp_path)
    monkeypatch.setattr(data, "_SQLITE_CHUNK", 2)
    full = {r: i for _, b in data.iter_cleave_result_batches(db, ids, stored=True) for r, i in b.items()}
    bare = {r: i for _, b in data.iter_cleave_result_batches(db, ids, stored=data.PLACEMENT) for r, i in b.items()}
    assert full.keys() == bare.keys() == set(ids)
    for rid, item in full.items():
        for want, got in zip(item["cleave_result"]["files"], bare[rid]["cleave_result"]["files"], strict=True):
            assert got.pop(data.STORED_REPORT) is None
            want.pop(data.STORED_REPORT)
            assert got == want
