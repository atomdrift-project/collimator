"""Shared test seams."""
import pytest

from collimator import data

_REAL_FETCH = data.fetch_cleave_results
_REAL_ITER = data.iter_cleave_results
_REAL_ITER_BATCHES = data.iter_cleave_result_batches


@pytest.fixture(autouse=True)
def _no_shared_fit_history(monkeypatch):
    """Keep tests from reading or appending to the repository's measured-fit history."""
    monkeypatch.setenv("COLLIMATOR_FIT_HISTORY_FILE", "")


@pytest.fixture(autouse=True)
def _no_repository_cohorts(monkeypatch):
    """Keep experiments from evaluating on the repository's route cohorts (out/autocollie/cohorts)."""
    monkeypatch.setenv("COLLIMATOR_EVAL_COHORT_DIR", "none")


@pytest.fixture(autouse=True)
def _python_extraction(monkeypatch):
    """Extract rows in Python: most tests stub reports as dicts, which scan's extractor never sees.

    Tests of the Rust path (tests/test_rust_extract.py) turn it back on.
    """
    monkeypatch.setenv("COLLIMATOR_RUST_EXTRACTION", "0")


@pytest.fixture(autouse=True)
def _iteration_follows_a_patched_fetch(monkeypatch):
    """Tests stub the database by patching ``data.fetch_cleave_results``.

    ``iter_cleave_results`` and ``iter_cleave_result_batches`` yield what that
    function returns, so while it is patched they serve the stub's items;
    otherwise they use the real implementations.
    """
    def iterate_batches(dsn, ids, *, evaluation_labels=None, stats=None, ordered=False,
                        release_connection=False, stored=False):
        fetch = data.fetch_cleave_results
        if fetch is _REAL_FETCH:
            return _REAL_ITER_BATCHES(
                dsn, ids, evaluation_labels=evaluation_labels, stats=stats, ordered=ordered,
                release_connection=release_connection, stored=stored,
            )
        if stored:
            raise AssertionError("a patched fetch serves decoded reports only")
        kwargs = {} if evaluation_labels is None else {"evaluation_labels": evaluation_labels}
        group = list(dict.fromkeys(ids)) if ordered else sorted(set(ids))
        items = fetch(dsn, list(ids), **kwargs)
        if stats is not None:
            stats.update(rows=len(items), files=sum(
                len(item["cleave_result"].get("files", ())) if isinstance(item["cleave_result"], dict) else 0
                for item in items.values()))
        return iter([(group, items)])

    def iterate(dsn, ids, *, evaluation_labels=None, stats=None, ordered=False,
                release_connection=False):
        fetch = data.fetch_cleave_results
        if fetch is _REAL_FETCH:
            return _REAL_ITER(
                dsn, ids, evaluation_labels=evaluation_labels, stats=stats, ordered=ordered,
                release_connection=release_connection,
            )
        kwargs = {} if evaluation_labels is None else {"evaluation_labels": evaluation_labels}
        items = fetch(dsn, list(ids), **kwargs)
        if stats is not None:
            stats.update(rows=len(items), files=sum(
                len(item["cleave_result"].get("files", ())) if isinstance(item["cleave_result"], dict) else 0
                for item in items.values()))
        return iter([(rid, items[rid]) for rid in dict.fromkeys(ids) if rid in items])

    monkeypatch.setattr(data, "iter_cleave_result_batches", iterate_batches)
    monkeypatch.setattr(data, "iter_cleave_results", iterate)
