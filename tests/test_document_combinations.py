"""Counting a document's combinations in bulk writes exactly the counts the per-key path did."""
import random

import pytest

from collimator import features, vocabulary
from collimator.vocabulary import VocabularyCounts


def _table(counts: VocabularyCounts):
    counts.flush()
    return sorted(counts.db.execute("SELECT family, token, n FROM counts"))


def _named(counts: VocabularyCounts):
    """Counts by readable key, so two instances with different token ids compare equal."""
    return sorted((family, " + ".join(counts.tokens[i] for i in vocabulary._ids(token)), n)
                  for family, token, n in _table(counts))


def _reference(documents, order, family="trigram", buffer_size=100_000):
    counts = VocabularyCounts("", buffer_size=buffer_size)
    for document, sets in documents:
        for tokens in sets:
            counts.increment_combinations(family, tokens, order, document)
    return _named(counts)


def _bulk(documents, order, family="trigram", **options):
    counts = VocabularyCounts("", **options)
    for document, sets in documents:
        counts.increment_document_combinations(family, sets, order, document)
    return _named(counts)


def _random_documents(seed, n_documents=40, vocabulary_size=30):
    rng = random.Random(seed)
    names = [f"t/{i}" for i in range(vocabulary_size)]
    documents = []
    for document in range(n_documents):
        sets = {tuple(rng.sample(names, rng.randrange(0, 9))) for _ in range(rng.randrange(1, 12))}
        documents.append((document, sorted(sets)))
    return documents


@pytest.mark.parametrize("order", [2, 3])
@pytest.mark.parametrize("seed", range(6))
def test_bulk_counts_equal_the_per_key_counts_on_random_documents(order, seed):
    documents = _random_documents(seed)
    expected = _reference(documents, order)
    assert expected
    assert _bulk(documents, order) == expected


def test_a_combination_listed_by_several_files_of_one_document_counts_once():
    documents = [(1, [("a", "b", "c"), ("a", "b", "c", "d"), ("b", "a", "c")]), (2, [("a", "b", "c")])]
    counts = {key: n for family, key, n in _bulk(documents, 3)}
    assert counts["a + b + c"] == 2            # documents 1 and 2, not 4
    assert counts["b + a + c"] == 1            # order within a set is part of the key
    assert counts["a + b + d"] == 1


def test_small_sets_and_empty_documents_add_nothing():
    assert _bulk([(1, [("a", "b")]), (2, [()]), (3, [])], 3) == []
    assert _bulk([(1, [("a", "b")])], 2) == [("trigram", "a + b", 1)]


def test_flush_windows_and_buffer_limits_do_not_change_the_totals(monkeypatch):
    documents = _random_documents(11, n_documents=60)
    expected = _reference(documents, 3, buffer_size=7)
    monkeypatch.setattr(vocabulary, "_BULK_FLUSH_KEYS", 50)          # several windows mid-stream
    monkeypatch.setattr(vocabulary, "_BULK_DOCUMENT_KEYS", 20)       # reduce within a document too
    assert _bulk(documents, 3) == expected


def test_large_document_waits_for_new_keys_before_reducing_again(monkeypatch):
    import numpy as np

    first = tuple(f"first/{i}" for i in range(7))
    following = [(first[0], first[1], f"later/{i}") for i in range(8)]
    documents = [(1, [first, *following])]
    expected = _reference(documents, 3)
    monkeypatch.setattr(vocabulary, "_BULK_DOCUMENT_KEYS", 10)
    reductions = []
    unique = np.unique

    def track_unique(keys, **kwargs):
        reductions.append(len(keys))
        return unique(keys, **kwargs)

    monkeypatch.setattr(np, "unique", track_unique)
    with VocabularyCounts("") as counts:
        counts.increment_document_combinations("trigram", documents[0][1], 3, 1)
        assert reductions == [35, 43]
        assert _named(counts) == expected


def test_bulk_and_per_key_paths_can_be_mixed_for_different_documents():
    documents = _random_documents(5, n_documents=30)
    expected = _reference(documents, 3)
    counts = VocabularyCounts("", buffer_size=11)
    for document, sets in documents:
        if document % 2:
            counts.increment_document_combinations("trigram", sets, 3, document)
        else:
            for tokens in sets:
                counts.increment_combinations("trigram", tokens, 3, document)
    assert _named(counts) == expected


def test_both_families_stay_separate():
    documents = _random_documents(2, n_documents=20)
    counts = VocabularyCounts("")
    reference = VocabularyCounts("")
    for document, sets in documents:
        counts.increment_document_combinations("bigram", sets, 2, document)
        counts.increment_document_combinations("trigram", sets, 3, document)
        for tokens in sets:
            reference.increment_combinations("bigram", tokens, 2, document)
            reference.increment_combinations("trigram", tokens, 3, document)
    assert _named(counts) == _named(reference)


def test_keys_keep_the_struct_pack_layout_the_rest_of_the_code_reads():
    counts = VocabularyCounts("")
    counts.increment_document_combinations("trigram", [("x", "y", "z")], 3, 1)
    counts.flush()
    ((family, token, n),) = counts.db.execute("SELECT family, token, n FROM counts").fetchall()
    ids = [counts.token_ids[name] for name in ("x", "y", "z")]
    import struct
    assert token == struct.pack(">3I", *ids) and n == 1 and family == "trigram"


def test_the_vocabulary_batch_counter_gives_the_same_table_either_way(tmp_path, monkeypatch):
    """_count_labeled_vocab_batch on multi-file reports: bulk path against the old per-set loop."""
    import sqlite3
    from collimator import data
    from collimator.demo import add_sample, create_schema

    db = tmp_path / "docs.db"
    ids, labels = [], {}
    with sqlite3.connect(db) as conn:
        create_schema(conn)
        for a in range(8):
            members = [add_sample(conn, sha256=f"{1000 + a * 10 + m:064x}", label="good", file_type="python",
                                  report={"traits": [{"id": f"own/{m % 3}/{a % 2}", "crit": 4, "conf": 1},
                                                     {"id": f"cat/{m % 4}", "crit": 4, "conf": 1},
                                                     {"id": f"shared/{m % 2}", "crit": 4, "conf": 1}]},
                                  scanned=False) for m in range(5)]
            row = add_sample(conn, sha256=f"{a + 1:064x}", label="bad", file_type="zip", size=10,
                             report={"risk": 5, "traits": [{"id": "arch/x", "crit": 5, "conf": 1},
                                                           {"id": "cat/1", "crit": 4, "conf": 1}]},
                             path=f"a{a}.zip", members=[(m, f"m{i}.py") for i, m in enumerate(members)])
            ids.append(row)
            labels[row] = 1

    def run(use_bulk):
        if not use_bulk:
            def per_set(self, family, files, order, document=None):
                for paths in files:
                    self.increment_combinations(family, paths, order, document)
            monkeypatch.setattr(VocabularyCounts, "increment_document_combinations", per_set)
        counts = VocabularyCounts("")
        features._count_labeled_vocab_batch(db, [(rid, 1) for rid in ids], counts)
        return _named(counts)

    bulk = run(True)
    monkeypatch.undo()
    assert bulk and bulk == run(False)
