"""Scoring routes with each row decoded once for all routes gives the route-by-route tables."""
import argparse
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest

from collimator import bundle, data, features
from collimator.demo import write_reports

SCRIPT = str(Path(__file__).parents[1] / "scripts/azoth_oof_score_routes.py")


class _Script:
    """The script as a real module, so patched attributes are what its functions see."""
    def __init__(self):
        spec = importlib.util.spec_from_file_location("oof_routes_under_test", SCRIPT)
        self.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.module
        spec.loader.exec_module(self.module)

    def __getitem__(self, name):
        return getattr(self.module, name)

    def __setitem__(self, name, value):
        setattr(self.module, name, value)


@pytest.fixture
def scorer():
    script = _Script()
    yield script
    sys.modules.pop("oof_routes_under_test", None)


class FakeEnsemble:
    """Probability = row sum scaled by the model's identity, so any mixup of specs shows."""
    def __init__(self, scale):
        self.scale = scale

    def predict_logit(self, matrix):
        return (matrix.toarray().sum(axis=1) + 0.25) * self.scale / 100.0


def _bundle(root, route, name, vocab, scale):
    directory = root / route
    directory.mkdir(parents=True)
    features.FeatureSpec(presence_vocab=vocab, feature_names=[f"present:{v}" for v in vocab],
                         total_features=len(vocab)).save(directory / "feature_spec.json")
    (directory / "scale").write_text(str(scale))
    (directory / "model.txt").write_text("fake")
    return directory


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Types t1..t3; route r1 scores t1+t2, route r2 scores t2+t3; every fold has its own spec."""
    rows_by_type = {"t1": [], "t2": [], "t3": []}
    stored = []
    for rid in range(1, 91):
        kind = ("t1", "t2", "t3")[rid % 3]
        sha = f"{rid * 7919:064x}"
        report = {"v": "4", "fs": [{"type": "elf", "ts": [{"i": ("a", "b", "c")[rid % 3], "l": 4, "c": 1.0}]}]}
        stored.append({"id": rid, "report": report, "score": 4})
        rows_by_type[kind].append((rid, sha, "", 4, rid % 2, sha))
    db = tmp_path / "reports.sqlite"
    write_reports(db, stored)
    folds = {data.oof_fold_of(row[5]) for rows in rows_by_type.values() for row in rows}
    assert folds == {0, 1, None}
    roots = {name: tmp_path / name for name in ("fold-a", "fold-b", "prod")}
    for k, (route, vocab) in enumerate((("filetypes/r1", ["a", "b"]), ("filetypes/r2", ["b", "c"]))):
        for j, root in enumerate(roots.values()):
            _bundle(root, route, root.name, vocab if j != 1 else vocab[::-1], 10 * (k + 1) + j)
    route_types = {"filetypes/r1": ["t1", "t2"], "filetypes/r2": ["t2", "t3"]}

    def fetch(_db, file_types, _max_id):
        merged = {row[0]: row for t in file_types for row in rows_by_type[t]}
        return [merged[k] for k in sorted(merged)]

    monkeypatch.setattr(bundle.Ensemble, "load_bundle",
                        staticmethod(lambda directory: FakeEnsemble(int((Path(directory) / "scale").read_text()))))
    return db, roots, route_types, fetch


def _route_by_route(scorer, db, roots, route_types, fetch):
    expected = {}
    for route, types in route_types.items():
        fold_0, fold_1, test_rows = scorer["_split_by_fold"](fetch(db, types, 0))
        parts = [
            scorer["_score_rows"](db, subset, roots[root] / route, workers=1)
            for subset, root in ((fold_0, "fold-a"), (fold_1, "fold-b"), (test_rows, "prod")) if subset
        ]
        expected[route] = scorer["_combine"](parts)
    return expected


@pytest.mark.parametrize("workers", [1, 2])
def test_shared_decode_tables_equal_route_by_route_tables(scorer, world, tmp_path, workers):
    db, roots, route_types, fetch = world
    scorer["_fetch_route_rows"] = fetch
    expected = _route_by_route(scorer, db, roots, route_types, fetch)
    units = scorer["_decode_sharing_units"](sorted(route_types), route_types)
    assert sorted(units) == [(("t1",), ("filetypes/r1",)), (("t2",), ("filetypes/r1", "filetypes/r2")),
                             (("t3",), ("filetypes/r2",))]
    out = tmp_path / "out"
    args = argparse.Namespace(db=db, output_dir=out, workers=workers, max_id=0)
    fold_roots = {0: scorer["_route_paths"](roots["fold-a"]), 1: scorer["_route_paths"](roots["fold-b"]),
                  None: scorer["_route_paths"](roots["prod"])}
    with features.MetadataExtractionPool(workers) as pool:
        scorer["_score_units_with_shared_decode"](args, units, sorted(route_types), fold_roots, pool)
    assert not (out / ".parts").exists()
    for route in route_types:
        with np.load(out / route / "threshold_scores.npz") as table:
            assert set(table.files) >= set(expected[route])
            for key, want in expected[route].items():
                assert table[key].dtype == want.dtype, key
                assert np.array_equal(table[key], want), (route, key)
            assert int(table["corpus_samples"]) == len(want)


def test_a_route_without_a_prod_bundle_is_scored_on_its_folds_only(scorer, world, tmp_path):
    db, roots, route_types, fetch = world
    import shutil
    shutil.rmtree(roots["prod"] / "filetypes/r2")
    scorer["_fetch_route_rows"] = fetch
    units = scorer["_decode_sharing_units"](sorted(route_types), route_types)
    args = argparse.Namespace(db=db, output_dir=tmp_path / "out", workers=1, max_id=0)
    fold_roots = {0: scorer["_route_paths"](roots["fold-a"]), 1: scorer["_route_paths"](roots["fold-b"]),
                  None: scorer["_route_paths"](roots["prod"])}
    scorer["_score_units_with_shared_decode"](args, units, sorted(route_types), fold_roots, None)
    with np.load(tmp_path / "out/filetypes/r2/threshold_scores.npz") as r2, \
            np.load(tmp_path / "out/filetypes/r1/threshold_scores.npz") as r1:
        assert all(data.oof_fold_of(sha) is not None for sha in r2["canonical_shas"])
        assert any(data.oof_fold_of(sha) is None for sha in r1["canonical_shas"])


def test_units_group_types_by_the_routes_that_score_them(scorer):
    types = {"a": ["x", "y", "z"], "b": ["y", "z"], "c": ["w"]}
    units = scorer["_decode_sharing_units"](["a", "b", "c"], types)
    assert units == [(("y", "z"), ("a", "b")), (("w",), ("c",)), (("x",), ("a",))] or sorted(units) == sorted(
        [(("y", "z"), ("a", "b")), (("w",), ("c",)), (("x",), ("a",))])
    # every route keeps exactly its own types
    for route, own in types.items():
        assert {t for ts, rs in units if route in rs for t in ts} == set(own)


def test_spellings_of_one_type_are_one_unit_member(scorer):
    units = scorer["_decode_sharing_units"](["a", "b"], {"a": ["python_sdist", "pythonsdist"], "b": ["pythonsdist"]})
    assert len(units) == 1 and units[0][1] == ("a", "b") and len(units[0][0]) == 1


def test_partial_tables_round_trip_with_ascii_hashes(scorer, tmp_path):
    part = {
        "row_ids": np.array([3, 1], dtype=np.int64), "sha256": np.array(["ab" * 32, "cd" * 32]),
        "scores": np.array([4, 5], dtype=np.int32), "labels": np.array([1, 0], dtype=np.int8),
        "logits": np.array([0.5, 0.25], dtype=np.float32), "canonical_shas": np.array(["ef" * 32, "01" * 32]),
    }
    scorer["_save_part"](tmp_path / "p.npz", part)
    with np.load(tmp_path / "p.npz") as raw:
        assert raw["sha256"].dtype.kind == "S"
    loaded = scorer["_load_part"](tmp_path / "p.npz")
    for key, value in part.items():
        assert loaded[key].dtype == value.dtype and np.array_equal(loaded[key], value), key
    part["sha256"] = np.array(["é" * 32, "cd" * 32])
    scorer["_save_part"](tmp_path / "q.npz", part)
    assert np.array_equal(scorer["_load_part"](tmp_path / "q.npz")["sha256"], part["sha256"])


def test_a_job_extracts_under_its_own_feature_settings_and_restores_them(monkeypatch):
    import os

    from collimator import features

    monkeypatch.setenv("COLLIMATOR_TRAIT_PATH_DEPTH", "3")
    monkeypatch.delenv("COLLIMATOR_ATTACK_FEATURES", raising=False)
    features.feature_config_from_env.cache_clear()
    before = features.feature_config_from_env()
    with features._job_feature_env((("COLLIMATOR_ATTACK_FEATURES", "1"), ("COLLIMATOR_TRAIT_PATH_DEPTH", "5"))):
        assert os.environ["COLLIMATOR_TRAIT_PATH_DEPTH"] == "5"
        inside = features.feature_config_from_env()
    assert inside != before
    assert os.environ["COLLIMATOR_TRAIT_PATH_DEPTH"] == "3" and "COLLIMATOR_ATTACK_FEATURES" not in os.environ
    assert features.feature_config_from_env() == before
    with features._job_feature_env(None):
        assert features.feature_config_from_env() == before
    features.feature_config_from_env.cache_clear()


def test_prefetched_unit_rows_overlaps_next_scan_while_preserving_order(scorer):
    import threading

    second_started = threading.Event()
    release_second = threading.Event()

    def fake_fetch(_db, file_types, _max_id):
        ft = file_types[0]
        if ft == "t2":
            second_started.set()
            assert release_second.wait(timeout=5)
        return [(ft,)]

    scorer["_fetch_route_rows"] = fake_fetch
    units = [(("t1",), ("r1",)), (("t2",), ("r2",)), (("t3",), ("r3",))]
    seen = []
    for index, fts, routes, rows in scorer["_iter_prefetched_unit_rows"](units, "db", 0, ahead=2):
        seen.append((index, fts, routes, rows))
        if index == 0:
            # While unit 0 is being scored, unit 1 must already be fetching in the background.
            assert second_started.wait(timeout=5)
            release_second.set()
    assert seen == [
        (0, ("t1",), ("r1",), [("t1",)]),
        (1, ("t2",), ("r2",), [("t2",)]),
        (2, ("t3",), ("r3",), [("t3",)]),
    ]
