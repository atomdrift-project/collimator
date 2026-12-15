"""Keyword discovery must use training documents and survive spec round trips."""

import json
from dataclasses import asdict, replace

import numpy as np
import pytest

from collimator import data, features as f


@pytest.fixture(autouse=True)
def config(monkeypatch):
    for key in ("RULE_KEYWORDS", "DESCRIPTION_KEYWORDS", "DISABLE_FEATURE_GROUPS",
                "FULL_RULE_KEYWORDS", "RULE_DESCRIPTION_KEYWORDS", "CONTEXT_KEYWORDS",
                "ALLOWED_FEATURES_FILE"):
        monkeypatch.delenv(f"COLLIMATOR_{key}", raising=False)
    monkeypatch.setenv("COLLIMATOR_KEYWORD_MIN_FREQ", "1")
    f.feature_config_from_env.cache_clear()
    f.allowed_features.cache_clear()
    yield
    f.feature_config_from_env.cache_clear()
    f.allowed_features.cache_clear()


def report(relative="curl_download_post", desc="Download via HTTP POST", conf=1.0):
    return {"files": [{"type": "python", "traits": [
        {"id": f"micro-behaviors/network::{relative}",
         "desc": desc, "conf": conf, "crit": 2},
    ]}]}


def _serve_reports(monkeypatch, fetch):
    """Serve ``fetch``'s reports to both readers: the whole-batch one and the bounded stream."""
    monkeypatch.setattr(data, "fetch_cleave_results", fetch)
    monkeypatch.setattr(data, "iter_cleave_results",
                        lambda db, ids, **_kw: iter(fetch(db, ids).items()))


def test_sources_are_separate_and_extract_without_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    monkeypatch.setenv("COLLIMATOR_DESCRIPTION_KEYWORDS", "1")
    spec = f.build_vocab([report()], n_workers=1)
    assert spec.keyword_vocabs == {
        "ruleword": ["curl", "download", "post"],
        "descword": ["download", "http", "post", "via"],
    }
    assert spec.abi_version == spec.version == 22
    assert spec.base_feature_abi == 20
    path = tmp_path / "spec.json"
    spec.save(path)
    monkeypatch.delenv("COLLIMATOR_RULE_KEYWORDS")
    monkeypatch.delenv("COLLIMATOR_DESCRIPTION_KEYWORDS")
    f.feature_config_from_env.cache_clear()
    loaded = f.FeatureSpec.load(path)
    np.testing.assert_array_equal(f.extract(report(), spec), f.extract(report(), loaded))
    vec = f.extract(report(), loaded)
    for name in ("ruleword:curl", "descword:http"):
        assert vec[loaded.feature_names.index(name)] == 1
    changed = f.extract(report("wget_upload", "Upload via FTP"), loaded)
    assert changed[loaded.feature_names.index("ruleword:curl")] == 0
    assert changed[loaded.feature_names.index("descword:http")] == 0


def test_frequency_is_per_document_not_per_finding_or_archive_member(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    monkeypatch.setenv("COLLIMATOR_KEYWORD_MIN_FREQ", "2")
    monkeypatch.setenv("COLLIMATOR_KEYWORD_VOCAB_MAX", "2")
    repeated = report("rare_rare_common")
    repeated["files"] *= 5
    spec = f.build_vocab([repeated, report("zebra_common_alpha"), report("alpha_zebra")], 1)
    # All three have frequency 2. Lexical ties, then cap; repeated rare loses.
    assert spec.keyword_vocabs["ruleword"] == ["alpha", "common"]


def test_keyword_family_allowlist_keeps_discovery_bounded_and_base_filter_exact(monkeypatch, tmp_path):
    pin = tmp_path / "allow.json"
    pin.write_text(json.dumps(["agg:notable_findings_log", "ruleword:*", "descword:http", "fullword:*"]))
    monkeypatch.setenv("COLLIMATOR_ALLOWED_FEATURES_FILE", str(pin))
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    monkeypatch.setenv("COLLIMATOR_DESCRIPTION_KEYWORDS", "1")
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORD_VOCAB_MAX", "2")
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORD_MIN_FREQ", "2")
    f.feature_config_from_env.cache_clear()
    spec = f.build_vocab([report("alpha_beta_rare"), report("alpha_beta_gamma")], 1)
    assert spec.keyword_vocabs == {"ruleword": ["alpha", "beta"], "descword": ["http"]}
    assert spec.feature_names == ["agg:notable_findings_log", "ruleword:alpha", "ruleword:beta", "descword:http"]
    # An allowlist wildcard alone cannot enable another keyword source.
    assert "fullword" not in spec.keyword_vocabs
    assert all("*" not in name for name in spec.feature_names)


@pytest.mark.parametrize("desc", [None, "", "  ", 7])
def test_missing_description_preserves_other_keywords(monkeypatch, desc, caplog):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    monkeypatch.setenv("COLLIMATOR_DESCRIPTION_KEYWORDS", "1")
    mixed = report(desc=desc)
    mixed["files"][0]["traits"].extend(report("valid_trait", "Valid description")["files"][0]["traits"])
    with caplog.at_level("INFO", logger="collimator.features"):
        spec = f.build_vocab([mixed, report(desc=desc)], 1)
    assert spec.keyword_vocabs == {
        "ruleword": ["curl", "download", "post", "trait", "valid"],
        "descword": ["description", "valid"],
    }
    assert "2 reports have a finding with missing/invalid description text" in caplog.text
    # Below-confidence findings don't contribute either source.
    spec = f.build_vocab([report(desc=desc, conf=0.1)], 1)
    assert spec.keyword_vocabs == {"ruleword": [], "descword": []}


@pytest.mark.parametrize("desc", [None, "", "  ", 7])
def test_missing_description_is_zero_at_prediction(monkeypatch, tmp_path, desc):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    monkeypatch.setenv("COLLIMATOR_DESCRIPTION_KEYWORDS", "1")
    spec = f.build_vocab([report()], 1)
    path = tmp_path / "spec.json"
    spec.save(path)
    loaded = f.FeatureSpec.load(path)
    vec = f.extract(report(desc=desc), loaded)
    assert vec[loaded.feature_names.index("ruleword:curl")] == 1
    for i, name in enumerate(loaded.feature_names):
        if name.startswith("descword:"):
            assert vec[i] == 0


def test_pruning_description_columns_removes_description_dependency(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    monkeypatch.setenv("COLLIMATOR_DESCRIPTION_KEYWORDS", "1")
    spec = f.build_vocab([report()], 1)
    names = [name for name in spec.feature_names if not name.startswith("descword:")]
    pruned = replace(spec, feature_names=names, total_features=len(names))
    vec = f.extract(report(desc=None), pruned)
    assert vec[names.index("ruleword:curl")] == 1


def test_legacy_fields_tokenization_and_leaf_fallback():
    files = [{"ts": [{"i": "taxonomy/path/CURL-download_post2", "d": "HTTP POST",
                       "c": 1.0, "l": 2}]}]
    assert f._report_keywords(files, ("ruleword", "descword")) == {
        "ruleword": {"curl", "download", "post2"}, "descword": {"http", "post"},
    }
    assert f._keyword_words("curl_download-post + 123 x") == {"curl", "download", "post"}


def test_db_discovery_reads_only_supplied_training_ids(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    calls = []
    def fetch(_db, ids):
        calls.extend(ids)
        return {rid: {"cleave_result": json.dumps(report("benign" if rid == 1 else "malicious"))}
                for rid in ids}
    _serve_reports(monkeypatch, fetch)
    monkeypatch.setattr(f, "_build_vocab_from_db", lambda *a, **kw: f.FeatureSpec())
    spec = f.build_vocab_from_db("unused", [(1, 0), (2, 1)], n_workers=1)
    assert calls == [1, 2]
    assert spec.keyword_vocabs["ruleword"] == ["benign", "malicious"]


def test_allowlist_and_group_disable(monkeypatch, tmp_path):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    path = tmp_path / "allow.json"
    path.write_text(json.dumps(["agg:max_crit", "ruleword:curl"]))
    monkeypatch.setenv("COLLIMATOR_ALLOWED_FEATURES_FILE", str(path))
    spec = f.build_vocab([report()], 1)
    assert spec.keyword_vocabs == {"ruleword": ["curl"]}
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "ruleword")
    f.feature_config_from_env.cache_clear()
    disabled = f.build_vocab([report()], 1)
    assert disabled.keyword_vocabs == {}
    assert disabled.abi_version == f.MODEL_ABI_VERSION


def test_config_identity_and_default_cap(monkeypatch):
    before = asdict(f.feature_config_from_env())
    assert before["keyword_vocab_max"] == 10000
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    f.feature_config_from_env.cache_clear()
    assert before != asdict(f.feature_config_from_env())


def test_keywords_read_findings_independent_of_fact_profile():
    profile = f._fact_profile_manifest()["id"]
    f.check_fact_profile(profile, ["ruleword:curl", "descword:download", "fullword:network",
                                 "ruletextword:network", "contextword:curl"])


def encode_z85(raw):
    alphabet = "".join(f._Z85_DIGITS)
    result = ""
    for start in range(0, len(raw), 4):
        chunk = raw[start:start + 4]
        value = int.from_bytes(chunk.ljust(4, b"\0"), "big")
        digits = ""
        for _ in range(5):
            digits = alphabet[value % 85] + digits
            value //= 85
        result += digits[:5 if len(chunk) == 4 else len(chunk) + 1]
    return result


def test_context_decode_matches_cleave_formats_and_partial_tails():
    assert f._decode_context_window({"a": 56, "l": 7, "t": "café\0"}) == "café\0".encode()
    assert f._decode_context_window({"b": "HelloWorld"}) == bytes.fromhex("864fd26fb559f75b")
    for length in range(261):
        raw = bytes((i * 37 ^ 0xa5) % 256 for i in range(length))
        assert f._decode_context_window({"b": encode_z85(raw)}) == raw
        text = "".join(chr(byte or 256) for byte in raw)
        assert f._decode_context_window({"s": text}) == raw


@pytest.mark.parametrize("window", [{}, {"b": "a"}, {"b": "#####"}, {"b": "ab\"cd"},
    {"s": "x", "b": "aa"}, {"s": "x", "t": "x"}, {"t": 2},
    {"s": "\0"}, {"s": "\u0101"}, {"s": 2}])
def test_invalid_context_is_rejected_only_when_used(window):
    with pytest.raises(ValueError):
        f._report_keywords([{"ctx": [window]}], ("contextword",))
    assert f._report_keywords([{"ctx": [window]}], ("fullword",)) == {"fullword": set()}


def test_full_hierarchy_pooling_and_decoded_context_roundtrip(monkeypatch, tmp_path):
    for key in ("FULL_RULE_KEYWORDS", "RULE_DESCRIPTION_KEYWORDS", "CONTEXT_KEYWORDS"):
        monkeypatch.setenv("COLLIMATOR_" + key, "1")
    item = report()
    raw = b"curl FETCH_token 123 x\xff caf\xc3\xa9"
    item["files"][0]["ctx"] = [{"ln": 0, "s": "".join(chr(b or 256) for b in raw),
                                "notes": "neverlearnannotation"}]
    spec = f.build_vocab([item], 1)
    assert spec.abi_version == 23
    assert spec.base_feature_abi == 20
    assert spec.keyword_vocabs == {
        "fullword": ["behaviors", "curl", "download", "micro", "network", "post"],
        "ruletextword": ["behaviors", "curl", "download", "http", "micro", "network", "post", "via"],
        "contextword": ["caf", "curl", "fetch", "token"],
    }
    before = f.extract(item, spec)
    item["files"][0]["ctx"] = [{"ln": 0, "b": encode_z85(raw)}] * 3
    path = tmp_path / "spec.json"
    spec.save(path)
    for key in ("FULL_RULE_KEYWORDS", "RULE_DESCRIPTION_KEYWORDS", "CONTEXT_KEYWORDS"):
        monkeypatch.delenv("COLLIMATOR_" + key)
    f.feature_config_from_env.cache_clear()
    np.testing.assert_array_equal(before, f.extract(item, f.FeatureSpec.load(path)))
    item["files"][0]["ctx"] = [{"a": 0, "l": 1, "t": raw.decode("utf-8", errors="replace")}]
    np.testing.assert_array_equal(before, f.extract(item, f.FeatureSpec.load(path)))
    # Missing descriptions preserve hierarchy words; missing context stays zero.
    vec = f.extract(report(desc=None), spec)
    assert vec[spec.feature_names.index("ruletextword:network")] == 1
    assert vec[spec.feature_names.index("ruletextword:http")] == 0
    assert vec[spec.feature_names.index("contextword:curl")] == 0


@pytest.mark.parametrize("source,flag", [("fullword", "FULL_RULE_KEYWORDS"),
    ("ruletextword", "RULE_DESCRIPTION_KEYWORDS"), ("contextword", "CONTEXT_KEYWORDS")])
def test_extended_discovery_uses_only_train_documents(monkeypatch, source, flag):
    monkeypatch.setenv("COLLIMATOR_" + flag, "1")
    monkeypatch.setenv("COLLIMATOR_KEYWORD_MIN_FREQ", "2")
    calls = []
    def fetch(_db, ids):
        calls.extend(ids)
        return {rid: {"cleave_result": {"files": [{"ctx": [{"s": "common rare" if rid == 1 else "common"}],
            "traits": [{"id": "common::rare" if rid == 1 else "common::common", "conf": 1}]}]}}
                for rid in ids}
    _serve_reports(monkeypatch, fetch)
    monkeypatch.setattr(f, "_build_vocab_from_db", lambda *a, **kw: f.FeatureSpec())
    spec = f.build_vocab_from_db("unused", [(1, 0), (2, 1)], n_workers=1)
    assert calls == [1, 2]
    assert spec.keyword_vocabs == {source: ["common"]}


def _keyword_rows(count):
    """Rows whose reports differ by id, some with an empty or missing description."""
    items = {}
    for rid in range(1, count + 1):
        item = report("benign" if rid % 2 else "malicious")
        if rid % 7 == 0:
            for finding in item["files"][0]["traits"]:
                finding.pop("desc")
        items[rid] = {"cleave_result": json.dumps(item)}
    return items


def test_parallel_keyword_counts_equal_the_serial_stream(monkeypatch):
    """Batching, ordering and worker count cannot change a document-frequency count."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager

    for key in ("RULE_KEYWORDS", "DESCRIPTION_KEYWORDS", "FULL_RULE_KEYWORDS"):
        monkeypatch.setenv("COLLIMATOR_" + key, "1")
    f.feature_config_from_env.cache_clear()
    items = _keyword_rows(23)
    _serve_reports(monkeypatch, lambda _db, ids: {rid: items[rid] for rid in ids})
    monkeypatch.setattr(f, "_KEYWORD_BATCH_ROWS", 4)
    monkeypatch.setattr(f, "_memory_budgeted_unordered_iter",
                        lambda pool, fn, tasks, *, n_workers: pool.map(fn, tasks))

    @contextmanager
    def threads(workers, **_kwargs):
        with ThreadPoolExecutor(workers) as pool:
            yield pool
    monkeypatch.setattr(f, "_feature_worker_pool", threads)
    sources = f._keyword_sources()
    expected = {source: f.collections.Counter() for source in sources}
    for _ in f._count_keyword_reports(items.values(), expected):
        pass
    rows = [(rid, 0) for rid in items]
    assert {s: dict(c) for s, c in f.count_keyword_documents("db", rows, sources, 1).items()} \
        == {s: dict(c) for s, c in expected.items()}
    parallel = f.count_keyword_documents("db", rows, sources, 6)
    assert {s: dict(c) for s, c in parallel.items()} == {s: dict(c) for s, c in expected.items()}
    assert list(parallel) == list(sources)
    # 23 rows, of which 7, 14 and 21 carry no description: the counts are real, not empty.
    assert expected["descword"]["http"] == 20
    assert (expected["ruleword"]["benign"], expected["ruleword"]["malicious"]) == (12, 11)


def test_keyword_counting_over_no_rows_is_empty(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    f.feature_config_from_env.cache_clear()
    counts = f.count_keyword_documents("db", [], f._keyword_sources(), 8)
    assert counts == {"ruleword": f.collections.Counter()}


def _scan_fixture(monkeypatch):
    """Synthetic sample with both classes, run through the fused vocabulary scans."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager

    monkeypatch.setenv("COLLIMATOR_SYMBOL_VOCAB", "1")
    monkeypatch.setenv("COLLIMATOR_TIERED_CRIT_QUADGRAMS", "1")
    monkeypatch.setenv("COLLIMATOR_EXTENDED_METRICS", "1")
    monkeypatch.setenv("COLLIMATOR_ATTACK_CODE_NGRAMS", "1")
    f.feature_config_from_env.cache_clear()
    def synthetic(rid):
        traits = [{"id": f"objectives/evasion::hide_{rid % 3}", "desc": "hides", "conf": 1.0, "crit": 4,
                   "atk": f"T10{rid % 3}", "mbc": f"B000{rid % 2}"},
                  {"id": "objectives/c2::beacon", "desc": "beacons", "conf": 1.0, "crit": 4,
                   "atk": "T1071", "mbc": "B0030"},
                  {"id": "objectives/impact::wipe", "desc": "wipes", "conf": 1.0, "crit": 5,
                   "atk": "T1485", "mbc": "B0020"}]
        return {"cleave_result": json.dumps({"files": [{"type": "python", "traits": traits}]})}
    items = {rid: synthetic(rid) for rid in range(1, 31)}
    _serve_reports(monkeypatch, lambda _db, ids: {rid: items[rid] for rid in ids})
    monkeypatch.setattr(f, "_ranked_tiered_tokens", lambda *a, **k: ("a", "b", "c", "d"))
    monkeypatch.setattr(f, "_memory_budgeted_unordered_iter",
                        lambda pool, fn, tasks, *, n_workers: pool.map(fn, tasks))

    @contextmanager
    def threads(workers, **_kwargs):
        with ThreadPoolExecutor(workers) as pool:
            yield pool
    monkeypatch.setattr(f, "_feature_worker_pool", threads)
    monkeypatch.setattr(f, "_MIN_POOL_ROWS", 0)
    return [(rid, rid % 2) for rid in items]


class _Counts:
    def __init__(self):
        self.applied = []

    def group_combinations(self, family, tokens, order, *, n=1):
        self.applied.append((family, order, tuple(tokens), n))


def test_fused_vocabulary_scans_do_not_depend_on_batching_or_workers(monkeypatch):
    rows = _scan_fixture(monkeypatch)
    flags = dict(metrics=True, crit=True, attack=True, symbols=True)
    results, counts = {}, {}
    for batch, workers in ((7, 1), (4, 6), (500, 3)):
        monkeypatch.setattr(f, "_VOCAB_SCAN_BATCH_ROWS", batch)
        counts[(batch, workers)] = _Counts()
        results[(batch, workers)] = f.run_vocab_scans("db", rows, flags, workers, counts[(batch, workers)])
    first = results[(7, 1)]
    assert all(result == first for result in results.values())
    assert first["crit_uni"] and first["crit_bi"] and first["crit_bi_benign"]
    assert first["atk_bi"] and first["atk_tri"] and first["mbc_bi"] and first["mbc_bi_benign"]
    # Tiered quadgrams reach the shared count as one token set per malware row, in sampled-row order.
    applied = counts[(7, 1)].applied
    assert len(applied) == sum(label == 1 for _, label in rows)
    assert all(family == "tiered_quadgram" and order == 4 and n == 1 for family, order, _, n in applied)
    assert all(c.applied == applied for c in counts.values())


def test_disabled_scans_are_not_run(monkeypatch):
    rows = _scan_fixture(monkeypatch)
    flags = dict(metrics=False, crit=False, attack=False, symbols=False)
    counts = _Counts()
    merged = f.run_vocab_scans("db", rows, flags, 4, counts)
    assert all(not table for table in merged.values()) and counts.applied == []


def _fold_items(count):
    return {rid: {"cleave_result": json.dumps(report(f"curl_{rid % 5}_post{rid % 3}"))}
            for rid in range(1, count + 1)}


def test_shared_keyword_counts_equal_independent_counts_and_are_reused(monkeypatch, tmp_path):
    """Fold A, fold B and production read one count per fold; a cohort is counted once."""
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    monkeypatch.setenv("COLLIMATOR_DESCRIPTION_KEYWORDS", "1")
    f.feature_config_from_env.cache_clear()
    items = _fold_items(40)
    fetched = []

    def fetch(_db, ids):
        fetched.extend(ids)
        return {rid: items[rid] for rid in ids}
    _serve_reports(monkeypatch, fetch)
    sources = f._keyword_sources()
    rows = [(rid, rid % 2) for rid in items]
    folds = [rid % 2 for rid in items]
    fold_rows = {k: [r for r, fold in zip(rows, folds) if fold == k] for k in (0, 1)}
    shared = tmp_path / "shared"

    def counts(selected, selected_folds):
        got = f._shared_keyword_counts("db", selected, selected_folds, sources, 1, shared)
        return {s: dict(c) for s, c in got.items()}
    independent = lambda selected: {s: dict(c) for s, c in f.count_keyword_documents("db", selected, sources, 1).items()}

    fold_a = counts(fold_rows[1], [1] * len(fold_rows[1]))      # fold A trains on fold-1 rows
    fold_b = counts(fold_rows[0], [0] * len(fold_rows[0]))
    assert fold_a == independent(fold_rows[1]) and fold_b == independent(fold_rows[0])
    counted = len(fetched)
    prod = counts(rows, folds)                                   # production: both folds
    assert fetched[counted:] == []  # production reads nothing: both of its folds are published
    assert prod == independent(rows)
    assert list(shared.glob("*/keywords.json")) and len(list(shared.glob("*/keywords.json"))) == 2


def test_shared_keyword_counts_reject_non_training_folds(monkeypatch, tmp_path):
    monkeypatch.setenv("COLLIMATOR_RULE_KEYWORDS", "1")
    f.feature_config_from_env.cache_clear()
    with pytest.raises(ValueError, match="folds 0 or 1"):
        f._shared_keyword_counts("db", [(1, 0)], [None], f._keyword_sources(), 1, tmp_path)


def test_keyword_counts_stream_archives_in_bounded_pieces_and_recycled_workers(monkeypatch, tmp_path):
    """Real processes, restarted after every batch, decoding two member files at a time:
    the same counts as one pass over every report decoded whole."""
    from tests.test_bounded_fetch import _corpus  # noqa: PLC0415

    for key in ("RULE_KEYWORDS", "DESCRIPTION_KEYWORDS", "FULL_RULE_KEYWORDS"):
        monkeypatch.setenv("COLLIMATOR_" + key, "1")
    f.feature_config_from_env.cache_clear()
    try:
        path, ids, by_id = _corpus(tmp_path)
        rows = [(rid, by_id[rid]) for rid in ids]
        sources = f._keyword_sources()
        expected = {source: f.collections.Counter() for source in sources}
        for _ in f._count_keyword_reports(data.fetch_cleave_results(path, ids).values(), expected):
            pass
        assert sum(sum(c.values()) for c in expected.values()) > 0
        monkeypatch.setenv("COLLIMATOR_FETCH_MAX_FILES", "2")
        monkeypatch.setattr(f, "_KEYWORD_BATCH_ROWS", 3)
        monkeypatch.setattr(f, "_MIN_POOL_ROWS", 0)
        monkeypatch.setattr(f, "_KEYWORD_TASKS_PER_WORKER", 1)
        counted = f.count_keyword_documents(path, rows, sources, 2)
        assert {s: dict(c) for s, c in counted.items()} == {s: dict(c) for s, c in expected.items()}
    finally:
        f.feature_config_from_env.cache_clear()
