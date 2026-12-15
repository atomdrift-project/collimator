"""Archive pooling must agree across experiments, training, and routing."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import azoth_calibrate_ensemble as calibrate  # noqa: E402
import azoth_score_deployed as baseline  # noqa: E402
import azoth_specialist_suite as suite  # noqa: E402
import route_sample_counts as counts  # noqa: E402


def _discover_in_threads(monkeypatch):
    """Discovery's processes as threads, so the stubs patched here are the ones it calls."""
    import concurrent.futures  # noqa: PLC0415

    monkeypatch.setattr(suite, "_discovery_pool",
                        lambda workers, _level: concurrent.futures.ThreadPoolExecutor(max_workers=workers))
from collimator import data, features  # noqa: E402
from collimator.demo import create_demo_db  # noqa: E402
from collimator.experiment import _route_file_types, sample_partitioned_reports  # noqa: E402
from collimator.filegroups import FILE_GROUPS  # noqa: E402


def test_archive_training_and_deployment_cover_the_same_containers(monkeypatch):
    members = set(_route_file_types("filegroups/archives"))
    assert {"zip", "tar", "tar.gz", "7z", "jar", "whl", "deb", "rpm"} <= members
    assert not members.intersection(suite.RAW_COMPRESSED_FILETYPES)
    # MSI is OLE2 storage, but filefacts groups it with the archives.
    assert "msi" in members
    assert not {"ooxml", "ole_doc", "docx"}.intersection(members)
    assert set(suite.DEPLOYMENT_GROUPS["archives"]) == set(data.expand_filetype_aliases(tuple(members)))

    monkeypatch.setattr(suite, "_count_rows", lambda _db, *, file_types, **_kw: {
        "bad": 100, "good": 100, "total": 200,
    } if "zip" in file_types else {"bad": 0, "good": 0, "total": 0})
    monkeypatch.setattr(suite, "_eligible_filetypes", lambda *_args, **_kwargs: [])
    _discover_in_threads(monkeypatch)
    targets = suite._targets(SimpleNamespace(
        db="unused", max_id=0, min_bad=10, min_good=10, only=["archives"],
    ))
    assert len(targets) == 1
    assert targets[0]["kind"] == "filegroup"
    assert targets[0]["name"] == "archives"

    mapping = calibrate._filetype_to_group()
    for file_type in members:
        assert mapping[data.route_filetype(file_type)] == "archives"
    assert mapping["docx"] == "documents"
    assert all(mapping.get(ft) != "archives" for ft in suite.RAW_COMPRESSED_FILETYPES)


@pytest.mark.parametrize("old_bundle", [False, True])
def test_archive_counts_work_before_bundle_contains_group(tmp_path, old_bundle):
    if old_bundle:
        (tmp_path / "config.json").write_text(json.dumps({"filetype_to_group": {"zip": "other"}}))
    assert counts._filetypes_for_route("filegroups/archives", tmp_path) == list(
        data.expand_filetype_aliases(FILE_GROUPS["archives"])
    )


def test_archive_pool_includes_legacy_rows_and_excludes_wrappers(tmp_path):
    db_path = tmp_path / "archives.db"
    create_demo_db(db_path, n_benign=40, n_malware=40, seed=7)
    labels = ("zip", "tar.gz", "pkg", "pythonsdist", "ociimage", "gz", "xz", "pe")
    with sqlite3.connect(db_path) as conn:
        ids = [row[0] for row in conn.execute("SELECT id FROM samples ORDER BY id")]
        conn.executemany("UPDATE samples SET file_type=? WHERE id=?", [
            (labels[i % len(labels)], rid) for i, rid in enumerate(ids)
        ])
        archive_rows = list(conn.execute(
            "SELECT id, lower(hex(sha256)) FROM samples "
            "WHERE file_type IN ('zip','tar.gz','pkg','pythonsdist','ociimage')"
        ))
        # Screens use train+dev; the locked test partition stays reserved.
        expected = {rid for rid, sha in archive_rows if data.partition_of(sha) != "test"}
    sampled = sample_partitioned_reports(
        db_path, train_samples=0, route_file_types=_route_file_types("filegroups/archives"),
    )
    actual = {row.row_id for row in sampled.train_samples + sampled.test_samples}
    assert actual == expected
    coverage = counts._filetypes_for_route("filegroups/archives", tmp_path / "absent-bundle")
    totals = counts._count_labeled(str(db_path), coverage)
    assert totals["malware"] + totals["benign"] == len(archive_rows)


def test_tar_screen_and_deployed_baseline_share_runtime_coverage(tmp_path, monkeypatch):
    db_path = tmp_path / "tar.db"
    create_demo_db(db_path, n_benign=40, n_malware=40, seed=7)
    route = "filetypes/tar"
    archive_types = {"tar", "tgz", "tar.gz", "tar.bz2", "tar.xz", "tar.zst"}
    stored_types = sorted(archive_types | {"gz", "xz", "python_sdist", "zip"})
    with sqlite3.connect(db_path) as conn:
        ids = [row[0] for row in conn.execute("SELECT id FROM samples ORDER BY id")]
        conn.executemany("UPDATE samples SET file_type=? WHERE id=?", [
            (stored_types[i % len(stored_types)], rid) for i, rid in enumerate(ids)
        ])
        rows = [(rid, sha) for rid, sha, kind in conn.execute(
            "SELECT id, lower(hex(sha256)), file_type FROM samples"
        ) if kind in archive_types]
    sampled = sample_partitioned_reports(db_path, train_samples=0, route_file_types=_route_file_types(route))
    assert {row.row_id for row in sampled.train_samples + sampled.test_samples} == {
        rid for rid, sha in rows if data.partition_of(sha) != "test"
    }
    scope = baseline._file_types_for_route(route, tmp_path, tmp_path)
    assert set(scope) == set(counts._filetypes_for_route(route, tmp_path)) == archive_types
    expected_test = {rid for rid, sha in rows if data.partition_of(sha) == "test"}
    assert set(baseline._test_partition_row_ids(str(db_path), scope)) == expected_test

    route_dir = tmp_path / route
    route_dir.mkdir(parents=True)
    (route_dir / "model.onnx").write_bytes(b"mock TAR model")
    features.FeatureSpec().save(route_dir / "feature_spec.json")
    extracted = []

    def predict(*, route_dir, db_path, row_ids, workers):
        extracted.append(set(row_ids))
        return np.full(len(row_ids), 0.5, dtype=np.float32)

    monkeypatch.setattr(baseline, "_extract_and_predict", predict)
    argv = ["azoth_score_deployed", "--db", str(db_path), "--route", route,
            "--deploy-root", str(tmp_path), "--cache-root", str(tmp_path / "scores"),
            "--output", str(tmp_path / "baseline.json")]
    monkeypatch.setattr(sys, "argv", argv + ["--file-type", "tar"])
    assert baseline.main() == 0
    monkeypatch.setattr(sys, "argv", argv)
    assert baseline.main() == 0
    assert extracted[0] < expected_test
    assert extracted[1:] == [expected_test]


def test_registered_filegroup_has_the_same_screen_train_and_baseline_scope(tmp_path, monkeypatch):
    route = "filegroups/archive_recovery"
    registry = tmp_path / "scoped-filegroups.json"
    registry.write_text(json.dumps({"tar": [route], "zip": [route]}))
    monkeypatch.setenv("AZOTH_SCOPED_FILEGROUP_ROUTES", str(registry))
    expected = set(data.expand_route_filetypes(("tar", "zip")))

    def count(_db, *, file_types, **_options):
        if set(file_types) == expected:
            return {"bad": 110, "good": 120, "total": 230}
        return {"bad": 0, "good": 0, "total": 0}

    monkeypatch.setattr(suite, "_count_rows", count)
    monkeypatch.setattr(suite, "_eligible_filetypes", lambda *_args, **_kwargs: [])
    _discover_in_threads(monkeypatch)
    targets = suite._targets(SimpleNamespace(db="unused", max_id=0, min_bad=50, min_good=50,
                                             only=["archive_recovery"]))
    assert [target["name"] for target in targets] == ["archive_recovery"]
    assert set(targets[0]["file_types"]) == expected
    assert set(_route_file_types(route)) == expected
    assert set(counts._filetypes_for_route(route, tmp_path)) == expected
    assert set(baseline._file_types_for_route(route, tmp_path, tmp_path)) == expected
    monkeypatch.delenv("AZOTH_SCOPED_FILEGROUP_ROUTES")
    with pytest.raises(ValueError, match="unknown experiment filegroup"):
        _route_file_types(route)
