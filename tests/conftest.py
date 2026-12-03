"""Shared test seams."""
import pytest

from collimator import data

_REAL_FETCH = data.fetch_cleave_results
_REAL_ITER = data.iter_cleave_results


@pytest.fixture(autouse=True)
def _no_shared_fit_history(monkeypatch):
    """Keep tests from reading or appending to the repository's measured-fit history."""
    monkeypatch.setenv("COLLIMATOR_FIT_HISTORY_FILE", "")


@pytest.fixture(autouse=True)
def _iteration_follows_a_patched_fetch(monkeypatch):
    """Tests stub the database by patching ``data.fetch_cleave_results``.

    ``iter_cleave_results`` yields what that function returns, so while it is
    patched the iterator serves the stub's items; otherwise it is the real one.
    """
    def iterate(dsn, ids, *, evaluation_labels=None, stats=None, ordered=False):
        fetch = data.fetch_cleave_results
        if fetch is _REAL_FETCH:
            return _REAL_ITER(dsn, ids, evaluation_labels=evaluation_labels, stats=stats, ordered=ordered)
        kwargs = {} if evaluation_labels is None else {"evaluation_labels": evaluation_labels}
        items = fetch(dsn, list(ids), **kwargs)
        if stats is not None:
            stats.update(rows=len(items), files=sum(
                len(item["cleave_result"].get("files", ())) if isinstance(item["cleave_result"], dict) else 0
                for item in items.values()))
        return iter([(rid, items[rid]) for rid in dict.fromkeys(ids) if rid in items])

    monkeypatch.setattr(data, "iter_cleave_results", iterate)
