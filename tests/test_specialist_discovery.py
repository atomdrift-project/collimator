"""Concurrent discovery returns exactly what the sequential version did, only sooner."""
import argparse
import importlib.util
import threading
import concurrent.futures
import time
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "azoth_specialist_suite_discovery", Path(__file__).resolve().parents[1] / "scripts" / "azoth_specialist_suite.py")
suite = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(suite)

GROUPS = {"alpha": ("a1", "a2"), "beta": ("b1",), "gamma": ("c1",), "delta": ("d1",), "tiny": ("t1",), "echo": ("e1",)}
COUNTS = {"alpha": (900, 5000), "beta": (700, 4000), "gamma": (10, 4000), "delta": (800, 20), "tiny": (1, 1), "echo": (600, 3000)}
FILETYPES = [
    {"name": "zip", "file_types": ["zip"], "bad": 500, "good": 900, "total": 1400},
    {"name": "pdf", "file_types": ["pdf", "pdfx"], "bad": 80, "good": 2000, "total": 2080},
]


def _args(**kw):
    base = dict(db="db", max_id=123, min_bad=50, min_good=50, only=None)
    base.update(kw)
    return argparse.Namespace(**base)


@pytest.fixture
def stubbed(monkeypatch):
    state = {"active": 0, "peak": 0, "calls": []}
    lock = threading.Lock()

    def track(delay):
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        time.sleep(delay)
        with lock:
            state["active"] -= 1

    def count_rows(db, *, file_types, max_id, min_score):
        track(0.15)
        name = next(n for n, ft in GROUPS.items() if ft == file_types)
        bad, good = COUNTS[name]
        state["calls"].append(name)
        return {"bad": bad, "good": good, "total": bad + good}

    def eligible(db, *, max_id, min_score, min_bad, min_good, file_types=None):
        track(0.3)
        state["eligible_file_types"] = file_types
        yield from (r for r in FILETYPES if file_types is None or set(r["file_types"]) & set(file_types))

    monkeypatch.setattr(suite, "DEPLOYMENT_GROUPS", GROUPS)
    monkeypatch.setattr(suite, "_count_rows", count_rows)
    monkeypatch.setattr(suite, "_eligible_filetypes", eligible)
    monkeypatch.delenv("AZOTH_DISCOVERY_WORKERS", raising=False)
    # Stubs live in this process: run discovery's processes as threads here.
    monkeypatch.setattr(suite, "_discovery_pool",
                        lambda workers, _level: concurrent.futures.ThreadPoolExecutor(max_workers=workers))
    monkeypatch.delenv(suite.data.CORPUS_PASS_CACHE_ENV, raising=False)
    return state


def _expected(only=None):
    groups = [{"name": n, "kind": "filegroup", "file_types": sorted(ft), "bad": COUNTS[n][0],
               "good": COUNTS[n][1], "total": sum(COUNTS[n])}
              for n, ft in GROUPS.items() if COUNTS[n][0] >= 50 and COUNTS[n][1] >= 50]
    types = [{"name": r["name"], "kind": "filetype", "file_types": r["file_types"], "bad": r["bad"],
              "good": r["good"], "total": r["total"]} for r in FILETYPES]
    selected = groups + types
    return [t for t in selected if only is None or t["name"] in only]


def test_the_result_is_what_the_sequential_version_returned(stubbed):
    assert suite._targets(_args()) == _expected()


def test_groups_below_the_gate_are_skipped_in_order(stubbed, caplog):
    caplog.set_level("INFO")
    targets = suite._targets(_args())
    assert [t["name"] for t in targets if t["kind"] == "filegroup"] == ["alpha", "beta", "echo"]
    skipped = [r.getMessage().split(":")[0] for r in caplog.records if "skipping filegroup" in r.getMessage()]
    assert skipped == ["gamma", "delta", "tiny"]               # logged in the original group order


def test_discovery_passes_overlap_instead_of_running_one_after_another(stubbed):
    started = time.monotonic()
    suite._targets(_args())
    elapsed = time.monotonic() - started
    assert stubbed["peak"] > 1
    assert elapsed < 0.85, elapsed                              # sequential: 6 x 0.15 + 0.3 = 1.2 s


def test_a_single_thread_still_works_and_matches(stubbed, monkeypatch):
    monkeypatch.setenv("AZOTH_DISCOVERY_WORKERS", "1")
    assert suite._targets(_args()) == _expected()
    assert stubbed["peak"] == 1


def test_only_gives_the_same_targets(stubbed):
    assert suite._targets(_args(only=["beta", "pdf"])) == _expected(only={"beta", "pdf"})


def test_only_narrows_discovery_to_the_requested_routes(stubbed):
    suite._targets(_args(only=["beta", "pdf"]))
    assert stubbed["calls"] == ["beta"]                         # no other group is counted
    assert "pdf" in stubbed["eligible_file_types"] and "zip" not in stubbed["eligible_file_types"]


def test_only_groups_skips_the_filetype_pass(stubbed):
    assert suite._targets(_args(only=["alpha"])) == _expected(only={"alpha"})
    assert "eligible_file_types" not in stubbed


def test_only_reads_the_cached_full_pass_when_there_is_one(stubbed, monkeypatch, tmp_path):
    monkeypatch.setenv(suite.data.CORPUS_PASS_CACHE_ENV, str(tmp_path))
    suite._targets(_args(only=["beta", "pdf"]))
    assert "pdf" in stubbed["eligible_file_types"]               # nothing cached yet: narrowed
    monkeypatch.setattr(suite, "_full_filetype_pass_cached", lambda db, max_id: (db, max_id) == ("db", 123))
    assert suite._targets(_args(only=["beta", "pdf"])) == _expected(only={"beta", "pdf"})
    assert stubbed["eligible_file_types"] is None and stubbed["calls"][-1] == "beta"
    del stubbed["eligible_file_types"]
    suite._targets(_args(only=["alpha"]))                        # groups alone still skip the pass
    assert "eligible_file_types" not in stubbed


def test_the_cache_check_finds_the_pass_eligible_filetypes_saves(monkeypatch, tmp_path):
    data = suite.data
    monkeypatch.setenv(data.CORPUS_PASS_CACHE_ENV, str(tmp_path))
    row = data.CorpusRow(1, "ab" * 32, 1, "pdf", 0, "", 10)
    monkeypatch.setattr(data, "_stream_corpus_uncached", lambda db, **kw: iter([row]))
    assert not suite._full_filetype_pass_cached("db", 123)
    list(suite._eligible_filetypes("db", max_id=123, min_score=None, min_bad=0, min_good=0))
    assert suite._full_filetype_pass_cached("db", 123)
    assert not suite._full_filetype_pass_cached("db", 124)
    monkeypatch.delenv(data.CORPUS_PASS_CACHE_ENV)
    assert not suite._full_filetype_pass_cached("db", 123)


def test_merged_spellings_stay_in_the_narrowed_pass():
    spellings = suite.data.expand_route_filetypes(("pkg_info", "tar"))
    assert {"pkg-info", "pkg_info", "tar.gz", "tar.zst"} <= set(spellings)


def test_a_failing_pass_surfaces_instead_of_being_swallowed(stubbed, monkeypatch):
    def broken(db, *, file_types, max_id, min_score):
        raise RuntimeError("database went away")

    monkeypatch.setattr(suite, "_count_rows", broken)
    with pytest.raises(RuntimeError, match="database went away"):
        suite._targets(_args())
