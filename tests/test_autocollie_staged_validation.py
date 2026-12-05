from pathlib import Path
import json
import shutil
import subprocess
import sys

import pytest

from collimator import bundle, cache_identity
from scripts import autocollie_validate_staged as staged
from scripts.autocollie_validate_staged import copy_inputs, read_candidate


KEY = "aabbccddeeff0011"


@pytest.fixture
def scoped_stage(tmp_path):
    repo = tmp_path / "repo"
    source = tmp_path / "source"
    target = "filegroups/data_recovery"
    for route in ("general", target):
        directory = source / route
        directory.mkdir(parents=True)
        (directory / "model.onnx").write_bytes(route.encode())
        (directory / "feature_spec.json").write_text("{}")
        cache_identity.write_training_provenance(directory)
    bundle.atomic_write_json(repo / "out/experiments/azoth/runs" / f"{KEY}.json", {
        "experiment_key": KEY, "route": target, "research_only": True,
    })
    bundle.atomic_write_json(source / "specialists.json", {"results": [
        {"kind": "general", "name": "general"},
        {"kind": "filegroup", "name": "data_recovery", "file_types": ["data", "dat"]},
    ]})
    bundle.atomic_write_json(source / "scoped-filegroups.json", {"data": [target]})
    return repo, source, cache_identity.model_revision(source / target)


def test_staged_validation_preserves_scoped_model_and_isolates_input_files(tmp_path, scoped_stage):
    repo, source, revision = scoped_stage
    target, summary, directories, scopes = read_candidate(repo, KEY, source, revision, source / "scoped-filegroups.json")
    output = tmp_path / "isolated"
    copy_inputs(output, summary, directories, scopes)

    assert read_candidate(repo, KEY, output, revision, output / "scoped-filegroups.json")[0] == target
    staged_summary = json.loads((output / "specialists.json").read_text())
    assert staged_summary["results"][1]["output_dir"] == str(output / target)
    model = Path(target) / "model.onnx"
    (output / model).write_bytes(b"changed output")
    assert (source / model).read_bytes() == target.encode()


def test_staged_validation_requires_scope_and_matching_saved_weights(scoped_stage):
    repo, source, revision = scoped_stage
    with pytest.raises(ValueError, match="requires an explicit scoped filegroup registry"):
        read_candidate(repo, KEY, source, revision, None)
    with pytest.raises(ValueError, match="do not match the requested revision"):
        read_candidate(repo, KEY, source, "b" * 64, source / "scoped-filegroups.json")
    bundle.atomic_write_json(source / "scoped-filegroups.json", {"text": ["filegroups/data_recovery"]})
    with pytest.raises(ValueError, match="summary filetypes disagree"):
        read_candidate(repo, KEY, source, revision, source / "scoped-filegroups.json")


@pytest.mark.parametrize("mismatch", ["feature_spec.json", "model.onnx"])
def test_staged_validation_reuses_scores_only_for_identical_inputs(tmp_path, scoped_stage, mismatch):
    repo, source, revision = scoped_stage
    route, summary, directories, scopes = read_candidate(
        repo, KEY, source, revision, source / "scoped-filegroups.json",
    )
    reference = tmp_path / "reference"
    shutil.copytree(source, reference)
    (reference / "general/threshold_scores.npz").write_bytes(b"general scores")
    (reference / route / "calibration_scores.npz").write_bytes(b"specialist scores")
    (reference / route / mismatch).write_text("{}\n")

    output = tmp_path / "isolated"
    copy_inputs(output, summary, directories, scopes, reuse_scores_from=reference)

    assert (output / "general/threshold_scores.npz").read_bytes() == b"general scores"
    assert not (output / route / "calibration_scores.npz").exists()


def test_full_staged_validation_uses_normal_gates_and_records_the_pinned_inputs(scoped_stage, monkeypatch):
    repo, source, revision = scoped_stage
    baseline = repo.parent / "baseline"
    bundle.atomic_write_json(baseline / "config.json", {"max_id": 100})
    monkeypatch.setattr(staged, "REPO", repo)
    monkeypatch.setattr(sys, "argv", ["validate-staged", "--key", KEY, "--staged-root", str(source),
                                     "--model-revision", revision, "--db", "local", "--snapshot-max-id", "100",
                                     "--baseline", str(baseline)])
    calls = []

    def verify_command(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(staged.subprocess, "run", verify_command)
    assert staged.main() == 0
    receipt, = (repo / "out/autocollie/staged-validation").glob("*/autocollie-staged-validation.json")
    payload = json.loads(receipt.read_text())
    assert payload["status"] == "passed" and payload["model_revision"] == revision
    assert "--check-inputs-only" in calls[0]
    assert calls[1][:2] == ["make", "azoth-validate"]
    assert f"AZOTH_ROOT={receipt.parent}" in calls[1]
    assert f"AZOTH_SCOPED_FILEGROUP_ROUTES={receipt.parent / 'scoped-filegroups.json'}" in calls[1]
    assert {"THRESHOLD_MAX_ID=100", "AZOTH_SKIP_LITMUS_VALIDATE=0"} <= set(calls[1])
    assert not (source / "validate.log").exists()


@pytest.mark.parametrize("validation_status", [0, 1])
def test_staged_promotion_updates_nightly_only_after_gates(scoped_stage, monkeypatch, validation_status):
    repo, source, revision = scoped_stage
    route = "filegroups/data_recovery"
    deployed = repo.parent / "published"
    trained = repo.parent / "trained"
    shutil.copytree(source, deployed)
    provenance = deployed / route / "training_provenance.json"
    (deployed / route / "model.onnx").write_bytes(b"incumbent")
    cache_identity.write_training_provenance(provenance.parent)
    bundle.atomic_write_json(deployed / "config.json", {"models": [{"route": r} for r in ("general", route)]})
    bundle.atomic_write_json(deployed / staged.EVAL_FILE, {"partition": "test", "filetypes": {"data": {
        "deployed_or_by_level": {"L0_hostile": {"tp": 1}, "L25_hostile": {"tp": 2}},
    }}})
    shutil.copytree(deployed, trained)
    link = repo / "out/models/azoth"
    link.parent.mkdir(parents=True)
    link.symlink_to(trained)
    runs = repo / "out/experiments/azoth/runs"
    shutil.copy2(source / route / provenance.name, runs / f"{KEY}_training_provenance.json")
    bundle.atomic_write_json(runs / f"{KEY}.json", {
        "experiment_key": KEY, "route": route, "research_only": True, "learner": "azoth",
        "experiment_spec": {"seed": 42, "filters": {"min_malware_training_score": 0}},
        "ensemble_seeds": [42, 43, 44], "train_config": {"n_estimators": 220},
        "feature_env": {"COLLIMATOR_TRAIT_PATH_DEPTH": "4", "COLLIMATOR_CONTEXT_KEYWORDS": "1"},
    })
    monkeypatch.setattr(staged, "REPO", repo)
    monkeypatch.setattr(sys, "argv", [
        "validate-staged", "--key", KEY, "--staged-root", str(source), "--model-revision", revision,
        "--db", "local", "--snapshot-max-id", "100", "--baseline", str(deployed),
        "--promote-root", str(link), "--baseline-config-sha256", staged.sha256(deployed / "config.json"),
    ])
    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv[:2] == ["make", "azoth-validate"]:
            assert "AZOTH_ALLOW_REGRESSION=0" in argv
            candidate = Path(next(arg.split("=", 1)[1] for arg in argv if arg.startswith("AZOTH_ROOT=")))
            for name in ("config.json", "score_table.npz", "route_policies.json"):
                (candidate / name).touch()
            return subprocess.CompletedProcess(argv, validation_status)
        if Path(argv[1]).name == "azoth_publish_run.py":
            argv[1] = str(Path(staged.__file__).with_name("azoth_publish_run.py"))
            return real_run(argv, **kwargs)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(staged.subprocess, "run", run)
    assert staged.main() == validation_status
    configs = repo / "model-configs"
    if validation_status:
        assert link.resolve() == trained
        assert not configs.exists()
        return
    from collimator import model_config
    accepted = model_config.load(route, configs)
    assert accepted["experiment_key"] == KEY
    assert accepted["ensemble_seeds"] == [42, 43, 44]
    assert accepted["feature_env"]["COLLIMATOR_TRAIT_PATH_DEPTH"] == "4"
    assert cache_identity.model_revision(link / route) == revision
    assert cache_identity.model_revision(deployed / route) != revision
    assert json.loads((configs / "scoped-filegroups.json").read_text()) == {"data": [route]}
    assert json.loads(staged.ledger_path(link).read_text())["routes"][route]["full_train_key"] == KEY
    events = [json.loads(line) for line in (repo / "out/autocollie/events.jsonl").read_text().splitlines()]
    assert [event["type"] for event in events] == ["cycle-start", "promote-baseline-published", "cycle-complete"]
