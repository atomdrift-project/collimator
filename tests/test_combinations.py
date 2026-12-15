"""rust/combinations against a brute-force count of every combination."""

import random
import struct

import pytest

from collimator import combinations


def _count(order, minimum, rank, tokens, docs):
    return combinations.count(order, minimum, rank, tokens, len(docs),
                              (combinations.encode(w, sets) for w, sets in docs))

try:
    combinations.binary()
except FileNotFoundError:
    pytest.skip("collimator-combinations is not built", allow_module_level=True)


def _corpus(seed, documents=400, vocabulary=60, multi=0.2):
    rng = random.Random(seed)
    tokens = rng.sample(range(1, 2**32 - 1), vocabulary)
    # Skewed token popularity, as finding paths have: a few in most documents.
    popularity = [1 / (1 + i) ** 0.8 for i in range(vocabulary)]
    docs = []
    for _ in range(documents):
        sets = []
        for _ in range(rng.randint(2, 4) if rng.random() < multi else 1):
            chosen = {i for i in range(vocabulary) if rng.random() < popularity[i]}
            sets.append([tokens[i] for i in sorted(chosen)])
        docs.append((rng.randint(1, 3), sets))
    return tokens, docs


@pytest.mark.parametrize("order", [2, 3, 4])
@pytest.mark.parametrize("minimum,rank", [(1, 1), (5, 50), (5, 400), (2, 10**9), (300, 10)])
@pytest.mark.parametrize("seed", [1, 2])
def test_counts_match_brute_force(order, minimum, rank, seed):
    tokens, docs = _corpus(seed)
    threshold, found = _count(order, minimum, rank, tokens, docs)
    expected_threshold, expected = combinations.reference(order, minimum, rank, tokens, docs)
    assert threshold == expected_threshold
    assert {bytes(key): int(n) for key, n in found} == expected
    assert threshold >= minimum
    assert threshold == minimum or len(found) >= rank


def test_output_is_in_key_order_and_counts_each_document_once():
    tokens = [7, 3, 9]
    # One document lists the pair (7, 3) in two sets: it counts once, with its weight.
    docs = [(5, [[7, 3], [7, 3, 9]]), (1, [[3, 9]])]
    threshold, found = _count(2, 1, 10**9, tokens, docs)
    pairs = {struct.unpack(">2I", bytes(k)): int(n) for k, n in found}
    assert pairs == {(7, 3): 5, (7, 9): 5, (3, 9): 6}
    assert [bytes(k) for k, _ in found] == sorted(bytes(k) for k, _ in found)
    assert threshold == 1  # every pair is wanted, so the threshold is the minimum
    # One pair is wanted: no threshold above the second most frequent token (6) can give one.
    threshold, found = _count(2, 1, 1, tokens, docs)
    assert threshold == 6
    assert {struct.unpack(">2I", bytes(k)): int(n) for k, n in found} == {(3, 9): 6}


def test_sets_out_of_token_order_are_refused():
    with pytest.raises(RuntimeError):
        _count(2, 1, 1, [1, 2], [(1, [[2, 1]])])
