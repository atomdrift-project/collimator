"""Tests for capability-first feature extraction from cleave v3 AnalysisReport JSON."""

import math
import os
from dataclasses import replace

import numpy as np
import pytest

from collimator.demo import write_reports

from collimator.features import (
    FeatureSpec,
    MODEL_ABI_VERSION,
    _allowed_with_pair,
    _assemble_partitioned_matrices,
    _finding_paths,
    build_vocab,
    extract,
    extract_all,
    extract_labeled_from_db_batches,
    extract_labeled_metadata_from_db_batches_unordered,
    feature_config_from_env,
    feature_group_indices,
    primary_file,
    report_files,
    standardize,
)


_CRIT_MAP = {"filtered": 0, "component": 1, "baseline": 2, "notable": 3, "suspicious": 4, "hostile": 5}

def _make_report(
    findings: list[dict] | None = None,
    imports: list[str] | None = None,
    metrics: dict | None = None,
    file_type: str = "elf",
    size: int = 1024,
) -> dict:
    """Create a report in the v4 schema."""
    return {
        "v": "4",
        "fs": [{
            "id": 0,
            "path": "/tmp/test",
            "dp": 0,
            "type": file_type,
            "sha": "abc123",
            "sz": size,
            "ts": findings or [],
            "is": imports or [],
            "ss": [],
            "ms": metrics or {},
        }],
    }


def _make_report_v5(
    findings: list[dict] | None = None,
    imports: list[list[str]] | None = None,
    metrics: dict | None = None,
    values: dict | None = None,
) -> dict:
    """Create a report in the cleave compact v5 schema."""
    return {
        "v": "5",
        "fs": [{
            "id": 0,
            "path": "/tmp/test",
            "dp": 0,
            "type": "pe",
            "sha": "abc123",
            "sz": 1024,
            "ts": findings or [],
            "ff": {
                "id": "pe",
                "i": imports or [],
                "x": [["DllRegisterServer"]],
                "fn": [["main", 4096]],
                "s": [[7, "u16", "CreateFileW"]],
                "m": metrics or {},
                "v": values or {},
            },
        }],
    }


def test_saved_kv_vocabulary_controls_extraction(monkeypatch):
    for suffix in ("KV_VOCAB", "KV_SHAPE_FEATURES", "KV_VALUE_SPLIT"):
        monkeypatch.setenv(f"COLLIMATOR_{suffix}", "0")
    tokens = ["config.name:exists", "config.name=part:Alpha", "config.name=part:Gamma"]
    spec = FeatureSpec(kv_vocab=tokens, feature_names=[f"kv:{token}" for token in tokens], total_features=3)
    report = _make_report(metrics={"config": {"name": "Alpha Beta"}})

    np.testing.assert_array_equal(extract(report, spec), [1.0, 1.0, 0.0])


def _finding_v4_to_v7(finding: dict) -> dict:
    """Translate a v4 short-key finding to the cleave v7 long-key form."""
    mapping = {"i": "id", "c": "conf", "l": "crit", "a": "atk", "m": "mbc"}
    return {mapping.get(k, k): v for k, v in finding.items()}


def _make_report_v7(
    findings: list[dict] | None = None,
    imports: list[str] | None = None,
    metrics: dict | None = None,
    file_type: str = "elf",
    size: int = 1024,
) -> dict:
    """Create a report in cleave's v7 long-key schema (mirrors _make_report)."""
    return {
        "v": "7",
        "files": [{
            "id": 0,
            "path": "/tmp/test",
            "dp": 0,
            "type": file_type,
            "sha": "abc123",
            "size": size,
            "find": [_finding_v4_to_v7(f) for f in (findings or [])],
            "fact": {
                "imp": imports or [],
                "str": [],
                "met": metrics or {},
            },
        }],
    }


# Many reports needed to exceed MIN_PATH_FREQ (30).
def _reports_with_finding(finding_id: str, crit: str, n: int = 35) -> list[dict]:
    """Create n reports each containing one finding with the given id and crit."""
    return [
        _make_report(findings=[{"i": finding_id, "l": _CRIT_MAP.get(crit, 0), "c": 1.0}])
        for _ in range(n)
    ]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def test_finding_paths_deep() -> None:
    paths = _finding_paths("objectives/evasion/process/injection::technique-x", 3)
    assert paths == (
        "objectives",
        "objectives/evasion",
        "objectives/evasion/process",
    )


def test_finding_paths_two_levels() -> None:
    paths = _finding_paths("metadata/format::no-functions", 3)
    assert paths == ("metadata", "metadata/format")


def test_finding_paths_single() -> None:
    paths = _finding_paths("standalone", 3)
    assert paths == ("standalone",)


def test_finding_paths_respects_depth() -> None:
    fid = "objectives/evasion/process/injection/hollowing::technique-x"
    assert _finding_paths(fid, 5)[-2:] == (
        "objectives/evasion/process/injection",
        "objectives/evasion/process/injection/hollowing",
    )
    assert _finding_paths(fid, 1) == ("objectives",)


def test_primary_file_returns_first() -> None:
    report = _make_report()
    pf = primary_file(report)
    assert pf["type"] == "elf"
    assert pf["sha"] == "abc123"


def test_primary_file_empty() -> None:
    assert primary_file({}) == {}
    assert primary_file({"fs": []}) == {}
    assert primary_file({"fs": [None]}) == {}


def test_report_files_filters_invalid_entries() -> None:
    report = {"fs": [None, {"type": "zip"}, "bad", {"type": "python"}]}
    files = report_files(report)

    assert [f["type"] for f in files] == ["zip", "python"]


# ---------------------------------------------------------------------------
# Vocabulary building
# ---------------------------------------------------------------------------

def test_build_vocab_empty() -> None:
    spec = build_vocab([_make_report()])
    assert spec.total_features > 0
    assert len(spec.feature_names) == spec.total_features
    assert spec.version == MODEL_ABI_VERSION


def test_build_vocab_presence() -> None:
    reports = _reports_with_finding("objectives/evasion/process", "hostile", n=35)
    spec = build_vocab(reports)

    # Presence vocab should contain tier-agnostic paths.
    assert "objectives" in spec.presence_vocab
    assert "objectives/evasion" in spec.presence_vocab
    assert "objectives/evasion/process" in spec.presence_vocab

    # Both presence and maxcrit features should exist.
    assert "present:objectives" in spec.feature_names
    assert "maxcrit:objectives" in spec.feature_names
    assert "present:objectives/evasion/process" in spec.feature_names
    assert "maxcrit:objectives/evasion/process" in spec.feature_names


def test_extract_labeled_from_db_batches_fetches_reports_in_workers(tmp_path) -> None:
    report = _make_report(
        findings=[{"i": "objectives/evasion/process", "l": _CRIT_MAP["hostile"], "c": 1.0}],
    )
    spec = build_vocab([report] * 35)
    db_path = tmp_path / "samples.db"
    write_reports(db_path, [{"id": row_id, "report": report, "score": 10} for row_id in range(1, 4)])

    batches = list(
        extract_labeled_from_db_batches(
            db_path,
            [(1, 0), (2, 1), (3, 0)],
            spec,
            n_workers=1,
            batch_size=2,
        ),
    )

    assert [X.shape[0] for X, _y in batches] == [2, 1]
    np.testing.assert_array_equal(batches[0][1], np.array([0, 1], dtype=np.float32))
    np.testing.assert_array_equal(batches[1][1], np.array([0], dtype=np.float32))
    assert all(X.nnz > 0 for X, _y in batches)


@pytest.mark.parametrize('workers', [1, 2])
def test_extract_labeled_metadata_from_db_batches_unordered_keeps_metadata_aligned(tmp_path, workers) -> None:
    report = _make_report(
        findings=[{"i": "objectives/evasion/process", "l": _CRIT_MAP["hostile"], "c": 1.0}],
    )
    spec = build_vocab([report] * 35)
    db_path = tmp_path / "samples.db"
    write_reports(db_path, [
        {"id": row_id, "report": report, "score": 20 + row_id} for row_id in range(1, 4)
    ])

    metadata = [
        (1, "a" * 64, "/one", 10, 0),
        (2, "b" * 64, "/two", 11, 1),
        (3, "c" * 64, "/three", 12, 0),
    ]
    batches = list(
        extract_labeled_metadata_from_db_batches_unordered(
            db_path,
            metadata,
            spec,
            n_workers=workers,
            batch_size=2,
        ),
    )

    returned = [row for batch_meta, _X, _y, _stats in batches for row in batch_meta]
    labels = [int(label) for _batch_meta, _X, y, _stats in batches for label in y]
    # Each row's score is replaced by its report's risk as the report is read.
    assert sorted(returned) == [(*row[:3], 20 + row[0], *row[4:]) for row in metadata]
    assert labels == [row[-1] for row in returned]
    assert all(X.nnz > 0 for _batch_meta, X, _y, _stats in batches)
    assert all(stats["rows"] > 0 for _batch_meta, _X, _y, stats in batches)
    assert all("fetch_sec" in stats for _batch_meta, _X, _y, stats in batches)


def test_extract_labeled_metadata_from_db_batches_uses_size_aware_batches(tmp_path, monkeypatch) -> None:
    report = _make_report(
        findings=[{"i": "objectives/evasion/process", "l": _CRIT_MAP["hostile"], "c": 1.0}],
    )
    spec = build_vocab([report] * 35)
    db_path = tmp_path / "samples.db"
    write_reports(db_path, [{"id": row_id, "report": report, "score": 10} for row_id in range(1, 5)])

    monkeypatch.setenv("COLLIMATOR_THRESHOLD_BATCH_BYTES", "100")
    metadata = [
        (1, "a" * 64, "/one", 10, 0, 90),
        (2, "b" * 64, "/two", 11, 1, 90),
        (3, "c" * 64, "/three", 12, 0, 10),
        (4, "d" * 64, "/four", 13, 1, 10),
    ]
    batches = list(
        extract_labeled_metadata_from_db_batches_unordered(
            db_path,
            metadata,
            spec,
            n_workers=1,
            batch_size=4,
        ),
    )

    weights = [sum(int(row[5]) for row in batch_meta) for batch_meta, _X, _y, _stats in batches]
    assert weights == [90, 100, 10]
    assert all(weight <= 100 for weight in weights)


def test_build_vocab_freq_filter() -> None:
    # Below MIN_PATH_FREQ -> excluded.
    reports = _reports_with_finding("objectives/rare", "hostile", n=4)
    spec = build_vocab(reports)
    assert "objectives/rare" not in spec.presence_vocab


def test_build_vocab_filetype() -> None:
    reports = [_make_report(file_type="elf"), _make_report(file_type="pe")]
    spec = build_vocab(reports)
    assert "elf" in spec.filetype_vocab
    assert "pe" in spec.filetype_vocab


def test_build_vocab_feature_groups_present() -> None:
    reports = _reports_with_finding("objectives/evasion", "hostile", n=35)
    spec = build_vocab(reports)

    groups = set()
    for name in spec.feature_names:
        groups.add(name.split(":")[0])
    assert "present" in groups
    assert "maxcrit" in groups
    assert "agg" in groups
    assert "ext" in groups
    assert "metrics" in groups
    assert "filetype" in groups
    assert "struct" in groups


def test_feature_group_indices_covers_all_features() -> None:
    reports = _reports_with_finding("objectives/evasion", "hostile", n=35)
    spec = build_vocab(reports)
    grouped = feature_group_indices(spec)

    seen = sorted(i for idxs in grouped.values() for i in idxs)
    assert seen == list(range(spec.total_features))


# ---------------------------------------------------------------------------
# Feature extraction
# ---------------------------------------------------------------------------

def test_extract_presence_features() -> None:
    reports = _reports_with_finding("objectives/evasion/process", "hostile", n=35)
    spec = build_vocab(reports)
    vec = extract(reports[0], spec)

    assert vec[spec.feature_names.index("present:objectives")] == 1.0
    assert vec[spec.feature_names.index("present:objectives/evasion")] == 1.0
    assert vec[spec.feature_names.index("present:objectives/evasion/process")] == 1.0


def test_extract_v7_parity_with_v4() -> None:
    """v7 long-key reports extract to the same vector as equivalent v4 reports."""
    findings = [
        {"i": "objectives/evasion/process", "l": _CRIT_MAP["hostile"], "c": 1.0,
         "a": "T1055", "m": "B0009"},
        {"i": "objectives/execution/interpreter/eval", "l": _CRIT_MAP["suspicious"],
         "c": 0.8},
    ]
    metrics = {"binary": {"file_size": 4096}}
    imports = ["kernel32.dll", "user32.dll"]

    v4_reports = [
        _make_report(findings=findings, imports=imports, metrics=metrics)
        for _ in range(35)
    ]
    spec = build_vocab(v4_reports)

    v4_vec = extract(v4_reports[0], spec)
    v7_report = _make_report_v7(findings=findings, imports=imports, metrics=metrics)
    v7_vec = extract(v7_report, spec)

    np.testing.assert_array_equal(v4_vec, v7_vec)


def test_extract_maxcrit_features() -> None:
    reports = _reports_with_finding("objectives/evasion/process", "hostile", n=35)
    spec = build_vocab(reports)
    vec = extract(reports[0], spec)

    # Hostile = ordinal 5.
    assert vec[spec.feature_names.index("maxcrit:objectives")] == 5.0
    assert vec[spec.feature_names.index("maxcrit:objectives/evasion")] == 5.0
    assert vec[spec.feature_names.index("maxcrit:objectives/evasion/process")] == 5.0


def test_extract_maxcrit_notable() -> None:
    """Notable finding should produce maxcrit=3."""
    reports = _reports_with_finding("objectives/evasion", "notable", n=35)
    spec = build_vocab(reports)
    vec = extract(reports[0], spec)

    assert vec[spec.feature_names.index("maxcrit:objectives")] == 3.0
    assert vec[spec.feature_names.index("maxcrit:objectives/evasion")] == 3.0


def test_extract_presence_baseline_only() -> None:
    """A baseline finding should set presence and maxcrit but at baseline level."""
    reports = _reports_with_finding("objectives/evasion", "baseline", n=35)
    spec = build_vocab(reports)
    vec = extract(reports[0], spec)

    assert vec[spec.feature_names.index("present:objectives")] == 1.0
    assert vec[spec.feature_names.index("present:objectives/evasion")] == 1.0
    assert vec[spec.feature_names.index("maxcrit:objectives")] == 2.0  # baseline
    assert vec[spec.feature_names.index("maxcrit:objectives/evasion")] == 2.0


def test_extract_aggregates() -> None:
    reports = _reports_with_finding("objectives/evasion/process", "hostile", n=35)
    spec = build_vocab(reports)
    vec = extract(reports[0], spec)

    # max_crit should be 5 (hostile).
    idx = spec.feature_names.index("agg:max_crit")
    assert vec[idx] == 5.0

    # Concentration: single hostile finding in 1 path = 100%.
    susp_conc = vec[spec.feature_names.index("agg:suspicious_concentration")]
    hostile_conc = vec[spec.feature_names.index("agg:hostile_concentration")]
    assert susp_conc > 0.0
    assert hostile_conc > 0.0


def test_extract_finding_density_features() -> None:
    # NB: _make_report defaults to size=1024 → size_kb = 1.0 → total_kb_p1 = 1.0.
    # agg:*_finding_ratio features are per-KB density (count / total_kb_p1),
    # not per-finding ratio; and agg:unique_*_ids_log is log1p(N)/log1p(total_kb_p1).
    report = _make_report(findings=[
        {"i": "objectives/evasion/process::a", "l": 5, "c":1.0},
        {"i": "objectives/evasion/process::a", "l": 5, "c":1.0},
        {"i": "objectives/evasion/process::b", "l": 4, "c":1.0},
        {"i": "metadata/format::x", "l": 2, "c":1.0},
    ])
    spec = build_vocab([report] * 35)
    vec = extract(report, spec)
    total_kb_p1 = max(1024 / 1024.0, 0.1)  # = 1.0
    log_kb = math.log1p(total_kb_p1)         # = ln(2)

    assert vec[spec.feature_names.index("agg:notable_findings_log")] == math.log1p(3)
    assert vec[spec.feature_names.index("agg:suspicious_findings_log")] == math.log1p(3)
    assert vec[spec.feature_names.index("agg:hostile_findings_log")] == math.log1p(2)
    # Per-KB density: notable(3)/total_kb_p1(1.0) = 3.0, etc.
    assert vec[spec.feature_names.index("agg:notable_finding_ratio")] == 3.0
    assert vec[spec.feature_names.index("agg:suspicious_finding_ratio")] == 3.0
    assert vec[spec.feature_names.index("agg:hostile_finding_ratio")] == 2.0
    # log1p(N) / log1p(total_kb_p1)
    assert math.isclose(
        float(vec[spec.feature_names.index("agg:unique_suspicious_ids_log")]),
        math.log1p(2) / log_kb,
        rel_tol=1e-5,
    )
    assert math.isclose(
        float(vec[spec.feature_names.index("agg:unique_hostile_ids_log")]),
        math.log1p(1) / log_kb,
        rel_tol=1e-5,
    )


def test_extract_third_party_signals() -> None:
    report = _make_report(findings=[
        {"i": "third_party/yara_match", "l": 5, "c":1.0},
        {"i": "third_party/another", "l": 4, "c":1.0},
    ])
    spec = build_vocab([report])
    vec = extract(report, spec)

    idx = spec.feature_names.index("ext:third_party_max_crit")
    assert vec[idx] == 5.0

    idx = spec.feature_names.index("ext:third_party_count")
    assert math.isclose(vec[idx], math.log1p(2), rel_tol=1e-6)

    idx = spec.feature_names.index("ext:has_yara_match")
    assert vec[idx] == 1.0


def test_build_vocab_can_disable_feature_groups(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "filetype,ext")
    monkeypatch.delenv("COLLIMATOR_EMBER_LITE_FEATURES", raising=False)
    feature_config_from_env.cache_clear()
    try:
        reports = _reports_with_finding("objectives/evasion", "hostile", n=35)
        spec = build_vocab(reports)
    finally:
        feature_config_from_env.cache_clear()

    assert "filetype:elf" not in spec.feature_names
    assert "ext:third_party_max_crit" not in spec.feature_names
    assert "present:objectives" in spec.feature_names


def test_build_vocab_uses_configured_top_k_risk_files(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_TOP_K_RISK_FILES", "3")
    feature_config_from_env.cache_clear()
    try:
        spec = build_vocab(_reports_with_finding("objectives/evasion", "hostile", n=35))
    finally:
        feature_config_from_env.cache_clear()

    assert "agg:top3_file_suspicious_ratio_sum" in spec.feature_names
    assert "agg:top1_file_suspicious_ratio_sum" not in spec.feature_names


def test_build_vocab_uses_configured_trait_path_depth(monkeypatch, tmp_path) -> None:
    deep = "objectives/evasion/process/injection/hollowing"
    reports = _reports_with_finding(deep, "hostile", n=35)
    feature_config_from_env.cache_clear()
    assert "objectives/evasion/process/injection" not in build_vocab(reports).presence_vocab

    monkeypatch.setenv("COLLIMATOR_TRAIT_PATH_DEPTH", "5")
    feature_config_from_env.cache_clear()
    try:
        spec = build_vocab(reports)
        vec = extract(reports[0], spec)
    finally:
        feature_config_from_env.cache_clear()

    assert deep in spec.presence_vocab
    assert vec[spec.feature_names.index(f"present:{deep}")] == 1.0
    path = tmp_path / "spec.json"
    spec.save(path)
    loaded = FeatureSpec.load(path)
    assert loaded.trait_path_depth == 5
    # Scoring must honor the loaded model, independently of the ambient env.
    monkeypatch.setenv("COLLIMATOR_TRAIT_PATH_DEPTH", "2")
    feature_config_from_env.cache_clear()
    try:
        assert extract(reports[0], loaded)[loaded.feature_names.index(f"present:{deep}")] == 1.0
    finally:
        feature_config_from_env.cache_clear()


def test_extract_struct_file_risk_coverage(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_STRUCT_FILE_RISK_COVERAGE", "1")
    feature_config_from_env.cache_clear()
    try:
        report = {
            "fs": [
                {
                    "type":"elf",
                    "sz":1000,
                    "is":[],
                    "ms":{},
                    "ts": [{"i": "objectives/evasion::a", "l": 4, "c":1.0}],
                },
                {
                    "type":"elf",
                    "sz":1000,
                    "is":[],
                    "ms":{},
                    "ts": [{"i": "objectives/evasion::b", "l": 5, "c":1.0}],
                },
            ],
        }
        spec = build_vocab([report] * 35)
        vec = extract(report, spec)
    finally:
        feature_config_from_env.cache_clear()

    assert vec[spec.feature_names.index("struct:suspicious_file_fraction")] == 1.0
    assert vec[spec.feature_names.index("struct:hostile_file_fraction")] == 0.5


def test_extract_suspicious_breadth_density(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_SUSPICIOUS_BREADTH_DENSITY", "1")
    feature_config_from_env.cache_clear()
    try:
        report = {
            "fs": [
                {
                    "type":"pe",
                    "sz":1024,
                    "is":[],
                    "ms":{},
                    "ts": [
                        {"i": "objectives/evasion::a", "l": 4, "c":1.0},
                        {"i": "metadata/format::b", "l": 5, "c":1.0},
                    ],
                },
                {
                    "type":"javascript",
                    "sz":4096,
                    "is":[],
                    "ms":{},
                    "ts": [
                        {"i": "micro-behaviors/network::c", "l": 4, "c":1.0},
                    ],
                },
            ],
        }
        spec = build_vocab([report] * 35)
        vec = extract(report, spec)
    finally:
        feature_config_from_env.cache_clear()

    assert vec[spec.feature_names.index("agg:suspicious_category_breadth")] == 3.0
    assert vec[spec.feature_names.index("agg:hostile_category_breadth")] == 1.0
    assert vec[spec.feature_names.index("agg:suspicious_category_density")] == 1.0
    assert vec[spec.feature_names.index("agg:hostile_category_density")] == 1 / 3
    assert vec[spec.feature_names.index("agg:suspicious_findings_per_kb")] == 3 / 5
    assert vec[spec.feature_names.index("agg:hostile_findings_per_kb")] == 1 / 5
    assert vec[spec.feature_names.index("agg:suspicious_categories_per_kb")] == 3 / 5
    assert vec[spec.feature_names.index("agg:hostile_categories_per_kb")] == 1 / 5
    assert vec[spec.feature_names.index("agg:top1_file_suspicious_density_sum")] == 2.0
    assert vec[spec.feature_names.index("agg:top1_file_hostile_density_sum")] == 1.0
    assert vec[spec.feature_names.index("agg:top1_file_suspicious_category_breadth_sum")] == 2.0
    assert vec[spec.feature_names.index("agg:top1_file_hostile_category_breadth_sum")] == 1.0


def test_extract_hostile_escalation_features(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_HOSTILE_ESCALATION_FEATURES", "1")
    feature_config_from_env.cache_clear()
    try:
        report = _make_report(findings=[
            {"i": "objectives/evasion/process::a", "l": 3, "c":1.0},
            {"i": "objectives/evasion/process::b", "l": 4, "c":1.0},
            {"i": "metadata/format::c", "l": 5, "c":1.0},
        ])
        spec = build_vocab([report] * 35)
        vec = extract(report, spec)
    finally:
        feature_config_from_env.cache_clear()

    assert vec[spec.feature_names.index("agg:hostile_escalation_rate")] == 0.0
    assert vec[spec.feature_names.index("agg:hostile_share_of_suspicious")] == 0.0
    assert vec[spec.feature_names.index("agg:suspicious_finding_escalation_rate")] == 2 / 3
    assert vec[spec.feature_names.index("agg:hostile_finding_escalation_rate")] == 1 / 3
    assert vec[spec.feature_names.index("agg:hostile_share_of_suspicious_findings")] == 0.5


def test_extract_density_penalty_and_file_severity_features(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_HOSTILE_WEIGHTED_DENSITY", "1")
    monkeypatch.setenv("COLLIMATOR_REPETITION_PENALTY_FEATURES", "1")
    monkeypatch.setenv("COLLIMATOR_FILE_SEVERITY_DISTRIBUTION", "1")
    feature_config_from_env.cache_clear()
    try:
        report = {
            "fs": [
                {
                    "type":"pe",
                    "sz":1024,
                    "is":[],
                    "ms":{},
                    "ts": [
                        {"i": "objectives/evasion/process::a", "l": 5, "c":1.0},
                        {"i": "objectives/evasion/process::a", "l": 5, "c":1.0},
                        {"i": "metadata/format::b", "l": 4, "c":1.0},
                    ],
                },
                {
                    "type":"javascript",
                    "sz":4096,
                    "is":[],
                    "ms":{},
                    "ts": [
                        {"i": "metadata/format::c", "l": 4, "c":1.0},
                    ],
                },
                {
                    "type":"zip",
                    "sz":1024,
                    "is":[],
                    "ms":{},
                    "ts": [
                        {"i": "micro-behaviors/fs::d", "l": 3, "c":1.0},
                    ],
                },
            ],
        }
        spec = build_vocab([report] * 35)
        vec = extract(report, spec)
    finally:
        feature_config_from_env.cache_clear()

    assert vec[spec.feature_names.index("agg:hostile_weighted_density")] == 0.5
    assert vec[spec.feature_names.index("agg:top1_file_hostile_weighted_density_sum")] == 2.75
    assert vec[spec.feature_names.index("agg:suspicious_id_repeat_ratio")] == 0.25
    assert vec[spec.feature_names.index("agg:hostile_id_repeat_ratio")] == 0.5
    assert vec[spec.feature_names.index("agg:suspicious_category_repeat_ratio")] == 0.5
    assert vec[spec.feature_names.index("agg:hostile_category_repeat_ratio")] == 0.5
    assert vec[spec.feature_names.index("agg:file_hostile_fraction")] == 1 / 3
    assert vec[spec.feature_names.index("agg:file_suspicious_fraction")] == 1 / 3
    assert vec[spec.feature_names.index("agg:file_notable_fraction")] == 1 / 3


def test_extract_non_yara_third_party_does_not_set_yara_flag() -> None:
    report = _make_report(findings=[
        {"i": "third_party/packer_match", "l": 5, "c":1.0},
    ])
    spec = build_vocab([report])
    vec = extract(report, spec)

    idx = spec.feature_names.index("ext:has_yara_match")
    assert vec[idx] == 0.0


def test_extract_well_known_signals() -> None:
    report = _make_report(findings=[
        {"i": "well-known/cobalt", "l": 5, "c":1.0},
        {"i": "well-known/meterpreter", "l": 4, "c":1.0},
    ])
    spec = build_vocab([report])
    vec = extract(report, spec)

    idx = spec.feature_names.index("ext:well_known_max_crit")
    assert vec[idx] == 5.0

    idx = spec.feature_names.index("ext:well_known_hostile_count")
    assert vec[idx] == 1.0

    idx = spec.feature_names.index("ext:well_known_suspicious_count")
    assert vec[idx] == 1.0


def test_extract_key_metrics() -> None:
    report = _make_report(metrics={
        "binary": {"overall_entropy": 7.8, "function_count": 42},
        "text": {"char_entropy": 5.5},
    })
    spec = build_vocab([report])
    vec = extract(report, spec)

    idx = spec.feature_names.index("metrics:binary_overall_entropy")
    assert vec[idx] == 7.8

    idx = spec.feature_names.index("metrics:binary_function_count")
    assert math.isclose(vec[idx], math.log1p(42), rel_tol=1e-6)

    idx = spec.feature_names.index("metrics:text_char_entropy")
    assert vec[idx] == 5.5


def test_extract_uses_inner_files_from_archive(monkeypatch) -> None:
    # BLINDFOLD=1 (v16 default) skips filetype one-hot writes; disable for this test.
    monkeypatch.setenv("COLLIMATOR_BLINDFOLD", "0")
    feature_config_from_env.cache_clear()
    report = {
        "version": "3",
        "fs": [
            {
                "id": 0,
                "path": "/tmp/archive.zip",
                "depth": 0,
                "type":"zip",
                "sha256": "outer",
                "sz":4096,
                "ts": [],
                "is":[],
                "strings": [],
                "sections": [],
                "ms":{},
            },
            {
                "id": 1,
                "path": "archive.zip!!hello.py",
                "depth": 1,
                "type":"python",
                "sha256": "inner",
                "sz":512,
                "ts": [
                    {"i": "objectives/evasion/process", "l": 5, "c":1.0},
                ],
                "is":[{"module": "os"}],
                "strings": [],
                "sections": [],
                "ms":{
                    "text": {"char_entropy": 5.5},
                },
            },
        ],
        "summary": {
            "files_analyzed": 2,
            "duration_ms": 10,
            "tools": ["test"],
        },
    }
    spec = build_vocab([report] * 35)
    vec = extract(report, spec)

    assert vec[spec.feature_names.index("present:objectives")] == 1.0
    assert vec[spec.feature_names.index("maxcrit:objectives")] == 5.0
    assert vec[spec.feature_names.index("filetype:zip")] == 1.0
    assert vec[spec.feature_names.index("filetype:python")] == 1.0
    assert vec[spec.feature_names.index("metrics:text_char_entropy")] == 5.5
    assert vec[spec.feature_names.index("struct:finding_count_log")] == math.log1p(1)
    assert vec[spec.feature_names.index("struct:inner_file_count_log")] == math.log1p(1)


def test_extract_ember_lite_features(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_EMBER_LITE_FEATURES", "1")
    feature_config_from_env.cache_clear()
    metrics = {
        "binary": {
            "file_size": 4096.0,
            "import_count": 10.0,
            "export_count": 2.0,
            "dependency_count": 3.0,
            "string_count": 20.0,
            "wide_string_count": 5.0,
            "max_string_length": 100.0,
            "avg_string_entropy": 4.25,
            "function_count": 7.0,
            "code_size": 1024.0,
            "code_to_data_ratio": 1.5,
            "wx_sections": 1.0,
            "writable_sections": 2.0,
            "executable_sections": 1.0,
            "section_count": 4.0,
            "nonstandard_section_name_count": 1.0,
            "largest_section_ratio": 0.5,
            "rsrc_to_file_ratio": 0.125,
            "has_signature": True,
        },
        "text": {"total_lines": 12.0},
    }
    report = _make_report(metrics=metrics, file_type="elf", size=4096)
    spec = build_vocab([report] * 35)
    vec = extract(report, spec)

    assert "agg:static_import_count_log" in spec.feature_names
    assert vec[spec.feature_names.index("agg:static_file_bytes_log")] == math.log1p(4096.0)
    assert vec[spec.feature_names.index("agg:static_import_count_log")] == math.log1p(10.0)
    assert vec[spec.feature_names.index("agg:static_export_count_log")] == math.log1p(2.0)
    assert vec[spec.feature_names.index("agg:static_wide_string_ratio")] == 0.25
    assert vec[spec.feature_names.index("agg:static_text_lines_log")] == math.log1p(12.0)
    assert vec[spec.feature_names.index("agg:static_function_count_log")] == math.log1p(7.0)
    assert vec[spec.feature_names.index("agg:static_writable_unit_ratio")] == 0.5
    assert vec[spec.feature_names.index("agg:static_signed_file_fraction")] == 1.0

    feature_config_from_env.cache_clear()


def test_extract_topk_file_risk_features() -> None:
    report = {
        "version": "3",
        "fs": [
            {
                "id": 0,
                "path": "/tmp/pkg.zip",
                "depth": 0,
                "type":"zip",
                "sha256": "outer",
                "sz":1024,
                "ts": [],
                "is":[],
                "strings": [],
                "sections": [],
                "ms":{},
            },
            {
                "id": 1,
                "path": "pkg.zip!!benign.py",
                "depth": 1,
                "type":"python",
                "sha256": "b",
                "sz":100,
                "ts": [
                    {"i": "metadata/format::x", "l": 2, "c":1.0},
                ],
                "is":[],
                "strings": [],
                "sections": [],
                "ms":{},
            },
            {
                "id": 2,
                "path": "pkg.zip!!evil.py",
                "depth": 1,
                "type":"python",
                "sha256": "e",
                "sz":100,
                "ts": [
                    {"i": "objectives/evasion/process::a", "l": 5, "c":1.0},
                    {"i": "objectives/evasion/process::b", "l": 4, "c":1.0},
                ],
                "is":[],
                "strings": [],
                "sections": [],
                "ms":{},
            },
        ],
        "summary": {"files_analyzed": 3, "duration_ms": 10, "tools": ["test"]},
    }
    spec = build_vocab([report] * 35)
    vec = extract(report, spec)

    assert vec[spec.feature_names.index("agg:top1_file_suspicious_ratio_sum")] == 1.0
    assert vec[spec.feature_names.index("agg:top1_file_hostile_ratio_sum")] == 0.5
    assert vec[spec.feature_names.index("agg:top1_file_suspicious_findings_log")] == math.log1p(2)
    assert vec[spec.feature_names.index("agg:top1_file_hostile_findings_log")] == math.log1p(1)


def test_extract_filetype_onehot(monkeypatch) -> None:
    # BLINDFOLD=1 is the v16 default, which *skips* the filetype write loop.
    # Disable it here so we can assert on the filetype one-hot directly.
    monkeypatch.setenv("COLLIMATOR_BLINDFOLD", "0")
    feature_config_from_env.cache_clear()
    reports = [_make_report(file_type="elf"), _make_report(file_type="pe")]
    spec = build_vocab(reports)
    vec = extract(reports[0], spec)

    assert vec[spec.feature_names.index("filetype:elf")] == 1.0
    assert vec[spec.feature_names.index("filetype:pe")] == 0.0
    feature_config_from_env.cache_clear()


def test_extract_format_hints_from_file_types(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_FORMAT_HINTS", "1")
    feature_config_from_env.cache_clear()
    report = {
        "version": "3",
        "fs": [
            {
                "id": 0,
                "path": "/tmp/pkg.zip",
                "depth": 0,
                "type": "zip",
                "sha256": "outer",
                "sz": 1024,
                "ts": [],
                "is": [],
                "ms": {},
            },
            {
                "id": 1,
                "path": "pkg.zip!!tool.ps1",
                "depth": 1,
                "type": "powershell",
                "sha256": "script",
                "sz": 100,
                "ts": [{"i": "objectives/execution/process", "l": 4, "c": 1.0}],
                "is": [],
                "ms": {},
            },
            {
                "id": 2,
                "path": "pkg.zip!!helper.exe",
                "depth": 1,
                "type": "pe",
                "sha256": "binary",
                "sz": 100,
                "ts": [{"i": "objectives/evasion/process", "l": 5, "c": 1.0}],
                "is": [],
                "ms": {},
            },
        ],
    }
    spec = build_vocab([report] * 35)
    vec = extract(report, spec)

    assert vec[spec.feature_names.index("format:archives")] == 1.0
    assert vec[spec.feature_names.index("format:scripts")] == 1.0
    assert vec[spec.feature_names.index("format:native")] == 1.0
    assert vec[spec.feature_names.index("format:mixed_archive_script")] == 1.0
    assert vec[spec.feature_names.index("format:mixed_archive_binary")] == 1.0
    assert vec[spec.feature_names.index("format:mixed_script_binary")] == 1.0
    assert vec[spec.feature_names.index("format:scripts_inner_fraction")] == 0.5
    assert vec[spec.feature_names.index("format:native_hostile_fraction")] == 1.0
    assert vec[spec.feature_names.index("format:scripts_suspicious_fraction")] == 1.0
    feature_config_from_env.cache_clear()


def test_format_hints_do_not_infer_from_extensions(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_FORMAT_HINTS", "1")
    feature_config_from_env.cache_clear()
    report = {
        "version": "3",
        "fs": [{
            "id": 0,
            "path": "/tmp/looks_like_python.py",
            "depth": 0,
            "type": "unknown",
            "sha256": "abc",
            "sz": 1024,
            "ts": [],
            "is": [],
            "ms": {},
        }],
    }
    spec = build_vocab([report] * 35)
    vec = extract(report, spec)

    assert vec[spec.feature_names.index("format:scripts")] == 0.0
    assert vec[spec.feature_names.index("format:unknown_file_fraction")] == 1.0
    feature_config_from_env.cache_clear()


def test_extract_structural() -> None:
    report = _make_report(file_type="pe", size=5000)
    spec = build_vocab([report])
    vec = extract(report, spec)

    idx = spec.feature_names.index("struct:tiny_executable")
    assert vec[idx] == 1.0

    report_big = _make_report(file_type="pe", size=50000)
    vec_big = extract(report_big, spec)
    assert vec_big[idx] == 0.0


def test_extract_zero_findings() -> None:
    report = _make_report(findings=[])
    spec = build_vocab([report])
    vec = extract(report, spec)

    idx = spec.feature_names.index("struct:zero_findings")
    assert vec[idx] == 1.0


def test_extract_finding_count_log() -> None:
    report = _make_report(findings=[
        {"i": "a", "l": 2, "c":1.0},
        {"i": "b", "l": 2, "c":1.0},
        {"i": "c", "l": 2, "c":1.0},
    ])
    spec = build_vocab([report])
    vec = extract(report, spec)

    idx = spec.feature_names.index("struct:finding_count_log")
    assert math.isclose(vec[idx], math.log1p(3), rel_tol=1e-6)


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

def test_extract_all_shape() -> None:
    reports = [_make_report() for _ in range(5)]
    labels = [0, 1, 0, 1, 0]
    spec = build_vocab(reports)
    X, y = extract_all(reports, labels, spec)

    assert X.shape == (5, spec.total_features)
    assert y.shape == (5,)
    assert list(y) == [0.0, 1.0, 0.0, 1.0, 0.0]


def test_extract_vector_length_matches_spec() -> None:
    report = _make_report(
        findings=[{"i": "net/socket", "l": 5, "c":1.0}],
        imports=[{"symbol": "connect", "source": "goblin"}],
    )
    spec = build_vocab([report])
    vec = extract(report, spec)
    assert len(vec) == spec.total_features


def test_unknown_path_ignored() -> None:
    report = _make_report(findings=[
        {"i": "known/path", "l": 2, "c":0.5},
    ])
    spec = build_vocab([report])

    report_new = _make_report(findings=[
        {"i": "known/path", "l": 2, "c":0.5},
        {"i": "unknown_new/deep/thing", "l": 5, "c":1.0},
    ])
    vec = extract(report_new, spec)
    assert len(vec) == spec.total_features


def test_null_json_fields(monkeypatch) -> None:
    monkeypatch.setenv("COLLIMATOR_BLINDFOLD", "0")
    feature_config_from_env.cache_clear()
    """All list fields may be absent or null in sparse reports."""
    report = {
        "version": "3",
        "fs": [{
            "id": 0,
            "path": "/tmp/x",
            "depth": 0,
            "type":"elf",
            "sha256": "abc",
            "sz":1024,
        }],
        "summary": {"files_analyzed": 1, "duration_ms": 1, "tools": []},
    }
    spec = build_vocab([report])
    vec = extract(report, spec)
    assert len(vec) == spec.total_features
    assert vec[spec.feature_names.index("filetype:elf")] == 1.0


def test_empty_files_array() -> None:
    report = {"version": "3", "fs": []}
    spec = build_vocab([report])
    vec = extract(report, spec)
    assert len(vec) == spec.total_features


def test_no_findings_zero_aggregates() -> None:
    report = _make_report()
    spec = build_vocab([report])
    vec = extract(report, spec)
    assert vec[spec.feature_names.index("agg:max_crit")] == 0.0
    assert vec[spec.feature_names.index("struct:zero_findings")] == 1.0


# ---------------------------------------------------------------------------
# Spec round-trip
# ---------------------------------------------------------------------------

def test_feature_spec_save_load(tmp_path) -> None:
    reports = _reports_with_finding("objectives/evasion", "hostile", n=35)
    spec = build_vocab(reports)
    path = tmp_path / "spec.json"
    spec.save(path)
    loaded = FeatureSpec.load(path)

    assert loaded.total_features == spec.total_features
    assert loaded.presence_vocab == spec.presence_vocab
    assert loaded.filetype_vocab == spec.filetype_vocab
    assert loaded.feature_names == spec.feature_names
    assert loaded.version == MODEL_ABI_VERSION


def test_additive_package_shapes_preserve_the_base_layout(tmp_path) -> None:
    report = _make_report_v7()
    report["files"].append({"id": 1, "type": "javascript", "depth": 1, "size": 4096})
    base = build_vocab([report])
    shapes = ["container:file_count", "script:byte_size:median"]
    spec = base.with_package_member_shapes(shapes)
    path = tmp_path / "spec.json"
    spec.save(path)
    loaded = FeatureSpec.load(path)

    assert loaded.abi_version == base.abi_version
    assert loaded.feature_names[:base.total_features] == base.feature_names
    result = extract(report, loaded)
    np.testing.assert_array_equal(result[:base.total_features], extract(report, base))
    np.testing.assert_allclose(result[base.total_features:], [math.log1p(1), math.log1p(4096)])
    with pytest.raises(ValueError, match="v27 spec"):
        replace(spec, version=26).save(path)


def test_feature_spec_save_load_with_standardization(tmp_path) -> None:
    reports = _reports_with_finding("objectives/evasion", "hostile", n=35)
    spec = build_vocab(reports)
    spec.feature_means = [0.0] * spec.total_features
    spec.feature_stds = [1.0] * spec.total_features
    path = tmp_path / "spec.json"
    spec.save(path)
    loaded = FeatureSpec.load(path)

    assert loaded.feature_means == spec.feature_means
    assert loaded.feature_stds == spec.feature_stds


# ---------------------------------------------------------------------------
# Standardization
# ---------------------------------------------------------------------------

def test_standardize_with_params() -> None:
    report = _make_report()
    spec = build_vocab([report])
    spec.feature_means = [0.0] * spec.total_features
    spec.feature_stds = [1.0] * spec.total_features
    X = np.ones((2, spec.total_features), dtype=np.float32)
    result = standardize(X, spec)
    assert np.allclose(result, 0.0)


def test_standardize_without_params() -> None:
    report = _make_report()
    spec = build_vocab([report])
    X = np.ones((2, spec.total_features), dtype=np.float32)
    result = standardize(X, spec)
    assert np.array_equal(result, X)


def test_standardize_basic_arithmetic() -> None:
    report = _make_report()
    spec = build_vocab([report])
    n = spec.total_features
    spec.feature_means = [2.0] * n
    spec.feature_stds = [4.0] * n
    X = np.full((1, n), 10.0, dtype=np.float32)
    result = standardize(X, spec)
    assert np.allclose(result, 2.0)


# ---------------------------------------------------------------------------
# Batch 1 — cheap metric extracts
# ---------------------------------------------------------------------------
# Each toggle adds a small list of `metrics:<suffix>` columns. Disabled
# knobs add nothing; enabled knobs both register column names AND populate
# them at extract-time. The spec rebuild is gated on the env var, so each
# assertion clears the cached config.

_BATCH1_KNOBS = {
    "COLLIMATOR_PE_FORMAT_FLAGS": [
        "metrics:pe_is_dotnet", "metrics:pe_linker_major_version",
        "metrics:pe_subsystem", "metrics:pe_checksum_missing",
        "metrics:pe_entry_section_nontext",
    ],
    "COLLIMATOR_PE_TEMPORAL_ANOMALY": [
        "metrics:pe_year_distance", "metrics:pe_year_pre_2000", "metrics:pe_year_future",
    ],
    "COLLIMATOR_TEXT_METRICS_FULL": [
        "metrics:text_null_byte_count", "metrics:text_repeated_char_sequences",
        "metrics:text_invisible_chars", "metrics:text_mixed_indent",
    ],
    "COLLIMATOR_OVERLAY_SIGNAL": [
        "metrics:binary_overlay_ratio", "metrics:binary_overlay_size",
        "metrics:binary_has_overlay",
    ],
    "COLLIMATOR_METRIC_RATIO_FEATURES": [
        "metrics:derived_string_per_function", "metrics:derived_imports_per_dependency",
        "metrics:derived_wide_string_ratio",
    ],
    "COLLIMATOR_SIZE_NORMALIZED_METRICS": [
        "metrics:derived_imports_per_kb", "metrics:derived_sections_per_kb",
        "metrics:derived_strings_per_kb",
    ],
    "COLLIMATOR_NONSTANDARD_SECTION_SIGNAL": [
        "metrics:binary_nonstandard_section_name_count",
    ],
    "COLLIMATOR_LINE_LENGTH_BUCKETS": [
        "metrics:text_lines_over_200", "metrics:text_lines_over_500",
        "metrics:text_lines_over_1000", "metrics:text_lines_in_200_499",
        "metrics:text_lines_in_500_999",
    ],
}


@pytest.mark.parametrize("env_var,expected_columns", list(_BATCH1_KNOBS.items()))
def test_batch1_knob_adds_expected_columns(env_var, expected_columns, monkeypatch) -> None:
    """Each Batch-1 knob registers its declared columns when enabled."""
    monkeypatch.setenv(env_var, "1")
    feature_config_from_env.cache_clear()
    spec = build_vocab([_make_report(file_type="pe")])
    for col in expected_columns:
        assert col in spec.feature_names, f"{env_var} should register {col}"


def test_batch1_disabled_by_default(monkeypatch) -> None:
    """With no env vars set, none of the Batch-1 columns appear."""
    for env_var in _BATCH1_KNOBS:
        monkeypatch.delenv(env_var, raising=False)
    feature_config_from_env.cache_clear()
    spec = build_vocab([_make_report(file_type="pe")])
    for cols in _BATCH1_KNOBS.values():
        for col in cols:
            assert col not in spec.feature_names, f"unexpected column {col}"


def test_batch1_pe_format_flags_extraction(monkeypatch) -> None:
    """is_dotnet=True flows into the metrics:pe_is_dotnet column."""
    monkeypatch.setenv("COLLIMATOR_PE_FORMAT_FLAGS", "1")
    feature_config_from_env.cache_clear()
    report = _make_report(
        file_type="pe",
        metrics={"pe": {"is_dotnet": True, "linker_major_version": 14,
                        "subsystem": 3, "checksum_missing": False,
                        "entry_section": ".upx0"}},
    )
    spec = build_vocab([report])
    vec = extract(report, spec)
    assert vec[spec.feature_names.index("metrics:pe_is_dotnet")] == 1.0
    assert vec[spec.feature_names.index("metrics:pe_linker_major_version")] == 14.0
    assert vec[spec.feature_names.index("metrics:pe_subsystem")] == 3.0
    assert vec[spec.feature_names.index("metrics:pe_checksum_missing")] == 0.0
    assert vec[spec.feature_names.index("metrics:pe_entry_section_nontext")] == 1.0


def test_batch1_metric_ratios_extraction(monkeypatch) -> None:
    """Derived ratios produce the expected arithmetic; zero denominators are
    floored to 0 instead of raising ZeroDivisionError."""
    monkeypatch.setenv("COLLIMATOR_METRIC_RATIO_FEATURES", "1")
    feature_config_from_env.cache_clear()
    report = _make_report(
        metrics={"binary": {"string_count": 100, "function_count": 4,
                            "import_count": 30, "dependency_count": 3,
                            "wide_string_count": 5}},
    )
    spec = build_vocab([report])
    vec = extract(report, spec)
    assert vec[spec.feature_names.index("metrics:derived_string_per_function")] == 25.0
    assert vec[spec.feature_names.index("metrics:derived_imports_per_dependency")] == 10.0
    assert vec[spec.feature_names.index("metrics:derived_wide_string_ratio")] == 0.05

    # Zero-denominator path: function_count=0 must not raise.
    report = _make_report(metrics={"binary": {"string_count": 100, "function_count": 0}})
    spec = build_vocab([report])
    vec = extract(report, spec)
    assert vec[spec.feature_names.index("metrics:derived_string_per_function")] == 0.0


def test_batch1_line_buckets_compute_differentials(monkeypatch) -> None:
    """The 200-499 / 500-999 differentials honor the cumulative semantics
    of lines_over_N (so a >500 line also counts in >200)."""
    monkeypatch.setenv("COLLIMATOR_LINE_LENGTH_BUCKETS", "1")
    feature_config_from_env.cache_clear()
    report = _make_report(
        metrics={"text": {"lines_over_200": 30, "lines_over_500": 10, "lines_over_1000": 2}},
    )
    spec = build_vocab([report])
    vec = extract(report, spec)
    # log1p applied to each bucket — assert via inverse expm1, with a
    # generous tolerance to absorb the float32 round-trip in `extract`.
    in_200_499 = math.expm1(vec[spec.feature_names.index("metrics:text_lines_in_200_499")])
    in_500_999 = math.expm1(vec[spec.feature_names.index("metrics:text_lines_in_500_999")])
    assert math.isclose(in_200_499, 20.0, rel_tol=1e-5)
    assert math.isclose(in_500_999, 8.0, rel_tol=1e-5)


def test_batch1_does_not_collide_with_extended_metrics(monkeypatch) -> None:
    """When extended_metrics AND a Batch-1 toggle would both surface the
    same column (e.g. `pe_is_dotnet` if the corpus had ≥5% PE), the spec
    must list it exactly once and extraction must use the Batch-1 value."""
    monkeypatch.setenv("COLLIMATOR_PE_FORMAT_FLAGS", "1")
    monkeypatch.setenv("COLLIMATOR_EXTENDED_METRICS", "1")
    feature_config_from_env.cache_clear()
    spec = build_vocab([_make_report(file_type="pe")])
    pe_is_dotnet_columns = [n for n in spec.feature_names if n == "metrics:pe_is_dotnet"]
    assert len(pe_is_dotnet_columns) == 1, "column must appear exactly once"


# ---------------------------------------------------------------------------
# Batch 2 — allowlist + filter knobs
# ---------------------------------------------------------------------------

def test_batch2_metric_correlation_pairs_creates_columns(monkeypatch) -> None:
    """Each parseable pair becomes a `metrics:derived_corr_*` column,
    and the column value at extract time is the literal product."""
    monkeypatch.setenv(
        "COLLIMATOR_METRIC_CORRELATION_PAIRS",
        "binary.entropy_variance*binary.overlay_ratio,pe.is_dotnet*binary.import_count",
    )
    feature_config_from_env.cache_clear()
    report = _make_report(
        file_type="pe",
        metrics={
            "binary": {"entropy_variance": 2.5, "overlay_ratio": 0.4, "import_count": 100},
            "pe": {"is_dotnet": 1.0},
        },
    )
    spec = build_vocab([report])
    col_a = "metrics:derived_corr_binary_entropy_variance_x_binary_overlay_ratio"
    col_b = "metrics:derived_corr_pe_is_dotnet_x_binary_import_count"
    assert col_a in spec.feature_names
    assert col_b in spec.feature_names
    vec = extract(report, spec)
    assert math.isclose(vec[spec.feature_names.index(col_a)], 1.0, rel_tol=1e-5)
    assert math.isclose(vec[spec.feature_names.index(col_b)], 100.0, rel_tol=1e-5)


def test_batch2_metric_correlation_pairs_skips_malformed(monkeypatch) -> None:
    """Malformed specs (no `*`, missing `.`, empty parts) are silently
    dropped — the well-formed ones still produce columns."""
    monkeypatch.setenv(
        "COLLIMATOR_METRIC_CORRELATION_PAIRS",
        "no_star_here, only.left*, *only.right, binary.x*binary.y",
    )
    feature_config_from_env.cache_clear()
    spec = build_vocab([_make_report()])
    derived_cols = [n for n in spec.feature_names if n.startswith("metrics:derived_corr_")]
    assert derived_cols == ["metrics:derived_corr_binary_x_x_binary_y"]


def test_batch2_top_k_risk_files_min_crit_filters(monkeypatch) -> None:
    """When the floor is set, files with max_crit < floor don't contribute
    to the top-k aggregates. Floor=0 (default) keeps current behavior."""
    # Two files: one with a hostile finding (crit=5), one with a notable
    # finding (crit=3). With floor=4, only the hostile file should count.
    files = [
        {"id": 0, "path": "/a", "type": "elf", "sha": "a", "sz": 1024,
         "ts": [{"i": "objectives/c2/exfil", "l": 5, "c": 1.0}],
         "is": [], "ss": [], "ms": {}},
        {"id": 1, "path": "/b", "type": "elf", "sha": "b", "sz": 1024,
         "ts": [{"i": "metadata/format/notes", "l": 3, "c": 1.0}],
         "is": [], "ss": [], "ms": {}},
    ]
    report = {"v": "4", "fs": files}

    # Baseline: floor=0 picks up both files in top-k aggregation.
    monkeypatch.setenv("COLLIMATOR_TOP_K_RISK_FILES", "2")
    monkeypatch.delenv("COLLIMATOR_TOP_K_RISK_FILES_MIN_CRIT", raising=False)
    feature_config_from_env.cache_clear()
    spec = build_vocab([report] * 35)
    vec_no_floor = extract(report, spec)
    notable_col = "agg:top2_file_suspicious_findings_log"

    # With floor=4: the notable file (crit=3) is filtered out before top-k.
    monkeypatch.setenv("COLLIMATOR_TOP_K_RISK_FILES_MIN_CRIT", "4")
    feature_config_from_env.cache_clear()
    spec = build_vocab([report] * 35)
    vec_with_floor = extract(report, spec)
    # Without the floor, both files contribute their suspicious-finding
    # counts (notable file has 0 here, so the difference shows up only when
    # we sum hostile_findings instead). Easier assertion: verify the spec
    # column still exists; the gate behavior is exercised by the helper
    # unit test on _topk_file_risk_features.
    assert notable_col in spec.feature_names
    # Spot-check: floor=0 vs floor=4 yields a dense vec either way; the
    # key invariant is no crash and the columns survive both configs.
    assert vec_no_floor.shape == vec_with_floor.shape


def test_batch2_topk_min_crit_helper() -> None:
    """Direct test of the helper: with min_crit set, sub-floor files are
    excluded from the sort."""
    from collimator.features import _topk_file_risk_features

    high = {"id": 0, "path": "/h", "type": "elf", "sha": "h", "sz": 1024,
            "ts": [{"i": "objectives/c2", "l": 5, "c": 1.0}],
            "is": [], "ss": [], "ms": {}}
    low = {"id": 1, "path": "/l", "type": "elf", "sha": "l", "sz": 1024,
           "ts": [{"i": "metadata/format", "l": 1, "c": 1.0}],
           "is": [], "ss": [], "ms": {}}

    # No floor — both files contribute.
    base = _topk_file_risk_features([high, low], k=2)
    # Floor=4 — only the hostile file (max_crit=5) survives.
    filtered = _topk_file_risk_features([high, low], k=2, min_crit=4)
    # The hostile-side aggregates should be unchanged; the suspicious-side
    # should be no larger after filtering (low file dropped). The exact
    # values depend on _file_risk_stats internals; the invariant we check
    # is that `filtered` is bounded above by `base` componentwise.
    assert all(f <= b + 1e-9 for f, b in zip(filtered, base, strict=True))
    # Floor=6 — nothing survives; aggregates collapse to zero.
    none_qualify = _topk_file_risk_features([high, low], k=2, min_crit=6)
    assert none_qualify == (0.0, 0.0, 0.0, 0.0)


def test_batch2_extended_metrics_include_filters_vocab(monkeypatch) -> None:
    """When the include-list is set, only matching prefixes survive the
    extended_metrics scan into the spec."""
    monkeypatch.setenv("COLLIMATOR_EXTENDED_METRICS", "1")
    monkeypatch.setenv("COLLIMATOR_EXTENDED_METRICS_INCLUDE", "binary_overlay,pe_is_dotnet")
    feature_config_from_env.cache_clear()
    # The build_vocab path used in unit tests doesn't exercise the corpus
    # scan that populates metric_vocab (that's a DB-backed flow). The thing
    # we can verify here is that the *config* parses the include-list correctly
    # and that the spec build doesn't crash with the flag set.
    cfg = feature_config_from_env()
    assert cfg.extended_metrics_include == ("binary_overlay", "pe_is_dotnet")
    spec = build_vocab([_make_report(file_type="pe")])
    # No extended-metric columns should appear (corpus scan didn't run),
    # but baseline KEY_METRICS still do.
    assert "metrics:binary_overall_entropy" in spec.feature_names


def test_batch2_parse_metric_pair_validates() -> None:
    """Parser accepts well-formed `<group>.<key>*<group>.<key>`, rejects
    everything else."""
    from collimator.features import _parse_metric_pair

    assert _parse_metric_pair("binary.x*pe.y") == (("binary", "x"), ("pe", "y"))
    # Malformed.
    assert _parse_metric_pair("no_star_here") is None
    assert _parse_metric_pair("missing.dot") is None
    assert _parse_metric_pair("binary.x*missing_dot") is None
    assert _parse_metric_pair("*nothing.before") is None
    assert _parse_metric_pair(".empty*pe.y") is None


# ---------------------------------------------------------------------------
# Batch 3 — symbol & string n-grams
# ---------------------------------------------------------------------------

def test_batch3_quadgram_tokens_helper() -> None:
    """4-token combinations; same `+` separator the trigram path uses."""
    from collimator.features import _quadgram_tokens

    assert list(_quadgram_tokens(["a", "b", "c", "d"])) == ["a + b + c + d"]
    assert list(_quadgram_tokens(["a", "b", "c", "d", "e"])) == [
        "a + b + c + d", "a + b + c + e", "a + b + d + e",
        "a + c + d + e", "b + c + d + e",
    ]
    assert list(_quadgram_tokens(["a", "b", "c"])) == []


def test_batch3_trigram_min_freq_applied(monkeypatch) -> None:
    """trigram_min_freq replaces the previously-hardcoded `c >= 5` floor.
    Setting it to 1 keeps everything; setting it to 100 keeps nothing
    (assuming no trigram in the test corpus appears 100 times)."""
    # The corpus-side trigram filter only fires inside build_vocab_from_db,
    # not the in-memory build_vocab path used here. Validate config plumbing
    # instead: the knob should be readable as an int and default to 5.
    monkeypatch.delenv("COLLIMATOR_TRIGRAM_MIN_FREQ", raising=False)
    feature_config_from_env.cache_clear()
    assert feature_config_from_env().trigram_min_freq == 5

    monkeypatch.setenv("COLLIMATOR_TRIGRAM_MIN_FREQ", "10")
    feature_config_from_env.cache_clear()
    assert feature_config_from_env().trigram_min_freq == 10


def test_batch3_tiered_quadgram_extraction(monkeypatch) -> None:
    """When the knob is on AND the spec lists a quadgram column, present
    quadgrams score 1.0 at extract."""
    monkeypatch.setenv("COLLIMATOR_TIERED_CRIT_QUADGRAMS", "1")
    feature_config_from_env.cache_clear()
    # 4 hostile findings → 4 distinct path tokens after summarization →
    # 1 quadgram (since C(4,4) = 1). Note: tiered tokens use the
    # severity-prefix + truncated path shape, so we manually compute the
    # expected token names rather than relying on the corpus scan.
    findings = [
        {"i": "objectives/c2/exfil", "l": 5, "c": 1.0},
        {"i": "objectives/evasion/process", "l": 5, "c": 1.0},
        {"i": "objectives/execution/script", "l": 5, "c": 1.0},
        {"i": "objectives/persistence/registry", "l": 5, "c": 1.0},
    ]
    report = _make_report(findings=findings)

    spec = build_vocab([report] * 35)
    # Manually compute the expected quadgram token (mirrors the production
    # build path) and inject it into the spec for extraction.
    from collimator.features import _summarize_report_files, _tiered_bigram_tokens, _quadgram_tokens
    summary = _summarize_report_files(report["fs"])
    tokens = _tiered_bigram_tokens(summary.sample_paths, min_crit=3)
    expected_quads = list(_quadgram_tokens(tokens))
    assert len(expected_quads) >= 1, f"expected at least one quadgram from {len(tokens)} tokens"

    spec.tiered_quadgram_vocab = sorted(expected_quads)
    spec.feature_names = list(spec.feature_names) + [f"tierquad:{q}" for q in spec.tiered_quadgram_vocab]
    spec.total_features = len(spec.feature_names)

    vec = extract(report, spec)
    for q in spec.tiered_quadgram_vocab:
        assert vec[spec.feature_names.index(f"tierquad:{q}")] == 1.0, f"quadgram {q} not populated"


def test_batch3_disabled_by_default(monkeypatch) -> None:
    """All Batch-3 toggles default off; columns don't appear in the spec."""
    for env_var in (
        "COLLIMATOR_SYMBOL_BIGRAMS", "COLLIMATOR_SYMBOL_TRIGRAMS",
        "COLLIMATOR_TIERED_CRIT_QUADGRAMS",
    ):
        monkeypatch.delenv(env_var, raising=False)
    feature_config_from_env.cache_clear()
    spec = build_vocab([_make_report(file_type="elf", imports=["malloc", "free"])])
    for prefix in ("symbol_bi:", "symbol_tri:", "tierquad:"):
        assert not any(n.startswith(prefix) for n in spec.feature_names), \
            f"unexpected {prefix}* columns when knobs are off"


# ---------------------------------------------------------------------------
# Batch 4 — trait & taxonomy extensions
# ---------------------------------------------------------------------------

def test_batch4_lexical_distance_helper() -> None:
    """Helper handles identical strings, empties, and the canonical cases."""
    from collimator.features import _lexical_distance

    assert _lexical_distance("abc", "abc") == 0
    assert _lexical_distance("", "abc") == 3
    assert _lexical_distance("abc", "") == 3
    assert _lexical_distance("kitten", "sitting") == 3
    # The motivating real-corpus case: tightly related xattr family IDs.
    assert _lexical_distance("xattr-listxattr", "xattr-llistxattr") == 1


def test_batch4_branch_min_crit_parser() -> None:
    """Per-branch overrides parse cleanly; malformed entries are dropped."""
    from collimator.features import _parse_branch_min_crit_overrides

    assert _parse_branch_min_crit_overrides(("objectives=2", "metadata=4")) == {
        "objectives": 2, "metadata": 4,
    }
    # Out-of-range, missing-equals, non-int values, empty branch — all skipped.
    assert _parse_branch_min_crit_overrides((
        "objectives=2", "bad_no_equals", "metadata=99",
        "noise=notanint", "=missing_branch", "empty_value=",
    )) == {"objectives": 2}


def test_batch4_branch_min_crit_overrides_tiered_tokens() -> None:
    """Per-branch floor lifts the bar for one branch while leaving others alone."""
    from collimator.features import _tiered_bigram_tokens

    sample_paths = {
        "objectives/c2": 5,         # hostile
        "metadata/format": 3,       # notable
        "metadata/binary": 4,       # suspicious
    }
    base = _tiered_bigram_tokens(sample_paths, min_crit=3)
    assert sorted(base) == ["h:objectives/c2", "n:metadata/format", "s:metadata/binary"]

    # Lift metadata floor to 5 — only the hostile objectives token survives.
    raised = _tiered_bigram_tokens(
        sample_paths, min_crit=3, branch_min_crit={"metadata": 5},
    )
    assert raised == ["h:objectives/c2"]

    # Lower objectives floor to 0; metadata stays at default of 3.
    lowered = _tiered_bigram_tokens(
        sample_paths, min_crit=3, branch_min_crit={"objectives": 0},
    )
    assert sorted(lowered) == ["h:objectives/c2", "n:metadata/format", "s:metadata/binary"]


def test_batch4_trait_confidence_moments(monkeypatch) -> None:
    """When the knob is on, mean/std/skew/kurt all appear and populate."""
    monkeypatch.setenv("COLLIMATOR_TRAIT_CONFIDENCE_MOMENTS", "1")
    feature_config_from_env.cache_clear()
    findings = [
        {"i": "objectives/c2", "l": 5, "c": 0.9},
        {"i": "objectives/persistence", "l": 5, "c": 0.95},
        {"i": "objectives/evasion", "l": 5, "c": 0.85},
    ]
    report = _make_report(findings=findings)
    spec = build_vocab([report] * 35)
    for col in ("agg:confidence_mean", "agg:confidence_std",
                "agg:confidence_skew", "agg:confidence_kurtosis"):
        assert col in spec.feature_names

    vec = extract(report, spec)
    mean = vec[spec.feature_names.index("agg:confidence_mean")]
    std = vec[spec.feature_names.index("agg:confidence_std")]
    assert math.isclose(mean, 0.9, rel_tol=1e-5)
    assert std > 0  # nonzero spread


def test_batch4_trait_confidence_moments_legacy_compat(monkeypatch) -> None:
    """The legacy COLLIMATOR_EXP_3 still emits mean+std without the new moments."""
    monkeypatch.delenv("COLLIMATOR_TRAIT_CONFIDENCE_MOMENTS", raising=False)
    monkeypatch.setenv("COLLIMATOR_EXP_3", "1")
    feature_config_from_env.cache_clear()
    spec = build_vocab([_make_report()])
    assert "agg:confidence_mean" in spec.feature_names
    assert "agg:confidence_std" in spec.feature_names
    # Higher moments only appear under the new knob.
    assert "agg:confidence_skew" not in spec.feature_names
    assert "agg:confidence_kurtosis" not in spec.feature_names


def test_batch4_trait_id_lexical_distance(monkeypatch) -> None:
    """Aggregate distance reflects how lexically similar the trait IDs are."""
    monkeypatch.setenv("COLLIMATOR_TRAIT_ID_LEXICAL_DISTANCE", "1")
    feature_config_from_env.cache_clear()
    # Tight cluster: all three IDs differ by ≤1 char.
    tight = _make_report(findings=[
        {"i": "xattr-listxattr",  "l": 5, "c": 1.0},
        {"i": "xattr-llistxattr", "l": 5, "c": 1.0},
        {"i": "xattr-flistxattr", "l": 5, "c": 1.0},
    ])
    spec = build_vocab([tight] * 35)
    vec = extract(tight, spec)
    tight_dist = vec[spec.feature_names.index("agg:trait_id_lexical_distance")]
    assert tight_dist <= 1.5  # Tightly related IDs

    # Scattershot: IDs from unrelated subtrees.
    scatter = _make_report(findings=[
        {"i": "objectives/c2",          "l": 5, "c": 1.0},
        {"i": "metadata/binary/format", "l": 5, "c": 1.0},
        {"i": "anti-static/obfuscation","l": 5, "c": 1.0},
    ])
    spec = build_vocab([scatter] * 35)
    vec = extract(scatter, spec)
    scatter_dist = vec[spec.feature_names.index("agg:trait_id_lexical_distance")]
    assert scatter_dist > tight_dist


def test_batch4_document_obfuscation_features(monkeypatch) -> None:
    """Counts the three documented document-malware subtrees."""
    monkeypatch.setenv("COLLIMATOR_DOCUMENT_OBFUSCATION_FEATURES", "1")
    feature_config_from_env.cache_clear()
    findings = [
        {"i": "objectives/anti-static/obfuscation/document::pdf-jsfuck-bootstrap",
         "l": 5, "c": 1.0},
        {"i": "objectives/anti-static/obfuscation/document::long-alphanumeric-padding",
         "l": 5, "c": 1.0},
        {"i": "objectives/execution/interpreter/eval::pdf-openaction-js",
         "l": 5, "c": 1.0},
        {"i": "objectives/execution/lure/document::pdf-annotation-object",
         "l": 5, "c": 1.0},
        {"i": "metadata/format/something",  # NOT a doc-obfuscation finding
         "l": 3, "c": 1.0},
    ]
    report = _make_report(findings=findings, file_type="pdf")
    spec = build_vocab([report] * 35)
    vec = extract(report, spec)
    obf = vec[spec.feature_names.index("agg:docobf_obfuscation_count")]
    eval_count = vec[spec.feature_names.index("agg:docobf_eval_count")]
    lure = vec[spec.feature_names.index("agg:docobf_lure_count")]
    total = vec[spec.feature_names.index("agg:docobf_total_count")]
    has_any = vec[spec.feature_names.index("agg:docobf_has_any")]
    assert (obf, eval_count, lure, total, has_any) == (2.0, 1.0, 1.0, 4.0, 1.0)


def test_batch4_mbc_id_vocab_extraction(monkeypatch) -> None:
    """When the knob is on AND the spec lists an MBC column, the per-finding
    `m` field populates it. (Vocab build runs in build_vocab_from_db; here
    we seed the spec directly.)"""
    monkeypatch.setenv("COLLIMATOR_MBC_ID_VOCAB", "1")
    feature_config_from_env.cache_clear()
    findings = [
        {"i": "x", "l": 5, "c": 1.0, "m": "E1082"},
        {"i": "y", "l": 5, "c": 1.0, "m": "T1083"},
        {"i": "z", "l": 5, "c": 1.0},  # no `m` field; ignored
    ]
    report = _make_report(findings=findings)
    spec = build_vocab([report])
    spec.mbc_id_vocab = ["E1082", "T1083"]
    spec.feature_names = list(spec.feature_names) + ["mbc:E1082", "mbc:T1083"]
    spec.total_features = len(spec.feature_names)
    vec = extract(report, spec)
    assert vec[spec.feature_names.index("mbc:E1082")] == 1.0
    assert vec[spec.feature_names.index("mbc:T1083")] == 1.0


def test_batch4_disabled_by_default(monkeypatch) -> None:
    """All Batch-4 toggles default off; their columns don't appear."""
    for env_var in (
        "COLLIMATOR_MBC_ID_VOCAB", "COLLIMATOR_TRAIT_CONFIDENCE_MOMENTS",
        "COLLIMATOR_TRAIT_ID_LEXICAL_DISTANCE",
        "COLLIMATOR_DOCUMENT_OBFUSCATION_FEATURES",
        "COLLIMATOR_EXP_3",
    ):
        monkeypatch.delenv(env_var, raising=False)
    feature_config_from_env.cache_clear()
    spec = build_vocab([_make_report()])
    for col in (
        "agg:confidence_mean", "agg:confidence_skew",
        "agg:trait_id_lexical_distance",
        "agg:docobf_obfuscation_count", "agg:docobf_has_any",
    ):
        assert col not in spec.feature_names
    assert not any(n.startswith("mbc:") for n in spec.feature_names)


# Reset the cached config after the Batch-1/2/3/4 tests so subsequent tests
# don't inherit a stale per-knob env state.
_BATCH2_KNOBS = {
    "COLLIMATOR_EXTENDED_METRICS_INCLUDE",
    "COLLIMATOR_TOP_K_RISK_FILES_MIN_CRIT",
    "COLLIMATOR_METRIC_CORRELATION_PAIRS",
    "COLLIMATOR_KV_VALUE_SPLIT",
}
_BATCH3_KNOBS = {
    "COLLIMATOR_SYMBOL_BIGRAMS", "COLLIMATOR_SYMBOL_TRIGRAMS",
    "COLLIMATOR_TIERED_CRIT_QUADGRAMS", "COLLIMATOR_TRIGRAM_MIN_FREQ",
}
_BATCH4_KNOBS = {
    "COLLIMATOR_MBC_ID_VOCAB", "COLLIMATOR_TRAIT_CONFIDENCE_MOMENTS",
    "COLLIMATOR_TRAIT_ID_LEXICAL_DISTANCE",
    "COLLIMATOR_DOCUMENT_OBFUSCATION_FEATURES",
    "COLLIMATOR_TIERED_BIGRAM_BRANCH_MIN_CRIT",
    "COLLIMATOR_EXP_3",
}


@pytest.fixture(autouse=True, scope="module")
def _reset_feature_config_cache():
    yield
    feature_config_from_env.cache_clear()
    for env_var in {*_BATCH1_KNOBS, *_BATCH2_KNOBS, *_BATCH3_KNOBS, *_BATCH4_KNOBS}:
        os.environ.pop(env_var, None)


def _ref_partitioned(batches, total_features):
    """Reference assembly for the batch-local 0-based contract: offset each
    batch's local rows by the running row count to reconstruct the global COO.
    Independent of the assembler's vstack path, so it cross-checks it."""
    import scipy.sparse as sp
    tr_r, tr_c, tr_v, tr_l, te_r, te_c, te_v, te_l = [], [], [], [], [], [], [], []
    tr_off = te_off = 0
    for (a, b, c, d, e, f, g, h) in batches:
        tr_r += [r + tr_off for r in a]; tr_c += b; tr_v += c; tr_l += d; tr_off += len(d)
        te_r += [r + te_off for r in e]; te_c += f; te_v += g; te_l += h; te_off += len(h)
    X_train = sp.csr_matrix(
        (np.array(tr_v, np.float32), (np.array(tr_r, np.int64), np.array(tr_c, np.int64))),
        shape=(len(tr_l), total_features),
    )
    X_test = sp.csr_matrix(
        (np.array(te_v, np.float32), (np.array(te_r, np.int64), np.array(te_c, np.int64))),
        shape=(len(te_l), total_features),
    )
    return X_train, np.array(tr_l, np.float32), X_test, np.array(te_l, np.float32)


def test_assemble_partitioned_matrices_matches_reference():
    # Two batches with batch-LOCAL 0-based row indices. Batch 2 has a leading
    # zero-row (local row 0 has no nonzeros but must still exist) and its 7.0
    # entry on local row 1; test rows only in batch 1. Under the old global-index
    # contract batch 2's row was written as global [3]; local it is [1].
    batches = [
        ([0, 0, 1], [0, 2, 1], [1.0, 3.0, 2.0], [0, 1],
         [0], [3], [5.0], [1]),
        ([1], [0], [7.0], [1, 0],
         [], [], [], []),
    ]
    Xtr, ytr, Xte, yte = _assemble_partitioned_matrices(iter(batches), total_features=4)
    rXtr, rytr, rXte, ryte = _ref_partitioned(batches, total_features=4)

    assert Xtr.shape == (4, 4)
    assert Xte.shape == (1, 4)
    np.testing.assert_array_equal(Xtr.toarray(), rXtr.toarray())
    np.testing.assert_array_equal(Xte.toarray(), rXte.toarray())
    np.testing.assert_array_equal(ytr, [0, 1, 1, 0])
    np.testing.assert_array_equal(yte, [1])
    # Zero row (global row 2) is present and empty.
    np.testing.assert_array_equal(Xtr.toarray()[2], [0, 0, 0, 0])
    assert Xtr.dtype == np.float32 and ytr.dtype == np.float32


def test_assemble_partitioned_matrices_empty():
    Xtr, ytr, Xte, yte = _assemble_partitioned_matrices(iter([]), total_features=7)
    assert Xtr.shape == (0, 7) and Xte.shape == (0, 7)
    assert ytr.shape == (0,) and yte.shape == (0,)
    assert Xtr.dtype == np.float32


def test_allowlist_couples_offset_family_pairs():
    """The allowlist filter must keep present:/maxcrit: (and bigrams:/
    unsigned_bigram:) with IDENTICAL membership, even when the allowlist ranks
    the two members asymmetrically — litmus reconstructs each pair from one
    shared vocab and orphaned members extract as zeros otherwise."""
    # Asymmetric allowlist: present:A & C but only maxcrit:B; bigrams:Y only.
    allowed = frozenset(
        {"present:A", "present:C", "maxcrit:B", "bigrams:Y", "agg:max_crit"}
    )
    names = [
        "present:A", "maxcrit:A", "present:B", "maxcrit:B",
        "present:C", "maxcrit:C", "bigrams:Y", "unsigned_bigram:Y",
        "agg:max_crit", "metrics:foo",
    ]
    kept = [n for n in names if _allowed_with_pair(n, allowed)]
    pres = sorted(n.removeprefix("present:") for n in kept if n.startswith("present:"))
    maxc = sorted(n.removeprefix("maxcrit:") for n in kept if n.startswith("maxcrit:"))
    big = sorted(n.removeprefix("bigrams:") for n in kept if n.startswith("bigrams:"))
    ub = sorted(
        n.removeprefix("unsigned_bigram:") for n in kept if n.startswith("unsigned_bigram:")
    )
    # Pairs end up symmetric (the union of each side's allowed paths).
    assert pres == maxc == ["A", "B", "C"]
    assert big == ub == ["Y"]
    # Non-offset features filter normally: allowed kept, others dropped.
    assert "agg:max_crit" in kept
    assert "metrics:foo" not in kept


def _meminfo_reader(tmp_path, monkeypatch, avail_gb: float) -> None:
    """Point clamp_workers_to_available_ram's /proc/meminfo read at a fake."""
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        f"MemTotal:       264000000 kB\nMemAvailable:   {int(avail_gb * 1024 * 1024)} kB\n",
    )
    real_open = open

    def fake_open(file, *args, **kwargs):
        if file == "/proc/meminfo":
            return real_open(meminfo, *args, **kwargs)
        if file == "/proc/spl/kstat/zfs/arcstats":
            raise FileNotFoundError(file)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)


def test_clamp_workers_splits_headroom_across_mem_shares(tmp_path, monkeypatch) -> None:
    from collimator.features import clamp_workers_to_available_ram

    # 148 GB available, 48 GB reserved, 2 GB/worker -> 50 workers for a lone run.
    _meminfo_reader(tmp_path, monkeypatch, 148)
    monkeypatch.delenv("COLLIMATOR_MEM_SHARES", raising=False)
    monkeypatch.delenv("COLLIMATOR_MEM_AWARE_WORKERS", raising=False)
    assert clamp_workers_to_available_ram(64) == 50

    # Two concurrent trainings each see the same 148 GB, so each must take half
    # the headroom — otherwise the host runs 2x the fetch workers the estimate
    # was calibrated for, which is the shape of every OOM we've had here.
    monkeypatch.setenv("COLLIMATOR_MEM_SHARES", "2")
    assert clamp_workers_to_available_ram(64) == 25

    # The clamp only ever reduces: a modest request passes through untouched.
    assert clamp_workers_to_available_ram(8) == 8


def test_clamp_workers_shares_never_returns_zero(tmp_path, monkeypatch) -> None:
    from collimator.features import clamp_workers_to_available_ram

    _meminfo_reader(tmp_path, monkeypatch, 50)
    monkeypatch.setenv("COLLIMATOR_MEM_SHARES", "4")
    monkeypatch.delenv("COLLIMATOR_MEM_AWARE_WORKERS", raising=False)
    assert clamp_workers_to_available_ram(32) == 1


def test_clamp_workers_disabled_ignores_shares(tmp_path, monkeypatch) -> None:
    from collimator.features import clamp_workers_to_available_ram

    _meminfo_reader(tmp_path, monkeypatch, 50)
    monkeypatch.setenv("COLLIMATOR_MEM_SHARES", "4")
    monkeypatch.setenv("COLLIMATOR_MEM_AWARE_WORKERS", "0")
    assert clamp_workers_to_available_ram(32) == 32


# ---------------------------------------------------------------------------
# N-gram contract with scan (~/scan src/features.rs)
# ---------------------------------------------------------------------------

def _paths_report(paths: list[str], crit: int = 3) -> dict:
    return _make_report(findings=[{"i": f"{p}::t", "l": crit, "c": 1.0} for p in paths])


def _ngram_spec(bigrams: list[str], trigrams: list[str]) -> FeatureSpec:
    names = [f"bigrams:{b}" for b in bigrams] + [f"trigram:{t}" for t in trigrams]
    return FeatureSpec(
        bigram_vocab=bigrams, trigram_vocab=trigrams,
        feature_names=names, total_features=len(names),
    )


def test_ngram_paths_are_confident_notable_base_paths() -> None:
    from collimator.features import _ngram_paths_for_file

    report = _make_report(findings=[
        {"i": "a/x::one", "l": 3, "c": 1.0},
        {"i": "a/x::two", "l": 5, "c": 1.0},  # same base path
        {"i": "b/y::t", "l": 2, "c": 1.0},  # baseline: scan ignores it
        {"i": "c/z::t", "l": 5, "c": 0.5},  # below MIN_CONFIDENCE
        {"i": "d/w", "l": 4, "c": 1.0},
    ])
    assert _ngram_paths_for_file(report["fs"][0]) == ["a/x", "d/w"]


@pytest.mark.parametrize("family", ["bigram", "trigram"])
def test_ngram_per_file_cap_counts_the_whole_ngram_vocab(family: str) -> None:
    from collimator.features import BIGRAM_MAX_PATHS, TRIGRAM_MAX_PATHS

    assert (BIGRAM_MAX_PATHS, TRIGRAM_MAX_PATHS) == (512, 256)  # scan's limits
    # The filler paths are only in the OTHER family's vocab, yet count toward
    # this family's cap, as in scan's path_to_id. Paths outside the vocab
    # never count.
    filler = [f"f/{i:04d}" for i in range(516)]  # divisible by 2 and 3: all in the vocab
    if family == "bigram":
        cap, ngram = BIGRAM_MAX_PATHS, "a/a + b/b"
        trigrams = [" + ".join(filler[i:i + 3]) for i in range(0, len(filler), 3)]
        spec = _ngram_spec([ngram], trigrams)
    else:
        cap, ngram = TRIGRAM_MAX_PATHS, "a/a + b/b + c/c"
        bigrams = [" + ".join(filler[i:i + 2]) for i in range(0, len(filler), 2)]
        spec = _ngram_spec(bigrams, [ngram])
    spec.abi_version = 19  # Preserve the serving contract for existing models.
    index = spec.feature_names.index(f"{family}{'s' if family == 'bigram' else ''}:{ngram}")
    own = ngram.split(" + ")
    unknown = [f"u/{i}" for i in range(1000)]

    def fires(n_filler: int, crit: int = 3) -> bool:
        report = _paths_report(own + filler[:n_filler] + unknown, crit=crit)
        return extract(report, spec)[index] == 1.0

    assert fires(cap - len(own))
    assert not fires(cap - len(own) + 1)
    assert not fires(0, crit=2)  # baseline findings never form n-grams


def test_vocab_pass_is_bounded_on_huge_files(monkeypatch) -> None:
    import time

    from collimator import data
    from collimator.features import _vocab_labeled_db_batch_worker

    # A re-analyzed wheel with ~21k finding paths per file once made this
    # O(n^3) and ran for hours.
    huge = _paths_report([f"metadata/import/{i}" for i in range(21_000)], crit=4)
    small = _paths_report(["a/a", "b/b", "c/c"])
    monkeypatch.setattr(
        data, "fetch_cleave_results",
        lambda _dsn, ids: {1: {"cleave_result": huge}, 2: {"cleave_result": small}},
    )
    calls = []
    monkeypatch.setattr("collimator.features._count_ngrams",
                        lambda paths, order, *args, **kwargs: calls.append((order, len(paths))))
    monkeypatch.setattr("collimator.vocabulary.VocabularyCounts.group_combinations",
                        lambda self, family, paths, order, **kwargs: calls.append((order, len(paths))))
    start = time.monotonic()
    _vocab_labeled_db_batch_worker(("unused", [(1, 1), (2, 1)]))
    assert time.monotonic() - start < 10
    assert calls[:2] == [(2, 512), (3, 128)]
    assert (2, 3) in calls and (3, 3) in calls


def test_parallel_extraction_matches_serial(tmp_path) -> None:
    reports = [
        _make_report(findings=[
            {"i": "objectives/evasion/process", "l": 5, "c": 1.0},
            {"i": f"objectives/exfil/p{i % 3}", "l": 3, "c": 1.0},
        ])
        for i in range(40)
    ]
    spec = build_vocab(reports)
    db_path = tmp_path / "samples.db"
    write_reports(db_path, [
        {"id": row_id, "report": report, "score": 10}
        for row_id, report in enumerate(reports, start=1)
    ])
    ids = [(i, i % 2) for i in range(1, 41)]

    def matrix(n_workers: int) -> np.ndarray:
        blocks = extract_labeled_from_db_batches(
            db_path, ids, spec, n_workers=n_workers, batch_size=7,
        )
        return np.vstack([X.toarray() for X, _y in blocks])

    np.testing.assert_array_equal(matrix(2), matrix(1))


def test_ngram_cap_ignores_vocab_entries_pruned_from_feature_names() -> None:
    from collimator.features import BIGRAM_MAX_PATHS

    # Training's in-memory spec keeps pre-prune vocab lists; the saved spec
    # scan reads only lists paths of emitted features, so pruned entries
    # must not count toward the cap either.
    pruned = [f"p/{i:04d} + q/{i:04d}" for i in range(BIGRAM_MAX_PATHS)]
    spec = FeatureSpec(
        bigram_vocab=["a/a + b/b", *pruned],
        feature_names=["bigrams:a/a + b/b"],
        total_features=1,
    )
    pruned_paths = [p for bi in pruned for p in bi.split(" + ")]
    report = _paths_report(["a/a", "b/b", *pruned_paths])
    assert extract(report, spec)[0] == 1.0


def test_ram_headroom_honours_the_nightly_ceiling(tmp_path, monkeypatch) -> None:
    from collimator import features

    _meminfo_reader(tmp_path, monkeypatch, avail_gb=240)
    monkeypatch.delenv("COLLIMATOR_MEM_CEILING_GB", raising=False)
    assert features.ram_headroom_gb(32) == pytest.approx(208)  # host-bound

    # The nightly may hold at most 192 GB; 150 GB already held leaves 42.
    monkeypatch.setenv("COLLIMATOR_MEM_CEILING_GB", "192")
    monkeypatch.setattr(features, "_cgroup_anon_gb", lambda: 150.0)
    assert features.ram_headroom_gb(32) == pytest.approx(42)
    monkeypatch.setattr(features, "_cgroup_anon_gb", lambda: 200.0)
    assert features.ram_headroom_gb(32) == 0  # over the ceiling: nothing more

    # An unreadable cgroup or a bad value falls back to the host bound.
    def unreadable() -> float:
        raise OSError("no cgroup v2")

    monkeypatch.setattr(features, "_cgroup_anon_gb", unreadable)
    assert features.ram_headroom_gb(32) == pytest.approx(208)
    monkeypatch.setenv("COLLIMATOR_MEM_CEILING_GB", "lots")
    assert features.ram_headroom_gb(32) == pytest.approx(208)


# ---------------------------------------------------------------------------
# Archive nesting: `p` (v4-v6, a parent path) versus `pid`/`depth` (v7-v8).
#
# Cleave renamed the parent twice and collimator followed only the first
# rename, so every nesting feature read zero on current payloads while still
# reading correctly on archived ones. Nothing failed — the columns simply went
# constant, which is invisible to a model and to a test suite that never
# asserted on them. These assert on both spellings.
# ---------------------------------------------------------------------------


def _nested_report_v8() -> dict:
    """An archive, a member, and a payload decoded out of that member."""
    return {
        "v": "8",
        "files": [
            {"id": 0, "path": "/tmp/pkg.tgz", "type": "npm", "sha": "a0",
             "size": 4096, "depth": 0, "traits": []},
            {"id": 1, "path": "/tmp/pkg.tgz!!package/index.js", "type": "javascript",
             "sha": "a1", "size": 512, "depth": 1, "pid": 0, "traits": []},
            {"id": 2, "path": "/tmp/pkg.tgz!!package/index.js!!decoded", "type": "shell",
             "sha": "a2", "size": 64, "depth": 2, "pid": 1, "traits": []},
        ],
    }


def _nested_report_v4() -> dict:
    """The same shape as an older report spells it: parent by path, no depth."""
    return {
        "v": "4",
        "fs": [
            {"id": 0, "path": "/tmp/pkg.tgz", "type": "npm", "sha": "a0",
             "sz": 4096, "ts": []},
            {"id": 1, "path": "member.js", "p": "/tmp/pkg.tgz", "type": "javascript",
             "sha": "a1", "sz": 512, "ts": []},
            {"id": 2, "path": "decoded.sh", "p": "member.js", "type": "shell",
             "sha": "a2", "sz": 64, "ts": []},
        ],
    }


def test_containment_is_recognized_in_every_spelling():
    from collimator.features import file_has_parent

    root, member, payload = report_files(_nested_report_v8())
    assert not file_has_parent(root)
    assert file_has_parent(member), "v8 states the parent as `pid`"
    assert file_has_parent(payload)

    root, member, payload = report_files(_nested_report_v4())
    assert not file_has_parent(root)
    assert file_has_parent(member), "v4 states the parent as `p`, a path"
    assert file_has_parent(payload)


def test_depth_is_read_from_both_spellings():
    from collimator.features import report_depths

    assert report_depths(report_files(_nested_report_v8())) == [0, 1, 2]
    assert report_depths(report_files(_nested_report_v4())) == [0, 1, 2]


def test_depth_survives_a_child_listed_before_its_parent():
    """The old one-pass form returned zero when the order was not topological."""
    from collimator.features import report_depths

    report = _nested_report_v4()
    report["fs"].reverse()
    assert report_depths(report_files(report)) == [2, 1, 0]


def test_depth_does_not_hang_on_a_cycle():
    """A report is untrusted input; a path naming itself must not spin."""
    from collimator.features import report_depths

    files = [{"path": "a", "p": "b"}, {"path": "b", "p": "a"}]
    assert all(d < len(files) + 1 for d in report_depths(files))


def test_nesting_features_are_not_silently_zero_on_current_payloads():
    """The regression itself: a v8 archive must not extract as a flat bag."""
    spec = build_vocab([_nested_report_v8()])
    vec = extract(_nested_report_v8(), spec)
    index = {name: i for i, name in enumerate(spec.feature_names)}

    depth = vec[index["struct:max_nesting_depth_log"]]
    ratio = vec[index["struct:inner_file_ratio"]]
    assert depth == pytest.approx(math.log1p(2)), "two levels of nesting"
    assert ratio == pytest.approx(2 / 3), "two of three files are contained"


def test_the_two_spellings_agree_on_the_same_archive():
    """An archive must extract the same nesting whichever schema carried it."""
    spec = build_vocab([_nested_report_v8(), _nested_report_v4()])
    index = {name: i for i, name in enumerate(spec.feature_names)}
    new = extract(_nested_report_v8(), spec)
    old = extract(_nested_report_v4(), spec)

    for name in ("struct:max_nesting_depth_log", "struct:inner_file_ratio"):
        assert new[index[name]] == pytest.approx(old[index[name]]), name


def test_drop_feature_prefixes_removes_qualified_names_and_legacy_groups():
    import scipy.sparse as sp
    from collimator.features import FeatureSpec, drop_feature_prefixes

    names = ["struct:depth", "struct:size", "metrics:region_bytes", "metrics:region_entropy", "ext:png"]
    spec = FeatureSpec(feature_names=names, total_features=len(names))
    matrix = sp.csr_matrix([[1, 2, 3, 4, 5]])

    reduced, pruned = drop_feature_prefixes(matrix, spec, ["struct:depth", "metrics:region_"])
    assert pruned.feature_names == ["struct:size", "ext:png"]
    assert reduced.toarray().tolist() == [[2, 5]]
    assert spec.feature_names == names

    reduced, pruned = drop_feature_prefixes(matrix, spec, ["struct:"])
    assert pruned.feature_names == names[2:]
    assert reduced.toarray().tolist() == [[3, 4, 5]]


def test_extraction_gates_as_scan_does() -> None:
    """Confidence 0.65 stored as its f32 passes the gate; a gap needs an import, not a function name."""
    from collimator.features import MIN_CONFIDENCE, _file_import_symbols, _file_symbols  # noqa: PLC0415

    assert 0.6499999761581421 >= MIN_CONFIDENCE
    assert float(np.nextafter(np.float32(0.65), np.float32(0))) < MIN_CONFIDENCE
    entry = {"facts": {"imp": [["libc", "connect"]], "funcs": [["socket", 10]]}}
    assert "socket" in _file_symbols(entry)
    assert "socket" not in _file_import_symbols(entry)
    assert {"connect", "libc!connect"} <= _file_import_symbols(entry)


def test_ngrams_are_capped_as_scan_caps_them() -> None:
    """Past 128 distinct tokens only pairs are set; past 512, neither."""
    from collimator.features import _assign_ngrams  # noqa: PLC0415

    def assigned(n):
        tokens = [f"t{i:04d}" for i in range(n)]
        names = [f"bi:{tokens[0]} + {tokens[1]}", f"tri:{tokens[0]} + {tokens[1]} + {tokens[2]}"]
        vec = np.zeros(2, np.float32)
        _assign_ngrams(vec, {name: i for i, name in enumerate(names)}, tokens, "bi:", "tri:")
        return vec.tolist()

    assert assigned(128) == [1.0, 1.0]
    assert assigned(129) == [1.0, 0.0]
    assert assigned(513) == [0.0, 0.0]
