"""Which benign rows trigram filtering reads, and what keys shared vocabulary counts."""
import random

from collimator import features


def test_small_routes_read_every_benign_row():
    rows = list(range(1, 1001))
    assert features._benign_prevalence_rows(rows, 0.01) == rows


def test_large_routes_read_a_stable_sample(monkeypatch):
    monkeypatch.setattr(features, "BENIGN_PREVALENCE_SAMPLE", 100)
    rows = list(range(1, 5001))
    sample = features._benign_prevalence_rows(rows, 0.01)
    assert len(sample) == 100 and sample == sorted(sample) and set(sample) <= set(rows)
    shuffled = rows[:]
    random.Random(7).shuffle(shuffled)
    assert features._benign_prevalence_rows(shuffled, 0.01) == sample
    # A growing corpus keeps most of the earlier sample: ranks are fixed per row ID.
    grown = features._benign_prevalence_rows(rows + list(range(5001, 5501)), 0.01)
    assert len(set(grown) & set(sample)) >= 85


def test_zero_fraction_reads_every_benign_row(monkeypatch):
    monkeypatch.setattr(features, "BENIGN_PREVALENCE_SAMPLE", 10)
    rows = list(range(1, 501))
    assert features._benign_prevalence_rows(rows, 0) == rows


def test_vocabulary_identity_keys_on_counting_settings_not_resource_knobs(monkeypatch):
    rows = [(1, 0), (2, 1)]
    base = features.vocabulary_identity("db", rows)
    monkeypatch.setenv("COLLIMATOR_VOCAB_MERGE_THREADS", "9")
    monkeypatch.setenv("COLLIMATOR_MEM_RESERVE_GB", "3")
    monkeypatch.setenv("COLLIMATOR_SHARED_VOCAB_DIR", "/elsewhere")
    assert features.vocabulary_identity("db", rows) == base
    monkeypatch.setenv("COLLIMATOR_PACKAGED_CAPABILITY_MODE", "ids")
    assert features.vocabulary_identity("db", rows) != base
