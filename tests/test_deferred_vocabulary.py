"""Token sets are stored exactly, and combination counts are made when read."""
from collections import Counter
from itertools import combinations
import shutil
import sqlite3

import pytest

from collimator import vocabulary
from collimator.vocabulary import CountView, VocabularyCounts


@pytest.mark.parametrize('stable', [False, True])
@pytest.mark.parametrize('collision', [False, True])
def test_repeated_signatures_across_shards_preserve_archive_unions(tmp_path, monkeypatch, stable, collision):
    if collision:
        monkeypatch.setattr(vocabulary, '_token_hash', lambda _: 7)
    expected = Counter()
    with VocabularyCounts(str(tmp_path/'master.sqlite')) as merged:
        for batch in range(4):
            path = tmp_path / f'worker{batch}.sqlite'
            with VocabularyCounts(str(path), stable_token_ids=stable, signature_bytes=1, buffer_size=2) as worker:
                worker._token_id('a' if batch%2 else 'z')
                worker.group_combinations('trigram', ['a','b','c','d'], 3, n=batch+1)
                expected.update({' + '.join(x):batch+1 for x in combinations('abcd',3)})
                # One archive: a combination its files share counts once.
                worker.increment_document_combinations('trigram', [tuple('abc'), tuple('bce'), tuple('abc')], 3, batch)
                expected.update({'a + b + c', 'b + c + e'})
                worker.record_batch(f'count:{batch}', None, batch+2)
            merged.merge(CountView(str(path),'trigram'))
        assert merged.db.execute('SELECT count(*),sum(n) FROM signatures').fetchone() == (1,10)
        assert merged.db.execute('SELECT count(*),sum(n) FROM documents').fetchone() == (1,4)
        assert len(list(merged.completed_batches('count'))) == 4
        assert dict(merged.view('trigram').items()) == expected
        # The sets stay: counts at another threshold are made from them again.
        assert merged.db.execute('SELECT count(*) FROM signatures').fetchone()[0] == 1
        assert merged.top('trigram', 1, 1) == ['a + b + c']


def test_failed_count_write_leaves_neither_counts_nor_state(tmp_path):
    path=tmp_path/'master.sqlite'
    with VocabularyCounts(str(path), durable=True) as counts:
        counts.group_combinations('bigram', ['a','b','c'], 2, n=9)
        counts.flush()
        counts.db.execute("CREATE TRIGGER reject BEFORE INSERT ON counts BEGIN SELECT RAISE(ABORT,'interrupted'); END")
        counts.db.commit()
        with pytest.raises(sqlite3.IntegrityError,match='interrupted'):
            counts.top('bigram', 1, 1)
        assert counts.db.execute('SELECT count(*) FROM counts').fetchone()[0] == 0
        assert counts.state('combined:bigram') is None
        assert counts.db.execute('SELECT sum(n) FROM signatures').fetchone()[0] == 9
    with VocabularyCounts(str(path),durable=True,resume=True) as counts:
        counts.db.execute('DROP TRIGGER reject');counts.db.commit()
        assert dict(counts.view('bigram').items()) == {'a + b':9,'a + c':9,'b + c':9}


def test_failed_signature_merge_keeps_counts_and_progress_atomic(tmp_path):
    path=tmp_path/'source.sqlite';master=tmp_path/'master.sqlite'
    with VocabularyCounts(str(path)) as worker:
        worker.group_combinations('bigram',['a','b'],2,n=5)
        worker.record_batch('count:1',None,5)
    backup=tmp_path/'retry.sqlite';shutil.copyfile(path,backup)
    with VocabularyCounts(str(master),durable=True) as merged:
        merged.db.execute("CREATE TRIGGER reject BEFORE INSERT ON batches BEGIN SELECT RAISE(ABORT,'interrupted'); END")
        merged.db.commit()
        with pytest.raises(sqlite3.IntegrityError,match='interrupted'):
            merged.merge(CountView(str(path),'bigram'))
        assert merged.db.execute('SELECT count(*) FROM signatures').fetchone()[0] == 0
        assert list(merged.completed_batches('count')) == []
    with VocabularyCounts(str(master),durable=True,resume=True) as merged:
        merged.db.execute('DROP TRIGGER reject');merged.db.commit()
        merged.merge(CountView(str(path),'bigram'))
        merged.merge(CountView(str(backup),'bigram'))
        assert dict(merged.view('bigram').items()) == {'a + b':5}
        assert len(list(merged.completed_batches('count'))) == 1


def test_a_shard_view_counts_its_sets(tmp_path):
    path=tmp_path/'source.sqlite'
    with VocabularyCounts(str(path)) as worker:
        worker.group_combinations('bigram',['a','b'],2,n=5)
    assert dict(CountView(str(path),'bigram').items()) == {'a + b': 5}


def _ranked(counts):
    return sorted(counts, key=lambda name: (-counts[name], name))


def test_top_is_exact_whatever_floor_the_counts_were_made_at(tmp_path, monkeypatch):
    # 40 tokens; token i is in documents i..39, so lower tokens and their pairs are rarer.
    names = [f't/{i:02d}' for i in range(40)]
    expected = Counter()
    with VocabularyCounts(str(tmp_path/'counts.sqlite')) as counts:
        for document in range(40):
            tokens = names[:document + 1]
            counts.group_combinations('bigram', tokens, 2)
            expected.update(' + '.join(pair) for pair in combinations(tokens, 2))
        monkeypatch.setattr(vocabulary, '_COMBINE_RANK', 10)
        assert counts.top('bigram', 10, 1) == sorted(_ranked(expected)[:10])
        floor = counts.state('combined:bigram')['floor']
        assert floor > 1
        stored = counts.db.execute("SELECT count(*) FROM counts WHERE family='bigram'").fetchone()[0]
        assert stored == sum(n >= floor for n in expected.values())
        # More than were stored: the floor drops until enough qualify, and the answer stays exact.
        assert counts.top('bigram', 500, 1) == sorted(_ranked(expected)[:500])
        assert 1 < counts.state('combined:bigram')['floor'] < floor
        assert counts.state('combined:bigram')['stored'] >= 500
        # Benign filtering needs every candidate counted: the floor is the minimum.
        counts.increment('benign_bigram', ('t/38', 't/39'))
        assert counts.top('bigram', 3, 1, benign_family='benign_bigram', benign_ceiling=0) == sorted(
            [name for name in _ranked(expected) if name != 't/38 + t/39'][:3])
        assert counts.state('combined:bigram')['floor'] == 1


def test_ranked_pages_continue_past_the_stored_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(vocabulary, '_COMBINE_RANK', 5)
    names = [f't/{i:02d}' for i in range(20)]
    expected = Counter()
    with VocabularyCounts(str(tmp_path/'counts.sqlite')) as counts:
        for document in range(20):
            tokens = names[:document + 1]
            counts.group_combinations('trigram', tokens, 3)
            expected.update(' + '.join(t) for t in combinations(tokens, 3))
        pages, after = [], None
        while page := counts.ranked_page('trigram', 50, 1, after):
            pages += page
            key, n = page[-1]
            after = (n, ' + '.join(counts.token_parts(key)), key.hex())
        assert [(' + '.join(counts.token_parts(k)), n) for k, n in pages] == [
            (name, expected[name]) for name in _ranked(expected)]


def test_new_sets_after_counting_are_counted_again(tmp_path):
    with VocabularyCounts(str(tmp_path/'counts.sqlite')) as counts:
        counts.group_combinations('bigram', ['a','b'], 2, n=2)
        assert counts.top('bigram', 1, 1) == ['a + b']
        counts.group_combinations('bigram', ['c','d'], 2, n=3)
        assert counts.top('bigram', 1, 1) == ['c + d']


def test_sets_must_be_in_token_order():
    with VocabularyCounts() as counts:
        with pytest.raises(ValueError, match='sorted order'):
            counts.group_combinations('bigram', ['b','a'], 2)
        with pytest.raises(ValueError, match='sorted order'):
            counts.increment_document_combinations('trigram', [('a','b','c'), ('c','b','a')], 3, 1)


def test_direct_counts_and_sets_of_one_family_are_refused():
    with VocabularyCounts() as counts:
        counts.increment('bigram', ('a', 'b'), n=2)
        counts.group_combinations('bigram', ['a','b'], 2, n=3)
        with pytest.raises(ValueError, match='both direct counts and token sets'):
            counts.top('bigram', 1, 1)


def test_other_orders_count_directly():
    with VocabularyCounts() as counts:
        counts.group_combinations('quintgram', ['a','b','c','d','e','f'], 5, n=2)
        assert counts.view('quintgram') == {' + '.join(q): 2 for q in combinations('abcdef', 5)}
        assert counts.db.execute('SELECT count(*) FROM signatures').fetchone()[0] == 0


def test_checkpoint_owner_cleans_only_orphan_work_directories(tmp_path):
    from collimator.features import _vocabulary_counts
    checkpoint=tmp_path/'checkpoint';checkpoint.mkdir()
    outside=tmp_path/'outside';outside.mkdir()
    (outside/'keep').write_text('keep')
    (checkpoint/'materialize-link').symlink_to(outside,target_is_directory=True)
    for name in ('workers-dead','materialize-dead','keep'):
        (checkpoint/name).mkdir()
        (checkpoint/name/'data').write_text('data')
    with _vocabulary_counts(checkpoint):
        assert not (checkpoint/'workers-dead').exists()
        assert not (checkpoint/'materialize-dead').exists()
        assert (checkpoint/'keep/data').read_text()=='data'
        assert (outside/'keep').read_text()=='keep'
        assert (checkpoint/'materialize-link').is_symlink()
