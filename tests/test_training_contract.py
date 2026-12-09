"""Regression tests for evaluation identity and effective training settings."""

import hashlib
import json
import sqlite3
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from sklearn.model_selection import train_test_split

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import azoth_score_deployed as baseline
import azoth_specialist_suite as suite
from collimator import cache_identity, experiment, export, features, model, train
from collimator.autocollie_selection import evaluation_cohort
from collimator.demo import add_sample, create_schema, set_report


def test_paired_scoring_checks_frozen_fpr_and_identical_candidate_rows(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"level_semantics": "population_rate_per_100M_v1",
                                  "default_severity_level": 3000}))
    scores = tmp_path / "candidate.npz"
    np.savez(scores, row_ids=[20, 10], probs=[.8, .3], operating_fprs=[3000, 2700])
    args = SimpleNamespace(candidate_scores=scores, db=None, deploy_root=tmp_path)
    monkeypatch.setattr(baseline, "_fetch_labels", lambda _, ids: (ids == 20).astype(int))
    paired = baseline._paired_tail_band(args, np.array([10, 20]), np.array([.2, .7]))
    assert paired["rows"] == 2
    assert paired["operating_objective"] == {
        "incumbent_fpr": 3000, "target_fpr": 2700, "resolved": False,
    }
    assert "identical" in baseline._paired_tail_band(args, np.array([20]), np.array([.7]))["error"]
    config.write_text(json.dumps({"level_semantics": "population_rate_per_100M_v1",
                                  "default_severity_level": 2700}))
    assert "frozen" in baseline._paired_tail_band(
        args, np.array([10, 20]), np.array([.2, .7]))["error"]


@pytest.fixture(autouse=True)
def clear_feature_config():
    features.feature_config_from_env.cache_clear()
    yield
    features.feature_config_from_env.cache_clear()


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "samples.db"
    with sqlite3.connect(path) as conn:
        create_schema(conn)
        for i, suffix in enumerate(("80", "20", "00"), 1):
            add_sample(conn, sample_id=i, sha256=f"{i:062x}" + suffix, label="bad",
                       file_type="go", report={"risk": 5})
    return path


@pytest.mark.parametrize("natural", [False, True])
def test_training_knobs_and_seed_cannot_change_evaluation_cohort(monkeypatch, natural):
    rows = []
    for i in range(500):
        rows.extend(
            experiment.data.CorpusRow(i * 4 + j, f"{i * 4 + j:062x}{bucket}", label, "go", i % 5, "", 0)
            for j, label, bucket in ((1, 1, "80"), (2, 0, "80"), (3, 1, "20"), (4, 0, "20"))
        )
    monkeypatch.setattr(experiment.data, "stream_corpus",
                        lambda *a, **kw: iter(rows))
    def sample(seed, cap, cutoff):
        return experiment.sample_partitioned_reports(
            "unused", train_samples=cap, max_test_samples=100, seed=seed,
            min_malware_training_score=cutoff, test_natural_prevalence=natural,
        )
    a, b, c = sample(42, 100, 0), sample(42, 100, 4), sample(99, 200, 4)
    assert {s.row_id for s in a.test_samples} == {s.row_id for s in b.test_samples} == {s.row_id for s in c.test_samples}
    assert {s.row_id for s in a.train_samples if s.label == 0} == {s.row_id for s in b.train_samples if s.label == 0}


def test_mutations_invalidate_data_but_only_relevant_rows_invalidate_evaluation(db):
    before = cache_identity.database_revision(db)
    ev = cache_identity.evaluation_revision(db, [2], [1])
    with sqlite3.connect(db) as conn:
        set_report(conn, 1, {"risk": 6})
    assert cache_identity.database_revision(db) != before
    assert cache_identity.evaluation_revision(db, [2], [1]) == ev
    with sqlite3.connect(db) as conn:
        set_report(conn, 2, {"new": True})
    assert cache_identity.evaluation_revision(db, [2], [1]) != ev
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE samples SET label='good' WHERE id=2")
    with pytest.raises(ValueError, match="labels changed"):
        cache_identity.evaluation_revision(db, [2], [1])
    with pytest.raises(ValueError, match="deleted"):
        cache_identity.evaluation_revision(db, [99])


def test_feature_implementation_invalidates_matrix_cache(monkeypatch):
    cfg = features.feature_config_from_env()
    monkeypatch.setattr(cache_identity, "code_revision", lambda stage: "old")
    before = experiment._matrix_cache_key("corpus", cfg, {})
    monkeypatch.setattr(cache_identity, "code_revision", lambda stage: "new")
    assert experiment._matrix_cache_key("corpus", cfg, {}) != before


def test_bootstrap_comparison_separates_changed_row_versions():
    a = {"test_sample_row_ids": [1, 2], "evaluation_revision": "before"}
    b = {"test_sample_row_ids": [2, 1], "evaluation_revision": "before"}
    assert evaluation_cohort(a) == evaluation_cohort(b)
    b["evaluation_revision"] = "after"
    assert evaluation_cohort(a) != evaluation_cohort(b)


@pytest.mark.parametrize("ensemble", [False, True])
def test_cached_run_restores_only_its_own_complete_bundle(tmp_path, ensemble):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "abc_feature_spec.json").write_text('{"run":"abc"}')
    original = tmp_path / "original"
    original.mkdir()
    if ensemble:
        (original / "models").mkdir()
        for seed in (42, 43):
            (original / "models" / f"seed_{seed}.txt").write_text(str(seed))
        import shutil
        shutil.copytree(original / "models", runs / "abc_models")
    else:
        for ext in ("txt", "onnx"):
            (original / f"model.{ext}").write_text("abc-" + ext)
            (runs / f"abc_model.{ext}").write_text("abc-" + ext)
    proof = cache_identity.write_training_provenance(original)
    # Missing provenance must not restore an unverified model.
    (tmp_path / "model.onnx").write_text("unrelated run")
    assert not experiment._restore_run_artifacts(tmp_path, "abc")
    assert (tmp_path / "model.onnx").read_text() == "unrelated run"
    (runs / "abc_training_provenance.json").write_text(json.dumps(proof))
    assert experiment._restore_run_artifacts(tmp_path, "abc")
    assert cache_identity.model_revision(tmp_path) == proof["model_revision"]
    assert json.loads((tmp_path / "feature_spec.json").read_text()) == {"run": "abc"}
    source = runs / "abc_models" / "seed_42.txt" if ensemble else runs / "abc_model.onnx"
    source.write_text("damaged")
    assert not experiment._restore_run_artifacts(tmp_path, "abc")


@pytest.mark.parametrize("raises", [False, True])
def test_failed_onnx_export_cannot_reuse_previous_model(tmp_path, monkeypatch, raises):
    class Booster:
        def save_model(self, path):
            Path(path).write_text("new model")
        def num_feature(self):
            return 2
    classifier = type("Classifier", (), {"__module__": "lightgbm.sklearn", "booster_": Booster()})()
    def convert(*args):
        if raises:
            raise ValueError("conversion failed")
        return False
    monkeypatch.setattr(export, "export_lightgbm_onnx", convert)
    (tmp_path / "model.onnx").write_text("old model")
    export.save_model(classifier, tmp_path / "model.txt")
    assert (tmp_path / "model.txt").read_text() == "new model"
    assert not (tmp_path / "model.onnx").exists()


def test_concurrent_artifact_restores_keep_model_spec_and_provenance_together(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    runs = tmp_path / "runs"
    runs.mkdir()
    for key in ("first", "second"):
        original = tmp_path / key
        original.mkdir()
        (original / "model.txt").write_text(key)
        proof = cache_identity.write_training_provenance(original)
        (runs / f"{key}_model.txt").write_text(key)
        (runs / f"{key}_feature_spec.json").write_text(json.dumps({"key": key}))
        (runs / f"{key}_training_provenance.json").write_text(json.dumps(proof))
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(lambda key: experiment._restore_run_artifacts(tmp_path, key),
                            ["first", "second"] * 10))
    key = json.loads((tmp_path / "feature_spec.json").read_text())["key"]
    assert (tmp_path / "model.txt").read_text() == key
    proof = json.loads((tmp_path / "training_provenance.json").read_text())
    assert cache_identity.model_revision(tmp_path) == proof["model_revision"]


def test_specialist_reserves_dev_rows(db, monkeypatch):
    monkeypatch.delenv("EXP_OOF_FOLD_EXCLUDE", raising=False)
    rows = suite._fetch_rows(db, file_types=("go",), max_id=0, min_score=None)
    assert [(r[0], r[2]) for r in rows] == [(1, False), (3, True)]


def test_baseline_requires_matching_model_provenance_for_dev(db, tmp_path, monkeypatch):
    monkeypatch.setattr(cache_identity, "model_revision", lambda root: "model-a")
    baseline._require_held_out(db, tmp_path, [3])  # Legacy model, locked test.
    with pytest.raises(ValueError, match="training may include"):
        baseline._require_held_out(db, tmp_path, [2])
    proof = tmp_path / "training_provenance.json"
    proof.write_text(json.dumps({"training_partitions": ["train"], "model_revision": "model-a"}))
    baseline._require_held_out(db, tmp_path, [2, 3])
    with pytest.raises(ValueError, match="training may include"):
        baseline._require_held_out(db, tmp_path, [1])
    monkeypatch.setattr(cache_identity, "model_revision", lambda root: "model-b")
    with pytest.raises(ValueError, match="training may include"):
        baseline._require_held_out(db, tmp_path, [2])


def test_paired_postgres_score_shares_membership_but_checks_each_model(tmp_path, monkeypatch):
    reads = []

    def split_keys(db, row_ids):
        reads.append(row_ids)
        return {2: "0" * 62 + "20"}

    monkeypatch.setattr(baseline, "frozen_corpus", lambda db: nullcontext("snapshot"))
    monkeypatch.setattr(baseline.collimator_data, "_is_pg", lambda db: True)
    monkeypatch.setattr(baseline.collimator_data, "split_keys", split_keys)
    monkeypatch.setattr(cache_identity, "model_revision", lambda root: "model-a")
    (tmp_path / "training_provenance.json").write_text(json.dumps({
        "training_partitions": ["train"], "model_revision": "model-a",
    }))
    rows = tmp_path / "rows.txt"
    rows.write_text("2\n")
    args = SimpleNamespace(db="postgres://local", row_ids_file=rows,
                           output=tmp_path / "baseline.json", pilot_reference=[])
    with pytest.raises(ValueError, match="training may include"):
        baseline._score_subset(args, tmp_path, [(tmp_path / "legacy", tmp_path / "comparison.json")])
    assert reads == [[2]]


def test_paired_postgres_score_shares_only_matching_feature_inputs(tmp_path, monkeypatch):
    from scipy.sparse import csr_matrix

    monkeypatch.setattr(baseline, "frozen_corpus", lambda db: nullcontext("snapshot"))
    monkeypatch.setattr(baseline.collimator_data, "_is_pg", lambda db: True)
    monkeypatch.setattr(baseline.collimator_data, "split_keys", lambda db, ids: {2: "0" * 62 + "20"})
    monkeypatch.setattr(cache_identity, "model_revision", lambda root: root.name)
    monkeypatch.setattr(cache_identity, "evaluation_revision", lambda db, ids: "shared-cohort")
    captured = []

    def extract(db, rows, spec, *, n_workers):
        assert rows == [(2, 0)]
        marker = (spec.feature_names[0], features.feature_config_from_env().include_attack_features)
        captured.append(marker)
        yield csr_matrix([[float(len(captured))]]), np.zeros(1)

    monkeypatch.setattr(features, "extract_labeled_from_db_batches", extract)
    names = ("base", "candidate", "different-settings", "different-layout")
    offsets = {name: index for index, name in enumerate(names)}
    monkeypatch.setattr(baseline.bundle.Ensemble, "load_bundle", lambda directory: SimpleNamespace(
        predict_proba=lambda matrix: matrix.toarray().ravel() + offsets[directory.name],
    ))
    monkeypatch.setattr(baseline, "_metrics", lambda rows, probs, **kwargs: {
        "n_rows": len(rows), "scores": probs.tolist(),
    })
    arms = []
    for name in names:
        directory = tmp_path / name
        directory.mkdir()
        feature = "agg:attack_tactic_count" if name == "different-layout" else "agg:attack_technique_count"
        features.FeatureSpec(feature_names=[feature], total_features=1).save(directory / "feature_spec.json")
        (directory / "training_provenance.json").write_text(json.dumps({
            "training_partitions": ["train"], "model_revision": name,
            "feature_env": {"COLLIMATOR_ATTACK_FEATURES": "0" if name == "different-settings" else "1"},
        }))
        arms.append((directory, tmp_path / f"{name}.json"))
    rows = tmp_path / "rows.txt"
    rows.write_text("2\n")
    args = SimpleNamespace(db="postgres://local", row_ids_file=rows, output=arms[0][1], pilot_reference=[],
                           workers=1, route="general", cache_root=tmp_path / "cache")

    for _ in range(2):
        assert baseline._score_subset(args, arms[0][0], arms[1:]) == 0
        assert [json.loads(path.read_text())["scores"] for _, path in arms] == [[1.], [2.], [4.], [6.]]
    assert captured == [("agg:attack_technique_count", True), ("agg:attack_technique_count", False),
                        ("agg:attack_tactic_count", True)]


def test_baseline_replays_artifact_features_and_invalidates_cached_scores(tmp_path, monkeypatch):
    from scipy.sparse import csr_matrix

    names = ["agg:attack_technique_count", "tierbi:s:one + s:two"]
    features.FeatureSpec(feature_names=names, total_features=len(names)).save(tmp_path / "feature_spec.json")
    monkeypatch.setattr(cache_identity, "model_revision", lambda root: "same-model")
    monkeypatch.setenv("COLLIMATOR_ATTACK_FEATURES", "0")
    monkeypatch.setenv("COLLIMATOR_PG_SNAPSHOT", "active-snapshot")
    monkeypatch.setattr(baseline.bundle.Ensemble, "load_bundle", lambda path: SimpleNamespace(
        predict_proba=lambda matrix: np.asarray(matrix[:, 0].toarray()).ravel(),
    ))

    def extract(db_path, rows, spec, *, n_workers):
        assert baseline.os.environ["COLLIMATOR_PG_SNAPSHOT"] == "active-snapshot"
        config = features.feature_config_from_env()
        assert config.include_attack_features and config.include_tiered_crit_bigrams
        yield csr_matrix([[1.0, 1.0]]), np.zeros(1)

    monkeypatch.setattr(features, "extract_labeled_from_db_batches", extract)
    scores = baseline._extract_and_predict(route_dir=tmp_path, db_path="unused", row_ids=[1], workers=2)
    np.testing.assert_array_equal(scores, [1.0])
    assert not features.feature_config_from_env().include_attack_features

    original_identity = baseline._deployed_model_hash(tmp_path)
    cache_identity.write_training_provenance(tmp_path, feature_env={
        "COLLIMATOR_ATTACK_FEATURES": "0", "COLLIMATOR_PG_SNAPSHOT": "expired-snapshot",
    })
    saved_spec = features.FeatureSpec.load(tmp_path / "feature_spec.json")
    env = baseline._scoring_feature_env(tmp_path, saved_spec)
    assert env["COLLIMATOR_ATTACK_FEATURES"] == "0"
    assert "COLLIMATOR_PG_SNAPSHOT" not in env
    assert baseline._deployed_model_hash(tmp_path) != original_identity

    recipe = tmp_path / "training_config.json"
    recipe.write_text(json.dumps({"feature_env": {"COLLIMATOR_ATTACK_FEATURES": "1"}}))
    assert baseline._scoring_feature_env(tmp_path, saved_spec)["COLLIMATOR_ATTACK_FEATURES"] == "1"


def test_lightgbm_knobs_reach_fitted_booster():
    rng = np.random.default_rng(7)
    X = rng.normal(size=(300, 2))
    y = (X[:, 0] - X[:, 1] > 0).astype(int)
    clf = model.create_classifier(
        150, 150, learner="azoth", device="cpu", num_threads=1,
        n_estimators=8, subsample=.7, gamma=.3, monotone_constraints=(1, -1), max_delta_step=2,
    )
    clf.fit(X, y)
    params = clf.booster_.params
    assert params["subsample_freq"] == 1
    assert params["subsample"] == .7
    assert params["min_split_gain"] == .3
    assert params["max_delta_step"] == 2
    assert tuple(params["monotone_constraints"]) == (1, -1)
    grid = np.column_stack([np.linspace(-2, 2, 100), np.zeros(100)])
    assert np.all(np.diff(model.predict_proba(clf, grid)) >= -1e-10)
    with pytest.raises(ValueError, match="GOSS"):
        model.create_classifier(10, 10, learner="azoth", device="cpu", boosting_type="goss", subsample=.8)


def test_saved_threshold_and_holdout_metrics_use_raw_scores():
    rng = np.random.default_rng(4)
    X = rng.normal(size=(600, 4)).astype(np.float32)
    y = (X[:, 0] + rng.normal(size=600) > 0).astype(np.float32)
    cfg = train.TrainConfig(
        learner="azoth", device="cpu", num_threads=1, n_estimators=12,
        n_folds=0, holdout_fraction=.3, early_stopping_rounds=3,
    )
    result = train.train(X, y, cfg)
    _, hold = train_test_split(np.arange(len(y)), test_size=.3, stratify=y, random_state=cfg.seed)
    cal, ev = train_test_split(hold, test_size=.5, stratify=y[hold], random_state=cfg.seed)
    raw = model.predict_proba(result.model, X)
    assert result.isotonic_calibrator is None
    assert result.optimal_threshold == train._select_threshold(
        y[cal], raw[cal], mode=cfg.threshold_mode, beta=cfg.beta, max_fpr=None,
    )
    expected = train._compute_metrics(y[ev], raw[ev], result.optimal_threshold)
    assert result.metrics == expected


def test_tail_pilot_requires_dev_rows(db):
    with pytest.raises(ValueError, match="development cohort"):
        baseline._tail_pilot(SimpleNamespace(db=db), np.array([2, 3]))


@pytest.mark.parametrize("seeds", [1, 2])
def test_experiment_artifacts_cache_and_database_mutation(tmp_path, monkeypatch, seeds):
    """Exercise sampling, features, training, export and cache reuse together."""
    from collimator.demo import create_demo_db
    monkeypatch.setenv("COLLIMATOR_NUM_THREADS", "1")
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    db_path = tmp_path / "demo.db"
    create_demo_db(db_path, n_benign=200, n_malware=200, seed=7)
    output = tmp_path / "output"
    options = dict(
        output_dir=output, cache_dir=tmp_path / "cache", n_workers=1,
        learner="azoth", model_name="azoth", device="cpu", n_estimators=5,
        n_folds=0, holdout_fraction=.2, train_samples=200, max_test_samples=40,
        seed_search_k=seeds, save_all_seeds=seeds > 1, max_delta_step=5,
    )
    first = experiment.run_experiment(db_path, **options)
    assert first["train_config"]["max_delta_step"] == 5
    assert first["experiment_spec"]["train_config"]["max_delta_step"] == 5
    revision = cache_identity.model_revision(output)
    proof = json.loads((output / "training_provenance.json").read_text())
    assert proof["training_partitions"] == ["train"]
    assert proof["model_revision"] == revision
    cache_identity.require_reserved_dev(output)
    assert first["evaluation_revision"]
    assert first["score_space"] == "raw"
    row_file = tmp_path / "evaluation-ids.txt"
    row_file.write_text("\n".join(map(str, first["test_sample_row_ids"])))
    baseline_output = tmp_path / "baseline.json"
    baseline_args = SimpleNamespace(
        row_ids_file=row_file, db=db_path, cache_root=tmp_path / "baseline-cache",
        route="general", workers=1, output=baseline_output, pilot_reference=[],
    )
    # Compare the deployed artifact on precisely the screened dev rows, then reuse
    # its score cache. Both paths must preserve the cohort and held-out proof.
    comparison_output = tmp_path / "comparison.json"
    for comparisons in (None, [(output, comparison_output)]):
        assert baseline._score_subset(baseline_args, output, comparisons) == 0
        metrics = json.loads(baseline_output.read_text())
        assert metrics["evaluation_revision"] == first["evaluation_revision"]
        assert metrics["held_out"] is True
        assert metrics["n_rows"] == len(first["test_sample_row_ids"])
    assert json.loads(comparison_output.read_text()) == metrics
    pilot_output = tmp_path / "pilot.json"
    pilot_args = SimpleNamespace(**vars(baseline_args))
    pilot_args.output = pilot_output
    pilot_args.pilot_reference = [baseline_output]
    pilot_args.pilot_benign_cap = 4
    hashed_cohorts = []
    original_revision = cache_identity.evaluation_revision

    def track_revision(db, ids, **kwargs):
        hashed_cohorts.append(len(ids))
        return original_revision(db, ids, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(baseline, "PILOT_REFERENCE_TAIL_SIZE", 2)
        patch.setattr(cache_identity, "evaluation_revision", track_revision)
        assert baseline._score_subset(pilot_args, output) == 0
    pilot = json.loads(pilot_output.read_text())
    assert pilot["evaluation_scope"] == "tail_augmented_dev_pilot"
    assert pilot["pilot"]["reference_benign"] == 2
    source_rows = np.array(sorted(first["test_sample_row_ids"]), dtype="<i8")
    assert pilot["pilot"]["source_row_ids_sha256"] == hashlib.sha256(source_rows.tobytes()).hexdigest()
    assert pilot["pilot"]["references"] == [{"model_hash": metrics["model_hash_used"],
                                            "evaluation_revision": metrics["evaluation_revision"]}]
    assert pilot["evaluation_revision"] != metrics["evaluation_revision"]
    assert pilot["n_benign_holdout"] == 4
    assert pilot["n_malware_holdout"] == metrics["n_malware_holdout"]
    assert hashed_cohorts and set(hashed_cohorts) == {pilot["n_rows"]}
    assert pilot["n_rows"] < metrics["n_rows"]
    # Cache reuse must restore the keyed artifact without fitting another model.
    with monkeypatch.context() as patch:
        def unexpected_fit(*args, **kwargs):
            raise AssertionError("cached experiment tried to retrain")
        patch.setattr(train, "train", unexpected_fit)
        for model_file in (output / "models").glob("*"):
            model_file.unlink()
        (output / "model.onnx").write_bytes(b"another run")
        second = experiment.run_experiment(db_path, **options)
    assert second["experiment_key"] == first["experiment_key"]
    assert cache_identity.model_revision(output) == revision
    # In-place changes below max(id) must not reuse the completed experiment.
    row = first["test_sample_row_ids"][0]
    with sqlite3.connect(db_path) as conn:
        set_report(conn, row, {"risk": 11})
    third = experiment.run_experiment(db_path, **options)
    assert third["experiment_key"] != first["experiment_key"]
    assert third["evaluation_revision"] != first["evaluation_revision"]
    assert third["test_sample_row_ids"] == first["test_sample_row_ids"]
    capped_differently = experiment.run_experiment(db_path, **{**options, "max_delta_step": 2})
    assert capped_differently["experiment_key"] != third["experiment_key"]


def test_leaf_update_cap_reaches_cv_and_hard_negative_refits(monkeypatch):
    rng = np.random.default_rng(19)
    X = rng.normal(size=(1200, 4)).astype(np.float32)
    y = (X[:, 0] + .3 * rng.normal(size=1200) > 0).astype(np.float32)
    original = train._fit_model
    observed = []

    def fit(estimator, *args, **kwargs):
        assert estimator.get_params()["max_delta_step"] == 2
        original(estimator, *args, **kwargs)
        observed.append(estimator.booster_.params["max_delta_step"])

    monkeypatch.setattr(train, "_fit_model", fit)
    cfg = train.TrainConfig(learner="azoth", device="cpu", num_threads=1,
                            n_estimators=5, n_folds=2, holdout_fraction=.2,
                            hard_negative_fraction=.2, hard_negative_weight=5,
                            max_delta_step=2)
    result = train.train(X, y, cfg)
    assert observed == [2] * 6  # Two fits for each CV fold and the final model.
    assert result.model.booster_.params["max_delta_step"] == 2


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf")])
def test_invalid_leaf_update_cap_is_rejected(value):
    with pytest.raises(ValueError, match="max_delta_step"):
        train.TrainConfig(max_delta_step=value)
    with pytest.raises(ValueError, match="max_delta_step"):
        model.create_classifier(100, 10, learner="azoth", max_delta_step=value)


@pytest.mark.parametrize("partition", ["train", "evaluation"])
def test_live_label_changes_keep_captured_evaluation(tmp_path, monkeypatch, partition):
    """Relabeling before extraction and updates during fitting cannot abort a run."""
    from collimator.demo import create_demo_db

    monkeypatch.setenv("COLLIMATOR_NUM_THREADS", "1")
    monkeypatch.setenv("COLLIMATOR_DISABLE_FEATURE_GROUPS", "clusters")
    db_path = tmp_path / "demo.db"
    create_demo_db(db_path, n_benign=200, n_malware=200, seed=7)
    selected = []
    selected_test = []
    sample = experiment.sample_partitioned_reports
    revision = cache_identity.evaluation_revision
    extract = features.extract_partitioned_from_db
    extracted = []
    captured = []

    def select_then_relabel(*args, **kwargs):
        corpus = sample(*args, **kwargs)
        selected.extend(sorted((s.row_id, s.label) for s in corpus.train_samples))
        selected_test.extend(sorted((s.row_id, s.label) for s in corpus.test_samples))
        row_id, label = (selected if partition == "train" else selected_test)[0]
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE samples SET label=? WHERE id=?",
                         ("good" if label else "bad", row_id))
        return corpus

    def unexpected_live_scan(*args, **kwargs):
        pytest.fail("experiment reread live evaluation rows")

    def extract_selected(db, train_ids, test_ids, spec, **kwargs):
        assert train_ids == selected
        assert test_ids == selected_test
        matrices = extract(db, train_ids, test_ids, spec, **kwargs)
        np.testing.assert_array_equal(matrices[1], [label for _, label in selected])
        np.testing.assert_array_equal(matrices[3], [label for _, label in selected_test])
        captured.append(kwargs["identity"]["evaluation_revision"])
        # A subsequent update must not relabel or invalidate the extracted matrix.
        with sqlite3.connect(db_path) as conn:
            set_report(conn, selected_test[0][0], {"risk": 11})
        extracted.append(True)
        return matrices

    monkeypatch.setattr(experiment, "sample_partitioned_reports", select_then_relabel)
    monkeypatch.setattr(cache_identity, "evaluation_revision", unexpected_live_scan)
    monkeypatch.setattr(features, "extract_partitioned_from_db", extract_selected)
    result = experiment.run_experiment(
        db_path, output_dir=tmp_path / "output", cache_dir=tmp_path / "cache",
        n_workers=1, learner="azoth", model_name="azoth", device="cpu",
        n_estimators=5, n_folds=0, holdout_fraction=.2,
        train_samples=200, max_test_samples=40,
    )
    assert extracted == [True]
    assert result["evaluation_revision"] == captured[0]
    assert result["evaluation_revision"] != revision(db_path, result["test_sample_row_ids"])
    assert list((tmp_path / "cache").glob("vocabulary_*/feature_spec.json"))
