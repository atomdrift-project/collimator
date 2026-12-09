"""Regression coverage for production score identity and frozen test decisions."""

import copy
from contextlib import nullcontext
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import lightgbm as lgb
import numpy as np
import pytest
import scipy.sparse as sp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import azoth_calibrate_ensemble as calibrate
import azoth_fit_package_findings as package_fit
import azoth_oof_score as oof
import azoth_policy_global_metrics as global_metrics
import azoth_route_policy_eval as policy_eval
import azoth_route_policy_search as search
import azoth_stacker_experiment as stacker
import convert_bundle_to_onnx as convert
import stage_azoth_runtime_bundle as stage
import validate_azoth_bundle as validate
from collimator import bundle, cache_identity, data, export, features, logodds, model, model_bounds, policy, route_prune, train
from collimator.thresholds import _inspect


def test_package_report_augmentation_requires_distinct_training_archives(tmp_path):
    known = "ab" * 32
    record = json.dumps({"files": [{"sha": known}]}) + "\n"
    path = tmp_path / "reports.jsonl"
    path.write_text(record)
    digests = []
    assert list(package_fit.augmentation_reports((path,), {known: 1}, digests)) == [(json.loads(record), 1)]
    assert digests == [hashlib.sha256(record.encode()).hexdigest()]
    with pytest.raises(ValueError, match="outside the validated training rows"):
        list(package_fit.augmentation_reports((path,), {"cd" * 32: 1}, []))
    with pytest.raises(ValueError, match="duplicate archive augmentation"):
        list(package_fit.augmentation_reports((path, path), {known: 1}, []))


def test_package_training_seed_binds_native_model_and_feature_order(tmp_path):
    names = ["script:file_count", "script:with_facts"]
    spec = features.FeatureSpec.package_findings(names)
    matrix = np.zeros((8, spec.total_features), dtype=np.float32)
    matrix[:, -1] = np.arange(len(matrix))
    original = lgb.train({"objective": "binary", "min_data_in_leaf": 1, "num_threads": 1, "verbosity": -1},
                         lgb.Dataset(matrix, label=[0] * 4 + [1] * 4), num_boost_round=1)
    package_fit.write_bundle(original, spec, tmp_path)
    saved = package_fit.write_package_provenance(tmp_path)
    seed, fingerprint = package_fit.load_training_seed(tmp_path, spec)
    assert fingerprint == saved["native_model_sha256"]
    np.testing.assert_array_equal(seed.predict(matrix), original.predict(matrix))

    with pytest.raises(ValueError, match="different package feature layout"):
        package_fit.load_training_seed(tmp_path, features.FeatureSpec.package_findings(names[::-1]))
    with (tmp_path / "model.txt").open("a") as handle:
        handle.write("\n")
    with pytest.raises(ValueError, match="native seed does not match"):
        package_fit.load_training_seed(tmp_path, spec)


def test_calibration_fingerprints_preserve_selected_labels_order_and_missing_rows(monkeypatch):
    class Connection:
        def execute(self, sql, params):
            assert sql.startswith('SELECT s.id, s.xmin::text, v.digest FROM samples s')
            assert 'JOIN verdicts v ON v.sample_id = s.id AND v.scanner_id = %s' in sql
            assert 'v.detail IS NOT NULL' in sql and 'cleave_result' not in sql
            assert params == (calibrate.data.ATOMSCAN, [3, 1, 2])
            return [(1, '111', b'\xaa'), (3, '333', None)]
    monkeypatch.setattr(calibrate.data, '_is_pg', lambda db: True)
    monkeypatch.setattr(calibrate.data, '_connect', lambda *a, **kw: nullcontext(Connection()))
    result = calibrate._capture_row_fingerprints('pg', [(3, 1), (1, 0), (2, 1)])
    assert result[0].tobytes() == cache_identity.evaluation_row_digest([3, '333', None, 'bad'])
    assert result[1].tobytes() == cache_identity.evaluation_row_digest([1, '111', 'aa', 'good'])
    assert result[2].tobytes() == bytes(32)


def test_calibration_audit_excludes_rows_changed_during_prediction(monkeypatch, tmp_path):
    before = np.array([b'a'*32, b'b'*32, bytes(32)], dtype='V32')
    after = np.array([b'a'*32, b'x'*32, bytes(32)], dtype='V32')
    monkeypatch.setattr(calibrate, '_capture_row_fingerprints', lambda *args: after)
    monkeypatch.setattr(calibrate.cache_identity, 'model_revision', lambda root: 'weights')
    monkeypatch.setattr(calibrate.cache_identity, 'code_revision', lambda stage: 'code')
    (tmp_path/'feature_spec.json').write_text('{}')
    fields = calibrate._score_audit_fields('pg', [(1, 1), (2, 0), (3, 1)], before, tmp_path)
    assert fields['audit_stable_rows'].tolist() == [True, False, False]
    assert fields['audit_row_ids'].tolist() == [1, 2, 3]
    assert fields['audit_labels'].tolist() == [1, 0, 1]
    assert str(fields['audit_model_revision']) == 'weights'
    assert calibrate._score_audit_fields('sqlite', [], None, tmp_path) == {}


@pytest.mark.parametrize('threshold', [1., float(np.nextafter(np.float32(1), np.float32(np.inf))),
                                       .90000002])
def test_diagnostic_or_rules_match_runtime_at_float32_boundaries(threshold):
    labels = np.array([0, 1, 1])
    scores = {'general': np.array([np.nan, 1., .9], dtype=np.float32)}
    thresholds = {'general': threshold}
    expected = policy.margin(scores, {'thresholds': thresholds}, len(labels)) >= 0
    metrics = policy_eval._deployed_or_metrics(scores, labels, thresholds)
    assert metrics['tp'] == int((expected & (labels == 1)).sum())
    assert metrics['fp'] == int((expected & (labels == 0)).sum())
    hit, _ = stacker._apply_or_rule(scores, thresholds, np.ones(len(labels), dtype=bool))
    np.testing.assert_array_equal(hit, expected)


def test_conjunction_requires_all_scores_and_prunes_the_whole_group():
    decision = {"thresholds": {"general": .95}, "conjunctions": [{"filetypes/whl": .75, "filegroups/check": .2}]}
    scores = {"general": np.array([.1, .1, .1, .99], dtype=np.float32),
              "filetypes/whl": np.array([.8, .8, .7, 0], dtype=np.float32),
              "filegroups/check": np.array([.2, np.nan, .3, 0], dtype=np.float32)}
    np.testing.assert_array_equal(policy.margin(scores, decision, 4) >= 0, [True, False, False, True])
    assert not search._looser_than_anchor(decision, {"general": .9, "filetypes/whl": .7})
    assert search._looser_than_anchor(decision, {"general": .9})
    route_prune._scrub_members(decision, frozenset({"filegroups/check"}))
    np.testing.assert_array_equal(policy.margin(scores, decision, 4) >= 0, [False, False, False, True])


def test_looser_than_anchor_treats_null_inactive_cuts_as_never_firing():
    # Inactive routes (None in log-odds cut space) never fire and must neither raise nor count as looser.
    assert not search._looser_than_anchor({"thresholds": {"general": None}}, {})
    assert not search._looser_than_anchor(
        {"thresholds": {"general": None, "filetypes/whl": 8.0}},
        {"filetypes/whl": 7.5},
    )
    assert search._looser_than_anchor(
        {"thresholds": {"general": None, "filetypes/whl": 6.0}},
        {"filetypes/whl": 7.5},
    )
    assert search._looser_than_anchor(
        {"thresholds": {"filetypes/whl": 8.0}},
        {"filetypes/whl": None},
    )


def score_table():
    return {
        "row_ids": np.arange(6), "labels": np.array([1, 0, 1, 0, 1, 0]),
        "file_types": np.array(["vsix"] * 6), "file_groups": np.array(["archive"] * 6),
        "sha_bucket": np.array([0, 31, 32, 63, 64, 255], dtype=np.uint8),
        "route_names": np.array(["general", "filetypes/vsix"]),
        "route_kinds": np.array(["general", "filetype"]),
        "logits": np.array([[.2, .1, .9, .2, .99, .01], [.51, .1, .9, .3, 1, 0]], dtype=np.float32),
        "score_space": np.asarray("raw"),
    }


def decision(level=25, threshold=.727):
    return {"level": level, "hostile": {"best": {"thresholds": {"filetypes/vsix": threshold}}}}


def config_and_policy():
    config = {"fit_partition": "dev", "score_space": "raw", "levels": [
        {"level": 25, "hostile": {"target_per_million": .25,
                                  "thresholds": {"general": .7, "filetypes/vsix": .727}}},
    ]}
    policies = {"fit_partition": "dev", "score_space": "raw",
                "routes": {"filetypes/vsix": {"levels": [decision()]}}}
    return config, policies


def test_partition_table_keeps_column_order_and_rejects_missing_canonical_partition():
    table = score_table()
    dev = policy.partition_table(table, "dev")
    assert dev["row_ids"].tolist() == [2, 3]
    np.testing.assert_array_equal(dev["logits"], table["logits"][:, [2, 3]])
    assert dev["route_names"].tolist() == table["route_names"].tolist()
    del table["sha_bucket"]
    with pytest.raises(ValueError, match="canonical partitions"):
        policy.partition_table(table, "test")


def test_perfect_ranking_does_not_hide_zero_deployed_recall_or_refit_on_test():
    table = score_table()
    config, policies = config_and_policy()
    before = copy.deepcopy(policies)
    report = policy.report(table, config, policies, level=25)
    entry = report["filetypes"]["vsix"]
    assert report["evaluated_on"] == "test_bucket_only"
    assert entry["n_malware"] == entry["n_benign"] == 1
    assert entry["specialist"]["pr_auc"] == 1
    assert entry["specialist"]["recall_at_25_per_100M"] == 0
    assert entry["ensemble"]["tp"] == 0
    assert entry["ensemble_strategy"] == "deployed_policy"
    assert entry["ensemble_allowed_routes"] == ["filetypes/vsix"]
    # Changing test labels changes measured quality, never selection or thresholds.
    table["labels"][:2] = [0, 1]
    changed = policy.report(table, config, policies, level=25)
    assert changed["filetypes"]["vsix"]["ensemble_strategy"] == "deployed_policy"
    assert changed["filetypes"]["vsix"]["ensemble"]["tp"] == 0
    assert policies == before
    # Training and dev rows never contribute to headline metrics.
    table["labels"][2:] = 0
    assert policy.report(table, config, policies, level=25) == changed


def test_policy_sweep_preserves_stricter_hits_even_with_empty_looser_policy():
    scores = {"filetypes/vsix": np.array([.6, .1, np.nan], dtype=np.float32)}
    levels = [decision(5, .5), {"level": 25, "hostile": {"best": {"thresholds": {}}}}]
    assert (policy.swept_margin(scores, levels, 25, 3) >= 0).tolist() == [True, False, False]
    assert not (policy.swept_margin(scores, levels, 0, 3) >= 0).any()


def test_blend_and_global_gate_use_runtime_decisions_including_missing_inputs():
    scores = {"general": np.array([.9, .1, .9], dtype=np.float32),
              "filetypes/vsix": np.array([.9, .1, np.nan], dtype=np.float32)}
    blend = {"routes": list(scores), "weights": [.5, .5], "intercept": 0., "threshold": .8}
    config, policies = config_and_policy()
    policies["routes"]["filetypes/vsix"]["levels"][0]["hostile"]["best"] = {"blend": blend}
    expected = [True, False, False]
    assert (policy.margin(scores, {"blend": blend}, 3) >= 0).tolist() == expected
    hit, counts = global_metrics._decisions(
        labels=np.array([1, 0, 1]), file_types=np.array(["vsix"] * 3),
        route_names=list(scores), scores=np.array(list(scores.values())),
        config=config, policy=policies, level=25, severity="hostile")
    assert hit.tolist() == expected
    assert counts["filetypes/vsix"] == 1
    del scores["general"]
    assert not (policy.margin(scores, {"blend": blend}, 3) >= 0).any()


def test_first_decision_budget_gate_matches_repeated_runtime_sweeps():
    rng = np.random.default_rng(12)
    file_types = np.array(['vsix'] * 80 + ['fallback'] * 40)
    scores = rng.random((2, len(file_types))).astype(np.float32)
    scores[1, ::9] = np.nan
    config, policies = config_and_policy()
    config['levels'] = [{'level': level, 'hostile': {'thresholds': {'general': threshold}}}
                        for level, threshold in [(0,.95),(25,.8),(50,.5)]]
    policies['routes']['filetypes/vsix']['levels'] = [
        {'level':0,'hostile':{'best':{'thresholds':{'general':.8}}}},
        {'level':25,'hostile':{'best':{'blend':{'routes':['general','filetypes/vsix'],
            'weights':[.5,.5],'intercept':0.,'threshold':.9}}}},
        {'level':50,'hostile':{'best':{'thresholds':{'filetypes/vsix':.4}}}},
    ]
    names = ['general', 'filetypes/vsix']
    first, groups = global_metrics._first_decisions(file_types, names, scores, config, policies)
    for level in [0, 12, 25, 50, 100]:
        expected, counts = global_metrics._decisions(labels=np.zeros(len(file_types)),
            file_types=file_types, route_names=names, scores=scores, config=config,
            policy=policies, level=level, severity='hostile')
        np.testing.assert_array_equal(first <= level, expected)
        assert {name:int(np.sum(first[indices] <= level)) for name,indices in groups.items()} == counts


def test_selected_blend_scores_and_counts_survive_runtime_float_roundtrip():
    rng = np.random.default_rng(17)
    labels = np.tile([0, 1], 100)
    scores = {name: np.clip(.3 + .4 * labels + rng.normal(0, .2, len(labels)), 0, 1).astype(np.float32)
              for name in ("general", "filetypes/vsix")}
    fit = search._fit_learned_blend(scores, labels, tuple(scores))
    assert fit is not None
    candidate = search._blend_candidate_from_fit(
        fit, labels, fp_target=1, target_per_million=10000., total_benign=100)
    assert candidate is not None
    raw = policy.blend_logit(scores, candidate["blend"], len(labels))
    np.testing.assert_array_equal(fit["blend_score"], raw)
    hit = policy.margin(scores, candidate, len(labels)) >= 0
    assert candidate["tp"] == int((hit & (labels == 1)).sum())
    assert candidate["fp"] == int((hit & (labels == 0)).sum())


def test_general_fallback_matches_runtime_general_threshold_on_all_available_routes():
    config, _ = config_and_policy()
    scores = {"general": np.array([.1]), "filegroups/archive": np.array([.8])}
    assert policy.routed_margin(scores, config, {}, "zip", 25, 1)[0] >= 0
    empty_policy = {"routes": {"filetypes/zip": {"levels": [
        {"level": 25, "hostile": {"best": {"thresholds": {}}}},
    ]}}}
    assert policy.routed_margin(scores, config, empty_policy, "zip", 25, 1)[0] >= 0


def test_runtime_boundary_in_log_odds():
    # Scan, like collimator, compares f64 log-odds: a cut is not rounded to float32, so a score just below
    # it does not fire; a null cut never fires; an infinite score keeps an infinite margin.
    scores = {"general": np.array([np.inf, .5, 3.], dtype=np.float32)}
    assert (policy.margin(scores, {"thresholds": {"general": 3.}}, 3) >= 0).tolist() == [True, False, True]
    assert (policy.margin(scores, {"thresholds": {"general": .5}}, 3) >= 0).all()
    assert (policy.margin(scores, {"thresholds": {"general": .5000000001}}, 3) >= 0).tolist() == [True, False, True]
    assert not (policy.margin(scores, {"thresholds": {"general": None}}, 3) >= 0).any()
    margin = policy.margin(scores, {"thresholds": {"general": .5}}, 3)
    assert margin[0] == np.inf and margin[1] == 0 and margin[2] == 2.5


def test_policy_report_average_precision_is_invariant_to_order_of_tied_scores():
    scores = np.array([.5, .5, .5, .5])
    labels = np.array([1, 1, 0, 0])
    assert policy_eval._pr_auc(scores, labels) == .5
    assert policy_eval._pr_auc(scores, labels[::-1]) == .5


def test_policy_eval_headline_counts_cover_all_filetypes(tmp_path, monkeypatch):
    table = score_table()
    table["labels"] = np.array([1, 1, 0, 1, 0, 0])
    table["file_types"] = np.array(["vsix"] * 3 + ["zip"] * 3)
    table_path = tmp_path / "scores.npz"
    np.savez(table_path, **table)
    general_path = tmp_path / "general.npz"
    np.savez(general_path, row_ids=table["row_ids"], canonical_shas=np.array(["00" * 32] * 6))
    policies = {"routes": {"filetypes/" + ft: {
        "filetype": ft, "levels": [{"level": 25, "hostile": {
            "best": {"thresholds": {"general": .5}},
        }}],
    } for ft in ("vsix", "zip")}}
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps(policies))
    output = tmp_path / "eval.json"
    monkeypatch.setattr(sys, "argv", [
        "policy-eval", "--score-table", str(table_path), "--general-scores", str(general_path),
        "--route-policies", str(policy_path), "--partition", "all",
        "--output-json", str(output), "--output-md", str(tmp_path / "eval.md"),
    ])
    assert policy_eval.main() == 0
    report = json.loads(output.read_text())
    assert report["malware"] == 3 == sum(x["malware"] for x in report["filetypes"].values())
    assert report["rows"] == report["malware"] + report["benign"] == 6
    assert report["filetypes"]["vsix"]["deployed_or_by_level"]["L25_hostile"]["recall"] == 0
    assert report["filetypes"]["zip"]["deployed_or_by_level"]["L25_hostile"]["recall"] == 0


def test_calibration_groups_cover_canonical_labels_and_aliases():
    from collimator import data
    mapping = calibrate._filetype_to_group()
    assert mapping["ooxml"] == mapping["docx"] == mapping["ole_doc"] == "documents"
    assert mapping["vbs"] == mapping["vbscript"] == "scripts"
    assert mapping["python_bytecode"] == mapping["pyc"] == "bytecode"
    assert mapping["msi"] == mapping["war"] == mapping["tgz"] == "archives"
    assert mapping["cpp"] == "source"
    for group, spellings in calibrate.DEPLOYMENT_GROUPS.items():
        for spelling in spellings:
            assert mapping[data.route_filetype(spelling)] == group


def test_scoring_expands_legacy_specialist_summary_to_runtime_coverage(tmp_path, monkeypatch):
    import azoth_oof_score_routes as oof_routes
    root = tmp_path / 'filetypes/ole_doc'
    root.mkdir(parents=True)
    (root / 'feature_spec.json').write_text('{}')
    summary = tmp_path / 'specialists.json'
    summary.write_text(json.dumps({'results':[{'name':'ole_doc','kind':'filetype','file_types':['ole','xls']}]}))
    monkeypatch.setattr(calibrate.bundle, 'has_model', lambda p: True)
    monkeypatch.setattr(calibrate.export, 'route_model_is_degenerate', lambda p: False)
    expected = set(calibrate._load_routes(summary)[0]['file_types'])
    assert {'ole_doc','ole','doc','xls','ppt'} <= expected
    assert set(oof_routes._load_route_file_types(summary)['filetypes/ole_doc']) == expected


@pytest.mark.parametrize("args", [
    ["--partition", "all"], ["--partition", "test"], ["--oof-route-scores-dir", "/tmp/oof"],
])
def test_calibration_rejects_leaky_or_wrong_model_inputs_before_loading_data(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["calibrate", "--db", "unused", "--general-scores", "missing", *args])
    with pytest.raises(SystemExit, match="2"):
        calibrate.main()


@pytest.mark.parametrize("changed", [None, "table", "model", "spec", "general", "routes"])
def test_test_evaluation_uses_verified_captured_scores_without_database(tmp_path, monkeypatch, changed):
    table = score_table()
    np.savez(tmp_path / "scores.npz", **table)
    general_scores = tmp_path / "general.npz"
    general_scores.write_bytes(b"captured general cache")
    records, model_routes = [], []
    for name in table["route_names"]:
        directory = tmp_path / name
        directory.mkdir(parents=True)
        (directory / "model.onnx").write_bytes(name.encode())
        (directory / "feature_spec.json").write_text("{}")
        cache_identity.write_training_provenance(directory)
        records.append({"route": str(name), "model_revision": cache_identity.model_revision(directory),
                        "spec_revision": calibrate._file_sha256(directory / "feature_spec.json")})
        model_routes.append({"name": str(name), "output_dir": str(directory)})
    config, _ = config_and_policy()
    config["levels"][0]["hostile"].update(target_per_million=.25, below_resolution=True)
    config.update(models=records, score_table_hash=calibrate._file_sha256(tmp_path / "scores.npz"),
                  model_set_hash=calibrate._hash_model_set(general_scores, model_routes))
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config))
    before = config_path.read_bytes()
    routes = [{"route": "filetypes/vsix", "output_dir": str(tmp_path / "filetypes/vsix")}]
    monkeypatch.setattr(calibrate, "_load_routes", lambda _: routes)
    def forbidden(*args, **kwargs):
        pytest.fail("captured evaluation must not query the live database or rescore")
    monkeypatch.setattr(calibrate.data, "_connect", forbidden)
    monkeypatch.setattr(calibrate, "_score_route_worker", forbidden)
    monkeypatch.setattr(calibrate, "_calibrate_one", forbidden)
    if changed == "table":
        table["labels"][:2] = [0, 1]
        np.savez(tmp_path / "scores.npz", **table)
    elif changed == "model":
        (tmp_path / "general/model.onnx").write_bytes(b"changed")
    elif changed == "spec":
        (tmp_path / "general/feature_spec.json").write_text('{"changed":true}')
    elif changed == "general":
        general_scores.write_bytes(b"changed")
    elif changed == "routes":
        routes.clear()
    monkeypatch.setattr(sys, "argv", [
        "calibrate", "--db", "unused", "--azoth-root", str(tmp_path),
        "--general-scores", str(general_scores), "--score-table", str(tmp_path / "scores.npz"),
        "--partition", "test", "--apply-thresholds-from", str(config_path),
    ])
    if changed:
        with pytest.raises(ValueError):
            calibrate.main()
        assert not (tmp_path / "test_metrics.json").exists()
    else:
        assert calibrate.main() == 0
        result = json.loads((tmp_path / "test_metrics.json").read_text())
        assert (result["rows"], result["malware"], result["benign"]) == (2, 1, 1)
        assert result["levels"][0]["hostile"]["tp"] == 0
        assert result["levels"][0]["hostile"]["below_resolution"] is True
    assert config_path.read_bytes() == before


def test_policy_search_only_sees_dev_and_never_carries_forward_test_fitted_policies(tmp_path, monkeypatch):
    table = score_table()
    np.savez(tmp_path / "scores.npz", **table)
    config, _ = config_and_policy()
    config["score_table_hash"] = calibrate._file_sha256(tmp_path / "scores.npz")
    (tmp_path / "config.json").write_text(json.dumps(config))
    seen = []
    def process(ft):
        seen.append(search._SHARED["labels"].copy())
        np.testing.assert_array_equal(search._SHARED["routes"]["general"]["dense_probs"], table["logits"][0, 2:4])
        return "filetypes/" + ft, {"filetype": ft, "levels": []}
    monkeypatch.setattr(search, "_process_filetype", process)
    monkeypatch.setattr(search, "_write_markdown", lambda *a: None)
    monkeypatch.setattr(sys, "argv", [
        "search", "--config", str(tmp_path / "config.json"), "--score-table", str(tmp_path / "scores.npz"),
        "--output", str(tmp_path / "policy.json"), "--csv", str(tmp_path / "policy.csv"),
        "--markdown", str(tmp_path / "policy.md"), "--parallelism", "1",
        "--previous-bundle", str(tmp_path),
    ])
    assert search.main() == 0
    assert len(seen) == 1
    assert seen[0].tolist() == [1, 0]
    assert json.loads((tmp_path / "policy.json").read_text())["fit_partition"] == "dev"


@pytest.mark.parametrize("minority", [5, 40])
def test_early_stopping_uses_ap_only_and_requires_validation_support(monkeypatch, minority):
    rng = np.random.default_rng(9)
    X = rng.normal(size=(400, 3))
    y = (X[:, 0] > .5).astype(int)
    clf = model.create_classifier(int((1-y).sum()), int(y.sum()), learner="azoth", device="cpu",
                                  num_threads=1, n_estimators=12, min_child_samples=5)
    validation_y = np.array([1] * minority + [0] * 60)
    validation_X = rng.normal(size=(len(validation_y), 3))
    train._fit_model(clf, X, y, eval_set=[(validation_X, validation_y)], early_stopping_rounds=2)
    assert list(clf.evals_result_["valid_0"]) == ["average_precision"]
    if minority < train.MIN_EARLY_STOPPING_CLASS_SIZE:
        assert clf.booster_.num_trees() == 12
        assert clf.best_iteration_ == 0
    else:
        assert clf.best_iteration_ > 0


def test_general_cache_averages_ensemble_preserves_unordered_canonical_rows_and_invalidates(tmp_path, monkeypatch):
    root = tmp_path / "general"
    root.mkdir()
    (root / "models").mkdir()
    for seed in (42, 43):
        (root / "models" / f"seed_{seed}.onnx").write_bytes(str(seed).encode())
    spec_path = root / "feature_spec.json"
    features.FeatureSpec().save(spec_path)
    class Member:
        __module__ = "lightgbm.sklearn"
        def __init__(self, probabilities):
            self.probabilities = np.array(probabilities)
        def predict_logit(self, x):
            return logodds.logit(self.probabilities)
    ensemble = bundle.Ensemble([Member([.5, .1]), Member([.9, .3])])
    calls = []
    monkeypatch.setattr(bundle.Ensemble, "load_bundle", lambda p: calls.append(p) or ensemble)
    rows = [(1, "own80", "a", 5, 1, "parent20"), (2, "own81", "b", 0, 0, "parent00")]
    monkeypatch.setattr(_inspect.data, "stream_labeled_metadata_full", lambda *a, **k: iter(rows))
    monkeypatch.setattr(features, "extract_labeled_metadata_from_db_batches_unordered",
                        lambda *a, **k: iter([(rows[::-1], sp.csr_matrix((2, 1)), np.array([0, 1]), {})]))
    version = ["1"]
    monkeypatch.setattr(cache_identity, "pipeline_version", lambda: version[0])
    # The live database snapshot differs on every call here; a pinned run must not care.
    monkeypatch.setattr(cache_identity, "database_revision", lambda db: f"snapshot-{len(calls)}")
    cache = tmp_path / "scores.npz"
    options = dict(model_path=root, spec_path=spec_path, cache_path=cache)
    for _ in range(2):
        samples, probs, labels = _inspect._score_labeled_corpus("db", **options)
        assert [s.canonical_sha256 for s in samples] == ["parent00", "parent20"]
        assert labels.tolist() == [0, 1]
        np.testing.assert_allclose(logodds.expit(probs), [.7, .2], rtol=1e-6)  # stored as log-odds
    assert calls == [root]
    with np.load(cache) as stored:
        assert str(stored["model_revision"]) == cache_identity.model_revision(root)
        assert stored["canonical_shas"].tolist() == ["parent00", "parent20"]
    version[0] = "2"
    _inspect._score_labeled_corpus("db", **options)
    assert len(calls) == 2
    (root / "models" / "seed_43.onnx").write_bytes(b"new seed")
    _inspect._score_labeled_corpus("db", **options)
    assert len(calls) == 3
    compact_cache = tmp_path / "compact.npz"
    for _ in range(2):
        _inspect._score_labeled_corpus(
            "db", model_path=root, spec_path=spec_path, cache_path=compact_cache, include_samples=False)
    assert len(calls) == 4
    with np.load(compact_cache) as compact:
        assert "paths" not in compact.files
        assert "canonical_shas" in compact.files
    # OOF diagnostics must also score every member, including their test part.
    oof_rows = [(*row[:-1], "00") for row in rows]
    monkeypatch.setattr(features, "extract_labeled_metadata_from_db_batches_unordered",
                        lambda db, metadata, *a, **k: iter([
                            (metadata[::-1], sp.csr_matrix((2, 1)), np.array([0, 1]), {}),
                        ]))
    result = oof._score_partition("db", root, spec_path, oof_rows, oof_fold=None, workers=1)
    np.testing.assert_allclose(logodds.expit(result["logits"]), [.7, .2], rtol=1e-6)
    assert calls[-1] == root


def test_corpus_scoring_tolerates_rows_deleted_mid_pass_but_not_mass_loss(tmp_path, monkeypatch):
    root = tmp_path / "general"
    (root / "models").mkdir(parents=True)
    (root / "models" / "seed_42.onnx").write_bytes(b"model")
    spec_path = root / "feature_spec.json"
    features.FeatureSpec().save(spec_path)
    class Member:
        __module__ = "lightgbm.sklearn"
        def predict_logit(self, x):
            return np.full(x.shape[0], logodds.logit(.4))
    monkeypatch.setattr(bundle.Ensemble, "load_bundle", lambda p: bundle.Ensemble([Member()]))
    monkeypatch.setattr(cache_identity, "database_revision", lambda db: "fixed")
    rows = [(i, f"own{i:02d}", str(i), 0, i % 2, f"parent{i:02d}") for i in range(1, 2001)]
    monkeypatch.setattr(_inspect.data, "stream_labeled_metadata_full", lambda *a, **k: iter(rows))
    kept = []
    def extract(db, metadata, *a, **k):
        # hopper deleted `kept`-excluded rows between metadata selection and fetch
        batch = [row for row in metadata if row in kept]
        yield batch, sp.csr_matrix((len(batch), 1)), np.array([row[4] for row in batch]), {}
    monkeypatch.setattr(features, "extract_labeled_metadata_from_db_batches_unordered", extract)
    kept[:] = rows[1:]
    samples, probs, labels = _inspect._score_labeled_corpus(
        "db", model_path=root, spec_path=spec_path, cache_path=tmp_path / "one.npz")
    assert len(samples) == len(probs) == len(labels) == 1999
    assert 1 not in {s.row_id for s in samples}
    kept[:] = rows[1500:]
    with pytest.raises(ValueError, match="scored sample count mismatch"):
        _inspect._score_labeled_corpus(
            "db", model_path=root, spec_path=spec_path, cache_path=tmp_path / "mass.npz")


def test_partition_scoring_uses_canonical_groups_and_separates_cache_scopes(tmp_path, monkeypatch):
    root = tmp_path / 'general'
    (root / 'models').mkdir(parents=True)
    (root / 'models/seed_42.onnx').write_bytes(b'model')
    spec = root / 'feature_spec.json'
    features.FeatureSpec().save(spec)
    class Member:
        __module__ = 'lightgbm.sklearn'
        def predict_logit(self, x):
            return logodds.logit(x.toarray()[:, 0] / 10)
    monkeypatch.setattr(bundle.Ensemble, 'load_bundle', lambda p: bundle.Ensemble([Member()]))
    monkeypatch.setattr(cache_identity, 'database_revision', lambda db: 'fixed')
    rows = [(1, 'own00', 'a', 5, 1, 'parent80'),
            (2, 'own80', 'b', 0, 0, 'parent00'),
            (3, 'own00', 'c', 4, 1, 'parent20'),
            (4, 'own20', 'd', 5, 1, ''),
            (5, 'own80', 'e', 0, 0, '')]
    monkeypatch.setattr(_inspect.data, 'stream_labeled_metadata_full', lambda *a, **k: iter(rows))
    extracted = []
    def extract(db, metadata, *a, **k):
        extracted.append([r[0] for r in metadata])
        batch = metadata[::-1]
        yield (batch, sp.csr_matrix([[r[0]] for r in batch]), np.array([r[4] for r in batch]), {})
    monkeypatch.setattr(features, 'extract_labeled_metadata_from_db_batches_unordered', extract)
    cache = tmp_path / 'scores.npz'
    options = dict(model_path=root, spec_path=spec, cache_path=cache, include_samples=False)
    _inspect._score_labeled_corpus('db', **options, score_partitions=('dev', 'test'))
    with np.load(cache) as values:
        assert values['row_ids'].tolist() == [4, 3, 2]
        assert values['score_partitions'].tolist() == ['dev', 'test']
        scoped = dict(zip(values['row_ids'], values['logits'], strict=True))
    _inspect._score_labeled_corpus('db', **options, score_partitions=('test', 'dev'))
    assert extracted == [[2, 3, 4]]
    _inspect._score_labeled_corpus('db', **options)
    with np.load(cache) as values:
        assert len(values['row_ids']) == 5
        full = dict(zip(values['row_ids'], values['logits'], strict=True))
        assert all(full[rid] == p for rid, p in scoped.items())
    _inspect._score_labeled_corpus('db', **options, score_partitions=('dev', 'test'))
    assert extracted == [[2, 3, 4], [1, 2, 3, 4, 5], [2, 3, 4]]


def test_partition_scoring_rejects_limit_that_would_truncate_selected_partitions():
    with pytest.raises(ValueError, match='requires limit=0'):
        _inspect._score_labeled_corpus('unused', model_path=Path('unused'),
            spec_path=Path('unused'), score_partitions=('dev', 'test'), limit=1)


def test_model_bounds_export_staging_and_calibration_identity(tmp_path):
    rng = np.random.default_rng(11)
    X = rng.normal(size=(300, 2))
    y = (X[:, 0] + X[:, 1] > 1).astype(int)
    root = tmp_path / "bundle"
    route = root / "general"
    route.mkdir(parents=True)
    (route / "feature_spec.json").write_text('{"abi_version":19,"trait_path_depth":3}')
    (route / "models").mkdir()
    for seed in (42, 43):
        clf = model.create_classifier(int((1-y).sum()), int(y.sum()), learner="azoth", device="cpu",
                                      num_threads=1, n_estimators=3, min_child_samples=5, random_state=seed)
        clf.fit(X, y)
        export.save_model(clf, route / "models" / f"seed_{seed}.txt")
    cache_identity.write_training_provenance(route)
    bounds = model_bounds.logit_bounds(route)
    assert bounds is not None
    logits = bundle.Ensemble.load_bundle(route).predict_logit(X)
    assert bounds[0] <= logits.min() <= logits.max() <= bounds[1]
    config = {
        "fit_partition": "dev", "score_space": "raw", "score_table_hash": "table",
        "models": [{"route": "general", "model_revision": cache_identity.model_revision(route),
                    "spec_revision": hashlib.sha256((route / "feature_spec.json").read_bytes()).hexdigest()}],
        "levels": [{"level": 25, "hostile": {"thresholds": {"general": bounds[1] - 1}}}],
    }
    policies = {"fit_partition": "dev", "score_space": "raw", "score_table_hash": "table", "routes": {}}
    assert validate._calibration_errors(root, config, policies) == []
    staged = tmp_path / "staged"
    assert stage._copy_route(route, staged / "general")
    assert validate._calibration_errors(staged, config, policies) == []
    config["levels"][0]["hostile"]["thresholds"]["general"] = bounds[1] + 1
    assert any("largest log-odds" in e for e in validate._calibration_errors(root, config, policies))
    (staged / "general" / "feature_spec.json").write_text("{}")
    assert any("feature spec differs" in e for e in validate._calibration_errors(staged, config, policies))
    (staged / "general" / "training_provenance.json").unlink()
    with pytest.raises(ValueError, match="train-only provenance"):
        cache_identity.require_reserved_dev(staged / "general")


def test_converter_cannot_replace_calibrated_models_or_prune_from_test(tmp_path, monkeypatch):
    root = tmp_path / "general"
    root.mkdir()
    (root / "model.txt").write_text("not yet exported")
    (root / "feature_spec.json").write_text("{}")
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "per_filetype_metrics.json").write_text(json.dumps({
        "filetypes": {"vsix": {"specialist": {"pr_auc": .1}, "general": {"pr_auc": .9}}},
    }))
    monkeypatch.setattr(convert.route_prune, "prune_routes", lambda *a: pytest.fail("test-dependent pruning"))
    monkeypatch.setattr(sys, "argv", ["convert", "--azoth-root", str(tmp_path), "--skip-parity"])
    with pytest.raises(SystemExit, match="before calibration"):
        convert.main()


def test_general_scores_reject_one_seed_and_changed_specs(tmp_path):
    (tmp_path / "models").mkdir()
    first = tmp_path / "models" / "seed_42.onnx"
    first.write_bytes(b"first")
    (tmp_path / "feature_spec.json").write_text("{}")
    record = {"model_revision": cache_identity.model_revision(tmp_path),
              "spec_revision": calibrate._file_sha256(tmp_path / "feature_spec.json"),
              "score_space": "raw"}
    calibrate._validate_general_scores(record, tmp_path)
    (tmp_path / "models" / "seed_43.onnx").write_bytes(b"second")
    with pytest.raises(SystemExit, match="model_revision"):
        calibrate._validate_general_scores(record, tmp_path)
    record["model_revision"] = cache_identity.model_revision(tmp_path)
    (tmp_path / "feature_spec.json").write_text('{"trait_path_depth":4}')
    with pytest.raises(SystemExit, match="spec_revision"):
        calibrate._validate_general_scores(record, tmp_path)
    del record["score_space"]
    record["spec_revision"] = calibrate._file_sha256(tmp_path / "feature_spec.json")
    with pytest.raises(SystemExit, match="score_space"):
        calibrate._validate_general_scores(record, tmp_path)


def test_specialist_cache_invalidates_changed_row_positions(tmp_path, monkeypatch):
    (tmp_path / "model.onnx").write_bytes(b"model")
    (tmp_path / "feature_spec.json").write_text("{}")
    monkeypatch.setattr(cache_identity, "database_revision", lambda p: "revision")
    monkeypatch.setattr(features.FeatureSpec, "load", lambda p: SimpleNamespace(total_features=1, standardized=False))
    queried_partitions = []

    def fetch_rows(_db, *, file_types, max_id, partitions):
        queried_partitions.append(partitions)
        return [(1, 1), (2, 0)]

    monkeypatch.setattr(calibrate, "_fetch_rows", fetch_rows)
    calls = []
    monkeypatch.setattr(bundle.Ensemble, "load_bundle", lambda p: calls.append(p) or SimpleNamespace(
        predict_logit=lambda x: np.array([.7, .2], dtype=np.float32)))
    monkeypatch.setattr(features, "extract_labeled_from_db_batches", lambda *a, **kw: iter([
        (sp.csr_matrix([[1], [0]], dtype=np.float32), np.array([1, 0])),
    ]))
    route = {"output_dir": str(tmp_path), "route": "filetypes/vsix", "name": "vsix",
             "kind": "filetype", "file_types": ["vsix"]}
    options = dict(max_id=2, workers=1, refresh=False, refresh_routes=set(), feature_cache_dir=None,
                   score_partitions=("dev", "test"))
    for _ in range(2):
        result = calibrate._score_route("unused", route, row_index={1: 0, 2: 1}, **options)
        assert result["indices"].tolist() == [0, 1]
    assert len(calls) == 1
    result = calibrate._score_route("unused", route, row_index={1: 1, 2: 0}, **options)
    assert result["indices"].tolist() == [1, 0]
    assert len(calls) == 2
    assert queried_partitions == [("dev", "test"), ("dev", "test")]


def test_shared_score_context_binds_snapshot_roster_labels_and_partitions(monkeypatch):
    db = "postgres://example/hopper"
    labels = np.array([1, 0])
    ids = np.array([10, 20])
    monkeypatch.delenv(calibrate.SNAPSHOT_ENV, raising=False)
    with pytest.raises(ValueError, match="live exported PostgreSQL snapshot"):
        calibrate._shared_score_context(db, ids, labels, ("dev", "test"))
    monkeypatch.setenv(calibrate.SNAPSHOT_ENV, "snapshot-a")
    monkeypatch.setenv(calibrate.DATABASE_ENV, "postgres://different/hopper")
    with pytest.raises(ValueError, match="this database"):
        calibrate._shared_score_context(db, ids, labels, ("dev", "test"))
    monkeypatch.setenv(calibrate.DATABASE_ENV, db)
    checked = []
    monkeypatch.setattr(cache_identity, "database_revision", lambda db: checked.append(db) or "revision")
    reference = calibrate._shared_score_context(db, ids, labels, ("dev", "test"))
    assert checked == [db]
    assert reference == calibrate._shared_score_context(db, ids, labels, ("dev", "test"))
    assert reference != calibrate._shared_score_context(db, ids[::-1], labels, ("dev", "test"))
    assert reference != calibrate._shared_score_context(db, ids, labels[::-1], ("dev", "test"))
    assert reference != calibrate._shared_score_context(db, ids, labels, ("dev",))
    monkeypatch.setenv(calibrate.SNAPSHOT_ENV, "snapshot-b")
    assert reference != calibrate._shared_score_context(db, ids, labels, ("dev", "test"))


def test_shared_specialist_cache_reuses_only_matching_scores(tmp_path, monkeypatch):
    db = "postgres://example/hopper"
    shared = tmp_path / "shared"
    first, second = tmp_path / "first", tmp_path / "second"
    for directory in (first, second):
        directory.mkdir()
        (directory / "model.onnx").write_bytes(b"model")
        (directory / "feature_spec.json").write_text("{}")
    (second / "benchmark.json").write_text(json.dumps({"feature_env": {
        calibrate.SNAPSHOT_ENV: "old-snapshot", calibrate.DATABASE_ENV: "old-database",
        data.CORPUS_PASS_CACHE_ENV: "old-passes",
    }}))
    monkeypatch.setenv(calibrate.SNAPSHOT_ENV, "live-snapshot")
    monkeypatch.setenv(calibrate.DATABASE_ENV, db)
    monkeypatch.setenv(data.CORPUS_PASS_CACHE_ENV, "caller-passes")
    monkeypatch.setattr(calibrate, "_capture_row_fingerprints", lambda *args: None)
    monkeypatch.setattr(features.FeatureSpec, "load", lambda path: SimpleNamespace(total_features=1, standardized=False))
    queries = []

    def fetch(_db, *, file_types, max_id, partitions):
        assert os.environ[calibrate.SNAPSHOT_ENV] == "live-snapshot"
        assert os.environ[calibrate.DATABASE_ENV] == db
        assert os.environ[data.CORPUS_PASS_CACHE_ENV] == ""
        queries.append((tuple(file_types), max_id))
        return [(10, 1), (20, 0)]

    monkeypatch.setattr(calibrate, "_fetch_rows", fetch)
    monkeypatch.setattr(features, "extract_labeled_from_db_batches", lambda *a, **kw: iter([
        (sp.csr_matrix([[1], [0]], dtype=np.float32), np.array([1, 0])),
    ]))

    def load_model(path):
        positive = .8 if (path / "model.onnx").read_bytes() == b"model" else .6
        return SimpleNamespace(predict_logit=lambda x: np.array([positive, .2], dtype=np.float32))

    monkeypatch.setattr(bundle.Ensemble, "load_bundle", load_model)
    route = {"route": "filetypes/vsix", "name": "vsix", "kind": "filetype", "file_types": ["vsix"]}
    options = dict(row_index={10: 1, 20: 0}, max_id=20, workers=1, refresh=False,
                   refresh_routes=set(), feature_cache_dir=None, score_partitions=("dev",),
                   cache_context="shared-snapshot-calibration-roster", shared_score_cache_dir=shared)

    def score(directory, **overrides):
        return calibrate._score_route(db, route | {"output_dir": str(directory)}, **(options | overrides))

    original = score(first)
    reused = score(second)
    np.testing.assert_array_equal(original["logits"], reused["logits"])
    assert reused["indices"].tolist() == [1, 0]
    assert len(queries) == 1 and reused["output_dir"] == str(second)
    assert (first / "calibration_scores.npz").read_bytes() == (second / "calibration_scores.npz").read_bytes()
    assert os.environ[data.CORPUS_PASS_CACHE_ENV] == "caller-passes"

    score(second, refresh=True)
    assert len(queries) == 2
    (second / "model.onnx").write_bytes(b"updated")
    np.testing.assert_allclose(score(second)["logits"], [.6, .2])
    assert len(queries) == 3
    route["file_types"] = ["zip"]
    score(second)
    assert queries[-1] == (("zip",), 20) and len(queries) == 4


@pytest.mark.parametrize('mutate_model', [False, True])
def test_specialist_audit_preserves_predictions_and_records_changed_rows(tmp_path, monkeypatch, mutate_model):
    (tmp_path / 'model.onnx').write_bytes(b'model')
    (tmp_path / 'feature_spec.json').write_text('{}')
    monkeypatch.setattr(cache_identity, 'database_revision', lambda p: 'revision')
    monkeypatch.setattr(features.FeatureSpec, 'load', lambda p: SimpleNamespace(total_features=1, standardized=False))
    monkeypatch.setattr(calibrate, '_fetch_rows', lambda *a, **kw: [(2, 1), (1, 0)])
    def predict(x):
        if mutate_model:
            (tmp_path/'model.onnx').write_bytes(b'changed')
        return np.array([.7, .2], dtype=np.float32)
    monkeypatch.setattr(bundle.Ensemble, 'load_bundle', lambda p: SimpleNamespace(predict_logit=predict))
    monkeypatch.setattr(features, 'extract_labeled_from_db_batches', lambda *a, **kw: iter([
        (sp.csr_matrix([[1], [0]], dtype=np.float32), np.array([1, 0]))]))
    versions = iter([np.array([b'a'*32, b'b'*32], dtype='V32'),
                     np.array([b'a'*32, b'x'*32], dtype='V32')])
    monkeypatch.setattr(calibrate, '_capture_row_fingerprints', lambda *a: next(versions))
    route = {'output_dir': str(tmp_path), 'route': 'filetypes/vsix', 'name': 'vsix',
             'kind': 'filetype', 'file_types': ['vsix']}
    options = dict(row_index={1: 0, 2: 1}, max_id=2, workers=1,
                   refresh=False, refresh_routes=set(), feature_cache_dir=None)
    if mutate_model:
        with pytest.raises(ValueError, match='artifacts changed during'):
            calibrate._score_route('unused', route, **options)
        assert not (tmp_path/'calibration_scores.npz').exists()
        return
    result = calibrate._score_route('unused', route, **options)
    assert result['indices'].tolist() == [1, 0]
    np.testing.assert_array_equal(result['logits'], np.array([.7, .2], dtype=np.float32))
    with np.load(tmp_path / 'calibration_scores.npz') as saved:
        assert saved['audit_row_ids'].tolist() == [2, 1]
        assert saved['audit_labels'].tolist() == [1, 0]
        assert saved['audit_stable_rows'].tolist() == [True, False]
        np.testing.assert_array_equal(saved['logits'], result['logits'])


def test_specialist_replays_feature_settings_and_invalidates_cached_values(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLIMATOR_TEXT_METRICS_FULL", "0")
    monkeypatch.setenv("COLLIMATOR_EXTENDED_METRICS", "1")
    features.feature_config_from_env.cache_clear()
    (tmp_path / "model.onnx").write_bytes(b"model")
    spec = features.FeatureSpec(metric_vocab=["text_max_inline_whitespace_run"],
        feature_names=["metrics:text_max_inline_whitespace_run"], total_features=1)
    spec.save(tmp_path / "feature_spec.json")
    benchmark = tmp_path / "benchmark.json"
    monkeypatch.setattr(calibrate, "_fetch_rows", lambda *a, **kw: [(1, 1)])
    monkeypatch.setattr(bundle.Ensemble, "load_bundle", lambda p: SimpleNamespace(
        predict_logit=lambda x: x.toarray()[:, 0] / 10))
    report = {"v": "9", "files": [{"id": 0, "type": "text", "size": 100,
        "facts": {"metrics": {"text": {"max_whitespace_run": 9}}}, "traits": []}]}
    extractions = []

    def extract(*args, **kwargs):
        extractions.append(features.feature_config_from_env().include_text_metrics_full)
        yield sp.csr_matrix(features.extract(report, spec).reshape(1, -1)), np.array([1])

    monkeypatch.setattr(features, "extract_labeled_from_db_batches", extract)
    route = {"output_dir": str(tmp_path), "route": "filetypes/text", "name": "text",
             "kind": "filetype", "file_types": ["text"]}
    options = dict(row_index={1: 0}, max_id=1, workers=1, refresh=False,
                   refresh_routes=set(), feature_cache_dir=tmp_path / "cache",
                   cache_context="same-corpus-and-model")
    for enabled, expected in [("1", np.log1p(9) / 10), ("0", .9)]:
        benchmark.write_text(json.dumps({"feature_env": {"COLLIMATOR_TEXT_METRICS_FULL": enabled}}))
        for _ in range(2):
            result = calibrate._score_route("unused", route, **options)
            np.testing.assert_allclose(result["logits"], [expected])
            assert not features.feature_config_from_env().include_text_metrics_full
    assert extractions == [True, False]


def test_explicit_route_pruning_invalidates_calibration_before_publication(tmp_path):
    config, policies = config_and_policy()
    config["models"] = [{"route": "filetypes/vsix"}, {"route": "general"}]
    (tmp_path / "config.json").write_text(json.dumps(config))
    (tmp_path / "route_policies.json").write_text(json.dumps(policies))
    assert route_prune.prune_routes(tmp_path, {"filetypes/vsix"}) == {"filetypes/vsix"}
    for name in ("config.json", "route_policies.json"):
        changed = json.loads((tmp_path / name).read_text())
        assert changed["requires_recalibration"] is True
        assert changed["fit_partition"] is None
        assert changed["score_table_hash"] is None


def test_export_calibrate_select_and_report_end_to_end(tmp_path, monkeypatch):
    """Run the production entry points on actual exported scores and reserved data."""
    rng = np.random.default_rng(123)
    X = rng.normal(size=(600, 2))
    y = (X[:, 0] + X[:, 1] > .5).astype(int)
    general = tmp_path / "general"
    general.mkdir()
    clf = model.create_classifier(int((1-y).sum()), int(y.sum()), learner="azoth", device="cpu",
                                  num_threads=1, n_estimators=10, min_child_samples=5)
    clf.fit(X, y)
    export.save_model(clf, general / "model.txt")
    (general / "feature_spec.json").write_text('{"abi_version":19,"trait_path_depth":3}')
    cache_identity.write_training_provenance(general)
    holdout = rng.normal(size=(400, 2))
    labels = (holdout[:, 0] + holdout[:, 1] > .5).astype(np.int8)
    scores = bundle.Ensemble.load_bundle(general).predict_logit(holdout).astype(np.float32)
    canonical = np.array([f"{i:062x}{('20' if i < 200 else '00')}" for i in range(400)])
    arrays = dict(row_ids=np.arange(1, 401), labels=labels, logits=scores, canonical_shas=canonical,
                  corpus_requested_max_id=np.asarray(400), corpus_max_row_id=np.asarray(400),
                  model_revision=np.asarray(cache_identity.model_revision(general)),
                  spec_revision=np.asarray(calibrate._file_sha256(general / "feature_spec.json")),
                  score_space=np.asarray("raw"))
    score_path = general / "threshold_scores.npz"
    np.savez(score_path, **arrays)
    monkeypatch.setattr(calibrate, "_fetch_file_types", lambda db, ids: {int(i): "vsix" for i in ids})
    monkeypatch.setattr(calibrate, "_load_routes", lambda p: [])
    argv = ["calibrate", "--db", "unused", "--azoth-root", str(tmp_path),
            "--general-scores", str(score_path), "--score-table", str(tmp_path / "score_table.npz"),
            "--output", str(tmp_path / "config.json"), "--workers", "1"]
    monkeypatch.setattr(sys, "argv", argv)
    with monkeypatch.context() as patch:
        patch.setattr(sys, "argv", argv + ["--check-inputs-only"])
        patch.setattr(calibrate.np, "load", lambda *a, **k: pytest.fail("preflight read the score cache"))
        assert calibrate.main() == 0
    assert calibrate.main() == 0
    config = json.loads((tmp_path / "config.json").read_text())
    assert config["fit_rows"] == 200
    assert config["fit_partition"] == "dev"
    assert config["fit_malware"] == int(labels[:200].sum())
    # Mutating only test labels cannot move any selected threshold.
    arrays["labels"] = labels.copy()
    arrays["labels"][200:] = 1 - labels[200:]
    np.savez(score_path, **arrays)
    assert calibrate.main() == 0
    changed = json.loads((tmp_path / "config.json").read_text())
    assert config["levels"] == changed["levels"]
    monkeypatch.setattr(sys, "argv", [
        "search", "--config", str(tmp_path / "config.json"), "--azoth-root", str(tmp_path),
        "--score-table", str(tmp_path / "score_table.npz"),
        "--output", str(tmp_path / "route_policies.json"),
        "--csv", str(tmp_path / "policy.csv"), "--markdown", str(tmp_path / "policy.md"),
        "--parallelism", "1",
    ])
    assert search.main() == 0
    selected = json.loads((tmp_path / "route_policies.json").read_text())
    assert selected["rows"] == 200
    with np.load(tmp_path / "score_table.npz") as table:
        report = policy.report(table, changed, selected, level=25)
    assert report["n_rows_evaluated"] == 200
    assert report["filetypes"]["vsix"]["ensemble_strategy"] == "deployed_policy"
    assert validate._calibration_errors(tmp_path, changed, selected) == []


def test_rows_deleted_during_extraction_are_dropped_with_their_scores_and_indices():
    rows = [(10 + i, i % 2) for i in range(5000)]
    indices = np.arange(1000, 6000)
    before = np.asarray([f"{i:032d}".encode() for i in range(5000)], dtype="V32")
    deleted = {7, 4001, 4999}
    keep = [i for i in range(5000) if i not in deleted]
    kept = [np.asarray([10 + i for i in keep[:2500]], dtype=np.int64),
            np.asarray([10 + i for i in keep[2500:]], dtype=np.int64)]
    labels = np.asarray([rows[i][1] for i in keep], dtype=np.float32)
    out_rows, out_indices, out_before = calibrate._align_to_extracted_rows(
        "filegroups/x", rows, indices, before, kept, labels)
    assert out_rows == [rows[i] for i in keep]
    assert out_indices.tolist() == [1000 + i for i in keep]
    assert np.array_equal(out_before, before[keep])


def test_misaligned_or_massively_missing_extraction_still_refuses():
    rows = [(i, i % 2) for i in range(2000)]
    indices = np.arange(2000)
    labels = np.asarray([i % 2 for i in range(2000)], dtype=np.float32)
    # extracted rows out of order: refuse
    with pytest.raises(ValueError, match="ordered subset"):
        calibrate._align_to_extracted_rows(
            "filegroups/x", rows, indices, None, [np.asarray([1, 0] + list(range(2, 1999)))],
            labels[:1999][[1, 0] + list(range(2, 1999))])
    # labels that disagree with the requested rows: refuse
    with pytest.raises(ValueError, match="ordered subset"):
        calibrate._align_to_extracted_rows(
            "filegroups/x", rows, indices, None, [np.arange(1999)], 1 - labels[:1999])
    # more than 0.1% of the rows gone: refuse
    with pytest.raises(ValueError, match="vanished"):
        calibrate._align_to_extracted_rows(
            "filegroups/x", rows, indices, None, [np.arange(1990)], labels[:1990])
