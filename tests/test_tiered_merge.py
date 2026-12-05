"""The tiered merge must give exactly the counts a sequential merge gives, however shards group."""
import random
import shutil
import time
from pathlib import Path

import pytest

from collimator.vocabulary import CountView, TieredMerge, VocabularyCounts, _name


def make_shard(directory: Path, index: int, rng: random.Random, *, stable_ids: bool = True, vocabulary=None) -> Path:
    vocabulary = vocabulary or [f"tok{i}" for i in range(40)]
    path = directory / f"shard-{index:03d}.sqlite"
    counts = VocabularyCounts(str(path), defer_signatures=True, stable_token_ids=stable_ids)
    words = vocabulary[:]
    rng.shuffle(words)                       # a different insertion order gives different local ids when not stable
    for word in words[:5]:
        counts.increment("bigram", (word,), n=1)
    for _ in range(300):
        triple = tuple(rng.choice(vocabulary) for _ in range(3))
        counts.increment("trigram", triple, n=rng.randint(1, 4))
    for _ in range(40):
        counts.increment("bigram", tuple(rng.choice(vocabulary) for _ in range(2)), n=rng.randint(1, 3))
    counts.record_batch(f"count:{index}", None, 10)
    counts.close()
    return path


def logical(counts: VocabularyCounts) -> dict[tuple[str, str], int]:
    counts.flush()
    return {(family, _name(key, counts.tokens)): n
            for family, key, n in counts.db.execute("SELECT family, token, n FROM counts")}


def receipts(counts: VocabularyCounts) -> set[str]:
    return {row[0] for row in counts.db.execute("SELECT id FROM batches")}


def sequential(directory: Path, shards: list[Path]) -> VocabularyCounts:
    destination = VocabularyCounts(str(directory / "sequential.sqlite"))
    for shard in shards:
        copy = directory / f"copy-{shard.name}"
        shutil.copy(shard, copy)
        destination.merge(CountView(str(copy), "trigram"))
    return destination


def tiered(directory: Path, shards: list[Path], **options) -> VocabularyCounts:
    destination = VocabularyCounts(str(directory / "tiered.sqlite"), durable=True, check_same_thread=False)
    merge = TieredMerge(destination, **options)
    for shard in shards:
        copy = directory / f"in-{shard.name}"
        shutil.copy(shard, copy)
        merge.add(CountView(str(copy), "trigram"))
    merge.finish()
    return destination


@pytest.mark.parametrize("stable_ids", [True, False])
@pytest.mark.parametrize("fan_in,threads,shards", [(2, 1, 9), (3, 3, 20), (8, 4, 5), (4, 2, 37)])
def test_matches_a_sequential_merge(tmp_path, stable_ids, fan_in, threads, shards):
    rng = random.Random(7)
    sources = tmp_path / "sources"
    sources.mkdir()
    paths = [make_shard(sources, i, rng, stable_ids=stable_ids) for i in range(shards)]
    work = tmp_path / "work"
    work.mkdir()
    expected = sequential(work, paths)
    actual = tiered(work, paths, fan_in=fan_in, threads=threads, sorter_threads=1)
    assert logical(actual) == logical(expected)
    assert receipts(actual) == receipts(expected) == {f"count:{i}" for i in range(shards)}
    # No run or consumed shard is left behind; only the two destinations remain.
    assert sorted(p.name for p in work.glob("*.sqlite")) == ["sequential.sqlite", "tiered.sqlite"]


def test_a_populated_destination_keeps_its_counts(tmp_path):
    rng = random.Random(11)
    sources = tmp_path / "sources"
    sources.mkdir()
    paths = [make_shard(sources, i, rng) for i in range(10)]
    work = tmp_path / "work"
    work.mkdir()
    expected = sequential(work, paths)
    destination = VocabularyCounts(str(work / "tiered.sqlite"), durable=True, check_same_thread=False)
    destination.increment("trigram", ("tok1", "tok2", "tok3"), n=100)
    destination.flush()
    expected.increment("trigram", ("tok1", "tok2", "tok3"), n=100)
    expected.flush()
    merge = TieredMerge(destination, fan_in=3, threads=2)
    for shard in paths:
        shutil.copy(shard, work / f"in-{shard.name}")
        merge.add(CountView(str(work / f"in-{shard.name}"), "trigram"))
    merge.finish()
    assert logical(destination) == logical(expected)


def test_one_shard_and_no_shards(tmp_path):
    rng = random.Random(3)
    sources = tmp_path / "sources"
    sources.mkdir()
    paths = [make_shard(sources, 0, rng)]
    work = tmp_path / "work"
    work.mkdir()
    assert logical(tiered(work, paths)) == logical(sequential(work, paths))
    empty = VocabularyCounts(str(work / "none.sqlite"), durable=True, check_same_thread=False)
    TieredMerge(empty).finish()
    assert logical(empty) == {}


def test_a_destination_in_write_ahead_mode_is_restored_after_the_bulk_build(tmp_path):
    rng = random.Random(5)
    sources = tmp_path / "sources"
    sources.mkdir()
    paths = [make_shard(sources, i, rng) for i in range(4)]
    work = tmp_path / "work"
    work.mkdir()
    destination = tiered(work, paths, fan_in=2, threads=2)
    assert destination.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert destination.db.execute("PRAGMA synchronous").fetchone()[0] == 2     # FULL


def test_a_failed_merge_reaches_the_producer_and_leaves_no_runs(tmp_path):
    rng = random.Random(9)
    sources = tmp_path / "sources"
    sources.mkdir()
    paths = [make_shard(sources, i, rng) for i in range(5)]
    work = tmp_path / "work"
    work.mkdir()
    destination = VocabularyCounts(str(work / "tiered.sqlite"), durable=True, check_same_thread=False)
    merge = TieredMerge(destination, fan_in=2, threads=2)
    broken = work / "broken.sqlite"
    broken.write_bytes(b"not a database" * 100)
    merge.add(CountView(str(broken), "trigram"))
    copies = []
    for shard in paths:
        copy = work / f"in-{shard.name}"
        shutil.copy(shard, copy)
        copies.append(copy)
    with pytest.raises(Exception):
        for copy in copies:
            merge.add(CountView(str(copy), "trigram"))
            time.sleep(0.2)             # let the failing group run and be seen
        merge.finish()
    merge.abort()
    assert not list(work.glob("run-*"))


def test_backpressure_never_deadlocks(tmp_path):
    rng = random.Random(13)
    sources = tmp_path / "sources"
    sources.mkdir()
    paths = [make_shard(sources, i, rng) for i in range(30)]
    work = tmp_path / "work"
    work.mkdir()
    expected = sequential(work, paths)
    actual = tiered(work, paths, fan_in=3, threads=1, max_unmerged=4)
    assert logical(actual) == logical(expected)



@pytest.mark.parametrize("stable_ids", [True, False])
@pytest.mark.parametrize("ranges", [2, 5, 8])
def test_ranged_merge_equals_the_sequential_writer(tmp_path, stable_ids, ranges):
    from collimator.vocabulary import RangedMerge

    rng = random.Random(11)
    shards_dir = tmp_path / "shards"
    shards_dir.mkdir()
    shards = [make_shard(shards_dir, i, rng, stable_ids=stable_ids) for i in range(13)]
    expected = sequential(tmp_path, shards)
    work = tmp_path / "work"
    work.mkdir()
    destination = VocabularyCounts(str(work / "ranged.sqlite"), durable=True, check_same_thread=False)
    merge = RangedMerge(destination, ranges=ranges, max_unmerged=3)
    for shard in shards:
        copy = work / f"in-{shard.name}"
        shutil.copy(shard, copy)
        merge.add(CountView(str(copy), "trigram"))
    merge.finish()
    assert logical(destination) == logical(expected)
    assert receipts(destination) == receipts(expected)
    assert sorted(path.name for path in work.iterdir() if path.suffix == ".sqlite") == ["ranged.sqlite"]


def test_ranged_merge_surfaces_a_writer_failure_and_leaves_no_slices(tmp_path):
    from collimator.vocabulary import RangedMerge

    rng = random.Random(3)
    good = make_shard(tmp_path, 0, rng)
    destination = VocabularyCounts(str(tmp_path / "out.sqlite"), durable=True, check_same_thread=False)
    merge = RangedMerge(destination, ranges=3)
    merge.add(CountView(str(good), "trigram"))
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"not a database")
    merge.add(CountView(str(broken), "trigram"))
    with pytest.raises(Exception):
        merge.finish()
    merge.abort()
    assert not list(tmp_path.glob("range-*"))
