"""Tests for deployable Azoth specialist training overrides."""

from __future__ import annotations

import sys
import sqlite3
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import numpy as np
from scipy import sparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import azoth_specialist_suite as suite  # noqa: E402
import azoth_train_best as train_best  # noqa: E402

from collimator import train  # noqa: E402
from collimator.model import create_classifier  # noqa: E402
from collimator.demo import add_sample, create_schema  # noqa: E402


class _FakeModel:
    def __init__(self, *, constant: bool = False) -> None:
        self.constant = constant


def test_nightly_selection_skips_research_only_screens(tmp_path):
    route = "filegroups/text"
    candidate = {
        "route": route,
        "experiment_key": "screen",
        "train_config": {"num_leaves": 32},
        "feature_env": {"COLLIMATOR_CONTEXT_KEYWORDS": "1"},
        "sampled_test_metrics": {
            "avg_precision": 1.0, "roc_auc": 1.0,
            "n_malware_holdout": 100, "n_benign_holdout": 100,
        },
    }
    record = tmp_path / "screen.json"
    targets = [{"name": "text", "kind": "filegroup"}]
    record.write_text(json.dumps(candidate))
    assert train_best._select_best_run(tmp_path, route)
    assert route in suite._load_autocollie_best_per_route(tmp_path, targets)[0]
    record.write_text(json.dumps({**candidate, "research_only": True}))
    assert train_best._select_best_run(tmp_path, route) is None
    assert suite._load_autocollie_best_per_route(tmp_path, targets) == ({}, {}, {})


def test_missing_route_allowlist_fails_before_discovery_and_restores_env(tmp_path, monkeypatch):
    key = 'COLLIMATOR_ALLOWED_FEATURES_FILE'
    monkeypatch.setenv(key, '')
    with pytest.raises(FileNotFoundError):
        with suite._temporary_feature_env({key: str(tmp_path / 'missing.json')}):
            pytest.fail('must reject missing allowlist before vocabulary discovery')
    assert suite.os.environ[key] == ''
    assert suite.features.allowed_features() is None


def test_each_route_uses_its_own_allowlist(tmp_path, monkeypatch):
    key = 'COLLIMATOR_ALLOWED_FEATURES_FILE'
    monkeypatch.delenv(key, raising=False)
    first, second = tmp_path / 'first.json', tmp_path / 'second.json'
    first.write_text('["present:first"]')
    second.write_text('["present:second"]')
    for path, name in ((first, 'present:first'), (second, 'present:second')):
        with suite._temporary_feature_env({key: str(path)}):
            assert suite.features.allowed_features() == frozenset([name])
    assert key not in suite.os.environ
    assert suite.features.allowed_features() is None


def test_current_pe_config_discovers_confirmed_keywords_with_nightly_allowlist():
    """Exercise the same config loader and discovery used by nightly."""
    from collimator import model_config

    accepted = model_config.load("filetypes/pe")
    with suite._temporary_feature_env(accepted["feature_env"]):
        config = suite.features.feature_config_from_env()
        assert suite.features._keyword_sources() == ("ruleword", "descword", "contextword")
        for source, cap, selection in (("ruleword", 1000, "balanced_mi"),
                                       ("descword", 5000, "balanced_mi"),
                                       ("contextword", 1000, "frequency")):
            assert config.keyword_source_settings[source] == dict(
                selection=selection, vocab_max=cap, min_freq=5, candidate_max=100000)
        report = {"files": [{"type": "pe", "traits": [{
            "id": "metadata/network::curl_download_post", "desc": "Download via HTTP POST",
            "conf": 1.0, "crit": 3}], "ctx": [{"ln": 0, "s": "runtime fetch_token"}]}]}
        spec = suite.features.build_vocab([report] * 5, n_workers=1)
        assert spec.keyword_vocabs == {
            "ruleword": ["curl", "download", "post"],
            "descword": ["download", "http", "post", "via"],
            "contextword": ["fetch", "runtime", "token"],
        }
        assert spec.abi_version == 23
        assert spec.base_feature_abi == 20
        assert not any(f"{source}:*" in spec.feature_names for source in spec.keyword_vocabs)
        allowed = suite.features.allowed_features()
        assert all(suite.features._allowed_with_pair(name, allowed)
                   for name in spec.feature_names if name.split(":", 1)[0] not in spec.keyword_vocabs)


def test_initial_hessian_bound_catches_rar_but_not_deb():
    config = train.TrainConfig(learner="azoth", min_child_weight=5)
    blocked = suite._initial_split_blocker(config, n_benign=47, n_malware=16334)
    assert blocked["initial_hessian_upper_bound"] == pytest.approx(2 * 47**2 / 14742)
    assert blocked["two_leaf_hessian_minimum"] == 10
    assert suite._initial_split_blocker(config, n_benign=19843, n_malware=25) is None


@pytest.mark.parametrize("changes", [
    {"hard_negative_fraction": .1, "hard_negative_weight": 3},
    {"benign_filetype_weights": {"rar": 100}},
    {"boosting_type": "goss"},
    {"learner": "litmus-xg"},
    {"min_child_weight": .1},
])
def test_initial_hessian_bound_preserves_potentially_learnable_configurations(changes):
    config = train.TrainConfig(**{"learner": "azoth", "min_child_weight": 5, **changes})
    assert suite._initial_split_blocker(config, n_benign=47, n_malware=16334) is None


def test_initial_hessian_block_is_real_even_with_a_perfect_feature():
    y = np.r_[np.zeros(42), np.ones(14700)]
    X = sparse.csr_matrix(y[:, None])
    for seed in (42, 43, 44):
        model = create_classifier(42, 14700, learner="azoth", device="cpu",
                                  random_state=seed, n_estimators=4, num_threads=1,
                                  min_child_weight=5, min_child_samples=1, subsample=1)
        model.fit(X, y)
        assert suite.export.is_constant_predictor(model)
    # Initialization can rescue the same separable dataset. This is a model
    # change to validate separately, not something the skip guard enables.
    model.set_params(boost_from_average=False)
    model.fit(X, y)
    assert not suite.export.is_constant_predictor(model)


def _fake_extract(matrix, labels):
    def extract(*_args, identity=None, **_kwargs):
        if identity is not None:
            identity["train_row_ids"] = np.arange(len(labels), dtype=np.int64)
            identity["test_row_ids"] = np.array([], dtype=np.int64)
        return matrix, labels, matrix[:0], labels[:0]
    return extract


def test_rar_preflight_skips_seed_training_and_records_fallback(tmp_path, monkeypatch):
    from collimator import experiment
    monkeypatch.setenv('COLLIMATOR_ATTACK_FEATURES','1')
    captured=[]
    original_snapshot=experiment._collimator_env
    def snapshot():
        value=original_snapshot();captured.append(value);return value
    monkeypatch.setattr(experiment,'_collimator_env',snapshot)
    labels = np.r_[np.zeros(47), np.ones(16334)].astype(np.float32)
    matrix = sparse.csr_matrix((len(labels), 1), dtype=np.float32)
    spec = suite.features.FeatureSpec(total_features=2, feature_names=["test", "struct:inner_file_ratio"])
    monkeypatch.setattr(suite.cache_identity, "database_revision", lambda _: "test")
    monkeypatch.setattr(suite, "_fetch_rows", lambda *a, **k: [])
    monkeypatch.setattr(suite, "_ids_labels", lambda *a, **k: list(enumerate(labels)))
    monkeypatch.setattr(suite, "_align_train_file_types", lambda *a, **k: ["rar"] * len(labels))
    monkeypatch.setattr(suite.features, "build_vocab_from_db", lambda *a, **k: spec)
    def extract(db, train_ids, benchmark_ids, selected_spec, **kwargs):
        assert selected_spec.feature_names == ["test"]
        return _fake_extract(matrix, labels)(db, train_ids, benchmark_ids, selected_spec, **kwargs)

    monkeypatch.setattr(suite.features, "extract_partitioned_from_db", extract)
    monkeypatch.setattr(suite.train, "train", lambda *a, **k: pytest.fail("must not fit any seeds"))
    result = suite._train_one(
        db_path="unused", name="rar", kind="filetype", file_types=("rar",),
        output_dir=tmp_path, general_spec_path=tmp_path/"unused", general_spec=spec,
        mask_spec_path=None, feature_env={'COLLIMATOR_TEXT_METRICS_FULL':'1',
                                         'COLLIMATOR_DROP_FEATURE_PREFIXES': 'struct:inner_file_ratio'},
        config=train.TrainConfig(learner="azoth"),
        workers=1, max_id=1, filegroup_score_filter=False, skip_benchmark=True, n_seed_extras=2,
    )
    assert result["skip_reason"] == "unsplittable_initial_hessian"
    assert result["seed_health"]["attempts"] == []
    assert result["seed_health"]["target_members"] == 3
    assert captured[0]['COLLIMATOR_ATTACK_FEATURES']=='1'
    assert captured[0]['COLLIMATOR_TEXT_METRICS_FULL']=='1'


def test_route_keyword_selection_environment_reaches_every_seed(tmp_path, monkeypatch):
    from collimator import keywords

    monkeypatch.setenv("COLLIMATOR_DESCRIPTION_KEYWORD_SELECTION", "frequency")
    labels = np.tile([0, 1], 20).astype(np.float32)
    matrix = sparse.csr_matrix(np.column_stack((labels, 1 - labels)), dtype=np.float32)
    spec = suite.features.FeatureSpec(total_features=2, feature_names=["descword:bad", "descword:good"])
    spec.save = lambda path: None
    monkeypatch.setattr(suite.cache_identity, "database_revision", lambda _: "test")
    monkeypatch.setattr(suite, "_fetch_rows", lambda *a, **k: [])
    monkeypatch.setattr(suite, "_ids_labels", lambda *a, **k: list(enumerate(labels)))
    monkeypatch.setattr(suite, "_align_train_file_types", lambda *a, **k: ["pe"] * len(labels))
    monkeypatch.setattr(suite.features, "build_vocab_from_db", lambda *a, **k: spec)
    monkeypatch.setattr(suite.features, "extract_partitioned_from_db", _fake_extract(matrix, labels))
    seen = []

    def fit(x, y, config, **kwargs):
        _, selected = keywords.select_for_fit(x, y, kwargs["feature_names"])
        assert selected["descword"]["selected"] == 1
        assert selected["descword"]["selection"] == "balanced_mi"
        seen.append(config.seed)

    class FinishedFits(Exception):
        pass

    def ensemble(**kwargs):
        for seed in (43, 44, 45):
            kwargs["fit_seed"](seed)
            assert keywords.settings_from_env()["descword"]["selection"] == "frequency"
        raise FinishedFits

    monkeypatch.setattr(suite.train, "train", fit)
    monkeypatch.setattr(suite, "_train_healthy_seed_ensemble", ensemble)
    with pytest.raises(FinishedFits):
        suite._train_one(
            db_path="unused", name="pe", kind="filetype", file_types=("pe",),
            output_dir=tmp_path, general_spec_path=tmp_path / "unused", general_spec=spec,
            mask_spec_path=None, feature_env={"COLLIMATOR_DESCRIPTION_KEYWORD_SELECTION": "balanced_mi",
                "COLLIMATOR_DESCRIPTION_KEYWORD_VOCAB_MAX": "1", "COLLIMATOR_DESCRIPTION_KEYWORD_MIN_FREQ": "1"},
            config=train.TrainConfig(learner="azoth", min_child_weight=.1),
            workers=1, max_id=1, filegroup_score_filter=False, skip_benchmark=True)
    assert seen == [43, 44, 45]


def _fake_train_result(
    roc_auc: float,
    *,
    avg_precision: float = 0.8,
    f1: float = 0.7,
    constant: bool = False,
):
    return SimpleNamespace(
        model=_FakeModel(constant=constant),
        metrics={
            "roc_auc": roc_auc,
            "avg_precision": avg_precision,
            "f1": f1,
        },
    )


def test_seed_health_rejects_constant_inverted_and_nonfinite_models(monkeypatch) -> None:
    monkeypatch.setattr(
        suite.export,
        "is_constant_predictor",
        lambda model: model.constant,
    )

    assert suite._seed_health_failure(
        _fake_train_result(0.99), min_roc_auc=0.5,
    ) is None
    assert "constant predictor" in suite._seed_health_failure(
        _fake_train_result(0.99, constant=True), min_roc_auc=0.5,
    )
    assert "below seed-health minimum" in suite._seed_health_failure(
        _fake_train_result(0.0058), min_roc_auc=0.5,
    )
    assert "non-finite" in suite._seed_health_failure(
        _fake_train_result(float("nan")), min_roc_auc=0.5,
    )


def test_seed_ensemble_retries_until_requested_healthy_size(monkeypatch) -> None:
    monkeypatch.setattr(
        suite.export,
        "is_constant_predictor",
        lambda model: model.constant,
    )
    auc_by_seed = {42: 0.0058, 43: 0.984, 44: 0.9992, 45: 0.97}

    accepted, attempts = suite._train_healthy_seed_ensemble(
        name="c",
        base_seed=42,
        target_members=3,
        retry_budget=3,
        min_roc_auc=0.5,
        fit_seed=lambda seed: _fake_train_result(auc_by_seed[seed]),
    )

    assert [seed for seed, _result in accepted] == [43, 44, 45]
    assert [attempt["seed"] for attempt in attempts] == [42, 43, 44, 45]
    assert attempts[0]["accepted"] is False
    assert "roc_auc=0.0058" in attempts[0]["reason"]
    assert all(attempt["accepted"] for attempt in attempts[1:])


def test_seed_health_accepts_perfect_metric_roundoff_without_wasting_retries(monkeypatch):
    monkeypatch.setattr(suite.export, "is_constant_predictor", lambda model: model.constant)
    accepted, attempts = suite._train_healthy_seed_ensemble(
        name="html", base_seed=42, target_members=3, retry_budget=3,
        min_roc_auc=0.5,
        fit_seed=lambda seed: _fake_train_result(1.0, avg_precision=1.0000000000000002),
    )
    assert [seed for seed, _ in accepted] == [42, 43, 44]
    assert len(attempts) == 3
    # The audit retains the measured value, not a rewritten metric.
    assert attempts[0]["avg_precision"] == 1.0000000000000002


def test_pinned_ensemble_preserves_nonconsecutive_members_without_replacements(monkeypatch):
    monkeypatch.setattr(suite.export, 'is_constant_predictor', lambda model: model.constant)
    called = []
    def fit(seed):
        called.append(seed)
        return _fake_train_result(.1 if seed == 44 else .99)
    accepted, attempts = suite._train_healthy_seed_ensemble(
        name='pinned', base_seed=42, target_members=2, retry_budget=3,
        min_roc_auc=.5, fit_seed=fit, requested_seeds=[42,44])
    assert called == [42,44]
    assert [seed for seed, _ in accepted] == [42]
    assert len(attempts) == 2  # Caller rejects incomplete membership; no seed 43/45.


def test_pinned_single_seed_does_not_expand_to_the_global_default(monkeypatch):
    monkeypatch.setattr(suite.export, 'is_constant_predictor', lambda model: model.constant)
    accepted, attempts = suite._train_healthy_seed_ensemble(
        name='rust', base_seed=42, target_members=1, retry_budget=3,
        min_roc_auc=.5, fit_seed=lambda seed: _fake_train_result(.99), requested_seeds=[43])
    assert [seed for seed, _ in accepted] == [43]
    assert len(attempts) == 1


@pytest.mark.parametrize("value", [-0.000001, 1.000001, float("inf"), float("nan")])
def test_seed_health_still_rejects_invalid_metrics(monkeypatch, value):
    monkeypatch.setattr(suite.export, "is_constant_predictor", lambda model: model.constant)
    assert suite._seed_health_failure(_fake_train_result(1., avg_precision=value), min_roc_auc=.5)
    assert suite._seed_health_failure(_fake_train_result(.5 - 1e-13), min_roc_auc=.5)


def test_seed_ensemble_stops_after_retry_budget_is_exhausted(monkeypatch) -> None:
    monkeypatch.setattr(
        suite.export,
        "is_constant_predictor",
        lambda model: model.constant,
    )

    accepted, attempts = suite._train_healthy_seed_ensemble(
        name="broken",
        base_seed=42,
        target_members=3,
        retry_budget=2,
        min_roc_auc=0.5,
        fit_seed=lambda _seed: _fake_train_result(0.1),
    )

    assert accepted == []
    assert len(attempts) == 5
    assert all(attempt["accepted"] is False for attempt in attempts)


def test_parse_train_overrides_coerces_train_config_values() -> None:
    parsed = suite._parse_train_overrides(
        [
            "filetypes/pe:num_leaves=160",
            "filetypes/pe:max_delta_step=2.5",
            "filetypes/pe:learning_rate=0.03",
            "filetypes/pe:threshold_fpr_target=0.000003",
            'filetypes/pe:benign_filetype_weights={"pe": 2.5}',
            "filetypes/pe:min_child_samples=null",
        ],
    )

    assert parsed["filetypes/pe"]["num_leaves"] == 160
    assert parsed["filetypes/pe"]["max_delta_step"] == 2.5
    assert parsed["filetypes/pe"]["learning_rate"] == 0.03
    assert parsed["filetypes/pe"]["threshold_fpr_target"] == 0.000003
    assert parsed["filetypes/pe"]["benign_filetype_weights"] == {"pe": 2.5}
    assert parsed["filetypes/pe"]["min_child_samples"] is None


def test_parse_train_overrides_coerces_every_float_train_config_field() -> None:
    import dataclasses

    from collimator.train import TrainConfig

    floats = [f.name for f in dataclasses.fields(TrainConfig) if f.type in (float, "float", "float | None")]
    assert "scale_pos_weight_mult" in floats
    parsed = suite._parse_train_overrides([f"filetypes/rust:{name}=4" for name in floats])["filetypes/rust"]
    assert {name for name, value in parsed.items() if not isinstance(value, (int, float))} == set()


def test_parse_train_overrides_rejects_unknown_train_config_field() -> None:
    with pytest.raises(ValueError, match="not a TrainConfig field"):
        suite._parse_train_overrides(["pe:this_is_not_real=1"])


def test_parse_train_overrides_rejects_non_deployable_learner_override() -> None:
    with pytest.raises(ValueError, match="not a TrainConfig field"):
        suite._parse_train_overrides(["pe:learner=litmus-xg"])


def test_route_train_config_accepts_short_and_full_route_keys() -> None:
    base = train.TrainConfig(learner="azoth", n_estimators=400, num_leaves=96)
    target = {"name": "pe", "kind": "filetype"}
    overrides = suite._parse_train_overrides(
        [
            "pe:n_estimators=250",
            "filetypes/pe:num_leaves=160",
            "filetypes/pe:max_delta_step=2.5",
        ],
    )

    got = suite._route_train_config(base, target, overrides)

    assert got.n_estimators == 250
    assert got.num_leaves == 160
    assert got.max_delta_step == 2.5
    assert base.max_delta_step == 0
    assert base.n_estimators == 400
    assert base.num_leaves == 96


def test_explicit_overrides_beat_an_autocollie_pick_under_the_prefixed_key() -> None:
    base = train.TrainConfig(learner="azoth", n_estimators=400)
    targets = [{"name": "perl", "kind": "filetype"}, {"name": "text", "kind": "filegroup"},
               {"name": "go", "kind": "filetype"}]
    auto = {"filetypes/perl": {"n_estimators": 250, "hard_negative_weight": 3.0, "num_leaves": 31},
            "filegroups/text": {"n_estimators": 250}, "filetypes/go": {"n_estimators": 300}}
    explicit = suite._parse_train_overrides(
        ["perl:n_estimators=800", "perl:hard_negative_weight=10", "filegroups/text:n_estimators=500"])

    merged = suite._explicit_overrides_win(targets, auto, explicit)

    perl = suite._route_train_config(base, targets[0], merged)
    assert (perl.n_estimators, perl.hard_negative_weight, perl.num_leaves) == (800, 10.0, 31)
    assert suite._route_train_config(base, targets[1], merged).n_estimators == 500
    assert suite._route_train_config(base, targets[2], merged).n_estimators == 300   # nothing explicit
    assert auto["filetypes/perl"]["n_estimators"] == 250                            # inputs untouched


def test_route_train_config_accepts_filegroup_route_key() -> None:
    base = train.TrainConfig(learner="azoth", reg_lambda=1.0)
    target = {"name": "scripts", "kind": "filegroup"}
    overrides = suite._parse_train_overrides(["filegroups/scripts:reg_lambda=3.5"])

    got = suite._route_train_config(base, target, overrides)

    assert got.reg_lambda == 3.5
    assert base.reg_lambda == 1.0


@pytest.mark.parametrize("saved,expected", [(64, 8), (4, 4), (None, 8), (0, 8), (-1, 8)])
def test_route_replay_cannot_exceed_current_thread_budget(saved, expected):
    base = train.TrainConfig(learner="azoth", num_threads=8)
    overrides = {"filetypes/deb": {"num_threads": saved, "num_leaves": 96}}
    got = suite._route_train_config(base, {"name": "deb", "kind": "filetype"}, overrides)
    assert got.num_threads == expected
    assert got.num_leaves == 96
    assert overrides["filetypes/deb"]["num_threads"] == saved


@pytest.mark.parametrize("group,spellings", [
    ("documents", ("ooxml", "docx", "xlsx", "ole_doc", "doc", "ole")),
    ("scripts", ("vbs", "vbscript")),
    ("bytecode", ("python_bytecode", "python-bytecode", "pyc")),
    ("archives", ("jar", "war", "ear", "apk_android", "apk", "tar.gz", "tgz", "msi")),
    ("text", ("text", "ini", "toml")),
])
def test_group_training_fetches_canonical_and_historical_types(tmp_path, monkeypatch, group, spellings):
    path = tmp_path / "samples.sqlite"
    with sqlite3.connect(path) as conn:
        create_schema(conn)
        # Digests ending in ff hash to the training partition.
        for i, ft in [*enumerate(spellings, 1), (999, "elf")]:
            add_sample(conn, sample_id=i, sha256=f"{i:062x}ff", label="bad", file_type=ft,
                       report={"risk": 4})
    monkeypatch.delenv("COLLIMATOR_OOF_FOLD_EXCLUDE", raising=False)
    monkeypatch.delenv("EXP_OOF_FOLD_EXCLUDE", raising=False)
    rows = suite._fetch_rows(path, file_types=suite.DEPLOYMENT_GROUPS[group], max_id=999,
                             min_score=None, min_malware_score=4)
    assert {row[0] for row in rows} == set(range(1, len(spellings) + 1))
    assert all(not row[2] for row in rows)  # an ff split key is training-only
    assert suite._count_rows(path, file_types=suite.DEPLOYMENT_GROUPS[group], max_id=999,
                             min_score=None)["bad"] == len(spellings)


def test_specialist_eligibility_merges_alias_support_before_filtering(tmp_path, monkeypatch):
    path = tmp_path / 'eligibility.sqlite'
    with sqlite3.connect(path) as db:
        create_schema(db)
        rows = ([('bad','ole')]*4 + [('good','ole')]*3 +
                [('bad','doc')]*3 + [('good','doc')]*4 + [('bad','pe'),('good','pe')])
        for i, (label, file_type) in enumerate(rows, 1):
            add_sample(db, sha256=f"{i:064x}", label=label, file_type=file_type, report={"risk": 4})
    result = suite._eligible_filetypes(path, max_id=100, min_score=None, min_bad=5, min_good=5)
    assert len(result) == 1
    assert result[0]['name'] == 'ole_doc'
    assert result[0]['bad'] == result[0]['good'] == 7
    assert {'ole','doc','xls','ole_doc'} <= set(result[0]['file_types'])


def _fake_meminfo(tmp_path: Path, avail_gb: float) -> Path:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        f"MemTotal:       264000000 kB\nMemAvailable:   {int(avail_gb * 1024 * 1024)} kB\n",
    )
    return meminfo


@pytest.fixture
def meminfo_at(tmp_path, monkeypatch):
    """Point the clamp's /proc/meminfo read at a synthetic MemAvailable."""

    real_open = open

    def _install(avail_gb: float) -> None:
        path = _fake_meminfo(tmp_path, avail_gb)

        def fake_open(file, *args, **kwargs):
            if file == "/proc/meminfo":
                return real_open(path, *args, **kwargs)
            if file == "/proc/spl/kstat/zfs/arcstats":
                raise FileNotFoundError(file)
            return real_open(file, *args, **kwargs)

        monkeypatch.setattr("builtins.open", fake_open)

    return _install


def test_fit_mem_budget_splits_headroom_across_concurrent_suites(
    meminfo_at, monkeypatch,
) -> None:
    meminfo_at(200)
    monkeypatch.delenv("AZOTH_MEM_RESERVE_GB", raising=False)
    monkeypatch.delenv("AZOTH_CONCURRENT_SUITES", raising=False)
    assert suite.fit_mem_budget_gb() == pytest.approx(168)  # 200 - 32 reserved
    # Two suites sharing the box each admit fits against half the headroom.
    monkeypatch.setenv("AZOTH_CONCURRENT_SUITES", "2")
    assert suite.fit_mem_budget_gb() == pytest.approx(84)
    meminfo_at(8)  # less free than the reserve: nothing to spare, never negative
    assert suite.fit_mem_budget_gb() == 0


def test_finished_chain_releases_memory_for_waiting_pe(meminfo_at, tmp_path, monkeypatch):
    meminfo_at(110)
    monkeypatch.setenv('AZOTH_MEM_RESERVE_GB', '32')
    monkeypatch.setenv('AZOTH_CONCURRENT_SUITES', '2')
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    policy = tmp_path / 'memory-shares'
    policy.write_text('2\n')
    queue = [{'mem_gb': 65.8}]
    budget = suite.fit_mem_budget_gb()
    assert budget == pytest.approx(39)
    assert suite.next_fit(queue, 0, 0, budget, 4, budget) is None
    policy.write_text('1\n')
    budget = suite.fit_mem_budget_gb()
    assert budget == pytest.approx(78)
    assert suite.next_fit(queue, 0, 0, budget, 4, budget) == {'mem_gb': 65.8}


def test_idle_suite_admits_fit_larger_than_its_share(meminfo_at, tmp_path, monkeypatch):
    # 2026-11-04: PE needed 65.8 GiB, each of two suites saw half of ~113 GiB,
    # so prod idled 5h until the fold chain exited.
    meminfo_at(145)
    monkeypatch.setenv('AZOTH_MEM_RESERVE_GB', '32')
    monkeypatch.setenv('AZOTH_CONCURRENT_SUITES', '2')
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    share = suite.fit_mem_budget_gb()
    assert share == pytest.approx(56.5)
    assert suite.next_fit([{'mem_gb': 65.8}], 0, 0, share, 4, share) is None
    assert suite.admit_oversize_fit('pe', 65.8, share)
    # The ticket is held: a sibling suite cannot also claim the whole box.
    assert (tmp_path / 'oversize.json').exists()
    suite.release_oversize_admission()
    # A fit that fits its share takes the normal path, and one larger than
    # the whole box's free RAM still waits.
    assert not suite.admit_oversize_fit('small', 10, share)
    assert not suite.admit_oversize_fit('huge', 120, share)
    assert not (tmp_path / 'oversize.json').exists()


def test_oversize_admission_respects_sibling_ticket(meminfo_at, tmp_path, monkeypatch):
    import subprocess
    import sys

    meminfo_at(145)
    monkeypatch.setenv('AZOTH_MEM_RESERVE_GB', '32')
    monkeypatch.setenv('AZOTH_CONCURRENT_SUITES', '2')
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    sibling = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    try:
        start = Path(f'/proc/{sibling.pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
        (tmp_path / 'oversize.json').write_text(json.dumps(dict(pid=sibling.pid, start=start)))
        assert not suite.admit_oversize_fit('pe', 65.8, suite.fit_mem_budget_gb())
    finally:
        sibling.kill()
        sibling.wait()


def _fit_jobs(*sizes):
    return [{'target': {'name': name, 'kind': 'filetype'}, 'mem_gb': gb} for name, gb in sizes]


def _echo_fit(job):
    return {'name': job['target']['name'], 'kind': 'filetype'}


def test_scheduler_starts_oversize_head_while_sibling_chain_runs(meminfo_at, tmp_path, monkeypatch):
    import concurrent.futures

    meminfo_at(145)
    monkeypatch.setenv('AZOTH_MEM_RESERVE_GB', '32')
    monkeypatch.setenv('AZOTH_CONCURRENT_SUITES', '2')
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setattr(suite.time, 'sleep', lambda _s: None)
    recorded = []
    suite._schedule_fits(
        _fit_jobs(('pe', 65.8), ('scripts', 34.5), ('lua', 1.6)), 4,
        lambda job, payload, _s: recorded.append((job['target']['name'], payload.get('error'))),
        lambda: concurrent.futures.ThreadPoolExecutor(4), fit=_echo_fit,
    )
    assert sorted(recorded) == [('lua', None), ('pe', None), ('scripts', None)]
    assert not (tmp_path / 'oversize.json').exists()


def test_scheduler_still_waits_when_sibling_holds_the_ticket(meminfo_at, tmp_path, monkeypatch):
    import concurrent.futures
    import subprocess
    import sys

    meminfo_at(145)
    monkeypatch.setenv('AZOTH_MEM_RESERVE_GB', '32')
    monkeypatch.setenv('AZOTH_CONCURRENT_SUITES', '2')
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setenv('COLLIMATOR_FIT_WAIT_SECONDS', '0.05')
    real_sleep = suite.time.sleep
    monkeypatch.setattr(suite.time, 'sleep', lambda _s: real_sleep(0.02))
    sibling = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    try:
        start = Path(f'/proc/{sibling.pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
        (tmp_path / 'oversize.json').write_text(json.dumps(dict(pid=sibling.pid, start=start)))
        recorded = []
        with pytest.raises(MemoryError):
            suite._schedule_fits(
                _fit_jobs(('pe', 65.8)), 4, lambda *a: recorded.append(a),
                lambda: concurrent.futures.ThreadPoolExecutor(4), fit=_echo_fit,
            )
        assert recorded == []
        assert json.loads((tmp_path / 'oversize.json').read_text())['pid'] == sibling.pid
    finally:
        sibling.kill()
        sibling.wait()


def test_fit_mem_budget_is_none_when_meminfo_unreadable(monkeypatch) -> None:
    real_open = open

    def fake_open(file, *args, **kwargs):
        if file == "/proc/meminfo":
            raise OSError("no /proc on this platform")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)
    assert suite.fit_mem_budget_gb() is None


def test_fit_mem_estimate_uses_last_measurement_with_margin(monkeypatch) -> None:
    monkeypatch.delenv("AZOTH_MEM_PER_FIT_GB", raising=False)
    assert suite.fit_mem_estimate_gb({"pe": 20.0}, "pe") == pytest.approx(24.0)
    # Never measured: assume the heaviest known fit, as the old clamp did.
    assert suite.fit_mem_estimate_gb({"pe": 20.0}, "lua") == 28.0


def test_next_fit_packs_small_fits_but_never_starves_the_head() -> None:
    def fits(*gbs: float) -> list[dict]:
        return [{"mem_gb": gb} for gb in gbs]

    # An idle pool must not bypass the memory budget.
    assert suite.next_fit(fits(90, 1), 0, 0, 40, 8) is None
    # Small fits pack in beside a running one while they fit.
    assert suite.next_fit(fits(5, 5), 30, 1, 40, 8) == {"mem_gb": 5}
    # The head doesn't fit: wait, even though a smaller fit behind it would.
    queue = fits(20, 1)
    assert suite.next_fit(queue, 30, 1, 40, 8) is None
    assert queue == fits(20, 1)
    # The concurrency cap holds regardless of memory.
    assert suite.next_fit(fits(1), 1, 8, 40, 8) is None
    # Without a budget (no /proc), only the concurrency cap applies.
    assert suite.next_fit(fits(90), 90, 1, None, 8) == {"mem_gb": 90}


def test_next_fit_also_needs_the_ram_free_right_now() -> None:
    # Within the start-of-suite budget, but the box has less free now (the
    # other chain or the scan server grew): wait rather than overcommit.
    assert suite.next_fit([{"mem_gb": 10}], 5, 1, 40, 8, free_gb=8) is None
    assert suite.next_fit([{"mem_gb": 10}], 5, 1, 40, 8, free_gb=12) == {"mem_gb": 10}
    assert suite.next_fit([{"mem_gb": 10}], 0, 0, 40, 8, free_gb=0) is None


def test_fit_mem_file_round_trips_and_tolerates_garbage(tmp_path) -> None:
    path = tmp_path / "fit-mem" / "azoth.json"
    assert suite._load_fit_mem(path) == {}  # first run: nothing measured
    suite._save_fit_mem(path, {"pe": 21.5, "lua": 0.6})
    assert suite._load_fit_mem(path) == {"pe": 21.5, "lua": 0.6}
    for garbage in ("not json", "[1, 2]", '{"pe": null}'):
        path.write_text(garbage)
        assert suite._load_fit_mem(path) == {}


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="needs Linux /proc")
def test_tree_rss_counts_the_fit_and_its_workers() -> None:
    import os
    import subprocess
    import sys

    def rss_kb(pid: int) -> int:
        with open(f"/proc/{pid}/status") as status:
            return next(int(line.split()[1]) for line in status if line.startswith("VmRSS:"))

    worker = subprocess.Popen(
        [sys.executable, "-c", "import time; b = bytearray(64 << 20); time.sleep(10)"],
    )
    try:
        for _ in range(50):  # wait for the worker to allocate
            if rss_kb(worker.pid) > 60 << 10:
                break
            __import__("time").sleep(0.1)
        total = suite._tree_rss_kb(os.getpid())
        assert total >= rss_kb(os.getpid()) + (60 << 10)
        # Only the fixed slice of workers counts toward a route's slot.
        assert suite._tree_rss_kb(os.getpid(), largest_descendants=1) >= rss_kb(os.getpid()) + (60 << 10)
        assert suite._tree_rss_kb(os.getpid(), largest_descendants=0) < total - (50 << 10)
    finally:
        worker.kill()
        worker.wait()
    assert suite._tree_rss_kb(worker.pid) == 0  # gone: counts nothing


def test_allowlist_family_entry_admits_discovered_tiered_quadgrams():
    from collimator import features
    allowed = frozenset({"tierbi:a + b", "tierquad:*"})
    assert features._allowed_with_pair("tierquad:n:a + n:b + n:c + n:d", allowed)
    assert not features._allowed_with_pair("tiertri:n:a + n:b + n:c", allowed)
    assert not features._allowed_with_pair("tierquad:n:a + n:b + n:c + n:d", frozenset({"tierbi:a + b"}))


def _rows(ids, *, test_ids=()):
    return [(i, i % 2, i in test_ids, f"ft{i}") for i in ids]


def test_align_train_file_types_follows_extracted_rows_not_selection_order():
    rows = _rows([30, 10, 20, 99], test_ids={99})
    got = suite._align_train_file_types(rows, np.array([10, 20, 30]), name="js")
    assert list(got) == ["ft10", "ft20", "ft30"]


def test_align_train_file_types_tolerates_a_few_dropped_rows(caplog):
    rows = _rows(range(1, 201))
    extracted = np.array([i for i in range(1, 201) if i not in (7, 150)])
    with caplog.at_level("WARNING", logger="azoth_specialist_suite"):
        got = suite._align_train_file_types(rows, extracted, name="js")
    assert list(got) == [f"ft{i}" for i in extracted]
    assert "dropped 2/200 training rows (1.0000%)" in caplog.text
    assert "[7, 150]" in caplog.text


def test_align_train_file_types_rejects_more_than_the_limit():
    rows = _rows(range(1, 201))
    extracted = np.array(range(4, 201))  # 3/200 = 1.5%
    with pytest.raises(ValueError, match=r"dropped 3/200 .*over the 1.00% limit"):
        suite._align_train_file_types(rows, extracted, name="js")


def test_align_train_file_types_rejects_ids_that_were_never_selected():
    with pytest.raises(ValueError, match="not selected"):
        suite._align_train_file_types(_rows([1, 2, 3]), np.array([1, 4]), name="js")


def test_align_train_file_types_describes_dropped_rows(tmp_path, caplog):
    from collimator import data

    db = tmp_path / "samples.db"
    with sqlite3.connect(db) as conn:
        create_schema(conn)
        add_sample(conn, sample_id=1, sha256=f"{1:064x}", label="good", report={}, file_type="javascript")
        add_sample(conn, sample_id=2, sha256=f"{2:064x}", label="good", report=None, file_type="javascript")
        add_sample(conn, sample_id=3, sha256=f"{3:064x}", label="bad", file_type="javascript", outcome=None)
    state = data.describe_rows(db, [1, 2, 3, 404])
    assert state[1]["detail_null"] is False
    assert state[2]["detail_null"] is True
    assert state[3]["outcome"] is None and state[3]["detail_null"] is None
    assert 404 not in state

    rows = _rows(range(1, 1_001))
    extracted = np.array([i for i in range(1, 1_001) if i != 2])
    with caplog.at_level("WARNING", logger="azoth_specialist_suite"):
        suite._align_train_file_types(rows, extracted, name="js", db_path=db)
    assert "dropped row 2 now:" in caplog.text
    assert "'detail_null': True" in caplog.text


def test_shared_vocabulary_options_need_a_directory_and_a_fold_for_every_row(monkeypatch, tmp_path):
    rows = suite._FetchedRows()
    rows.folds.update({1: 0, 2: 1, 3: None})
    ids_labels = [(1, 0), (2, 1)]
    monkeypatch.delenv("COLLIMATOR_SHARED_VOCAB_DIR", raising=False)
    assert suite._shared_vocabulary_options(rows, ids_labels) == {}
    monkeypatch.setenv("COLLIMATOR_SHARED_VOCAB_DIR", str(tmp_path))
    assert suite._shared_vocabulary_options(rows, ids_labels) == {
        "shared_cache_dir": tmp_path, "row_folds": [0, 1]}
    assert suite._shared_vocabulary_options(rows, [(1, 0), (3, 1)]) == {}   # a test row has no fold
    assert suite._shared_vocabulary_options([(1, 0, False, "go")], ids_labels) == {}  # plain list: no folds


def test_fetched_rows_are_still_a_plain_list_of_tuples():
    rows = suite._FetchedRows()
    rows.append((1, 0, False, "go"))
    assert rows == [(1, 0, False, "go")] and suite._ids_labels(rows, test=False) == [(1, 0)]
