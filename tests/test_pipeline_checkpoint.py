"""Stage recovery verifies configuration, dependencies, and output contents."""

import os
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_model_defaults_and_allowlist_edits_invalidate_stage_receipts(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import azoth_checkpoint as checkpoint

    (tmp_path / "Makefile").write_text("# fixed code")
    configs = tmp_path / "model-configs/filetypes"
    configs.mkdir(parents=True)
    allowlist = tmp_path / "allowed.json"
    allowlist.write_text('["present:metadata"]')
    path = configs / "pe.json"
    document = {"feature_env": {"COLLIMATOR_ALLOWED_FEATURES_FILE": "allowed.json",
                                 "COLLIMATOR_CONTEXT_KEYWORDS": "0"}}
    path.write_text(json.dumps(document))
    monkeypatch.setattr(checkpoint, "__file__", str(tmp_path / "scripts/azoth_checkpoint.py"))
    before = checkpoint.fingerprint(["make", "azoth-specialists"], [])
    document["feature_env"]["COLLIMATOR_CONTEXT_KEYWORDS"] = "1"
    path.write_text(json.dumps(document))
    enabled = checkpoint.fingerprint(["make", "azoth-specialists"], [])
    assert before["version"] == enabled["version"]
    assert before != enabled
    allowlist.write_text('["present:metadata", "contextword:*"]')
    assert checkpoint.fingerprint(["make", "azoth-specialists"], []) != enabled


def test_stage_resumes_but_rejects_replaced_inputs_outputs_and_snapshot(tmp_path):
    script = tmp_path / "train.py"
    output = tmp_path / "model.txt"
    dependency = tmp_path / "feature_spec.json"
    dependency.write_text("original input")
    calls = tmp_path / "calls"
    script.write_text(
        "from pathlib import Path\n"
        f"calls = Path({str(calls)!r})\n"
        "calls.write_text(calls.read_text() + 'x' if calls.exists() else 'x')\n"
        f"Path({str(output)!r}).write_text('trained model')\n"
    )
    command = [sys.executable, str(ROOT / "scripts/azoth_checkpoint.py"),
               "--state-dir", str(tmp_path / "state"), "--stage", "general",
               "--input", str(dependency), "--output", str(output),
               "--", sys.executable, str(script), "WORKERS=24"]
    env = dict(os.environ, THRESHOLD_MAX_ID="123", COLLIMATOR_MEM_CEILING_GB="112")

    def run():
        result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr
        return result.stdout

    run()
    assert calls.read_text() == "x"
    env["COLLIMATOR_MEM_CEILING_GB"] = "64"
    env["COLLIMATOR_SNAPSHOT_TIMEOUT_SECONDS"] = "600"
    env["COLLIMATOR_FIT_RESOURCE_DIR"] = str(tmp_path / 'new-reservations')
    env["COLLIMATOR_MATRIX_DISK_DIR"] = str(tmp_path / 'new-scratch')
    env["COLLIMATOR_FIT_BOUNDED_CGROUPS"] = str(tmp_path / 'bounded-competitor')
    command.append('EXP_LGBM_THREADS=8')
    command[-2] = "WORKERS=8"
    assert "skipping" in run()
    assert calls.read_text() == "x"
    output.write_text("partially replaced model")
    run()
    assert calls.read_text() == "xx"
    dependency.write_text("new feature layout")
    run()
    assert calls.read_text() == "xxx"
    env["THRESHOLD_MAX_ID"] = "124"
    run()
    assert calls.read_text() == "xxxx"
    output.unlink()
    run()
    assert calls.read_text() == "xxxxx"
    env["AZOTH_DATA_REVISION"] = "changed pinned rows"
    assert "skipping" in run()
    assert calls.read_text() == "xxxxx"
    env["EXP_SEED"] = "98765"
    run()
    assert calls.read_text() == "xxxxxx"


def test_failed_stage_does_not_record_completion(tmp_path):
    command = [sys.executable, str(ROOT / "scripts/azoth_checkpoint.py"),
               "--state-dir", str(tmp_path / "state"), "--stage", "general",
               "--output", str(tmp_path / "model.txt"), "--", sys.executable,
               "-c", "raise SystemExit(7)"]
    result = subprocess.run(command, text=True, capture_output=True, timeout=10)
    assert result.returncode == 7
    assert not (tmp_path / "state/general.json").exists()


def test_where_the_corpus_pass_cache_lives_does_not_invalidate_finished_stages(monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import azoth_checkpoint as checkpoint

    monkeypatch.setenv("THRESHOLD_MAX_ID", "123")
    before = checkpoint.fingerprint(["make", "azoth-general"], [])
    monkeypatch.setenv("COLLIMATOR_CORPUS_PASS_CACHE_DIR", "out/cache/corpus-passes")
    monkeypatch.setenv("AZOTH_DISCOVERY_THREADS", "6")
    assert checkpoint.fingerprint(["make", "azoth-general"], [])["environment"] == before["environment"]
    # ...while a setting that changes what is learned still does.
    monkeypatch.setenv("COLLIMATOR_TRIGRAM_MAX", "9")
    assert checkpoint.fingerprint(["make", "azoth-general"], [])["environment"] != before["environment"]


def test_editing_code_keeps_receipts_but_bumping_the_version_reruns(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import azoth_checkpoint as checkpoint

    (tmp_path / "scripts").mkdir()
    (tmp_path / "src/collimator").mkdir(parents=True)
    (tmp_path / "PIPELINE_VERSION").write_text("1\n")
    monkeypatch.setattr(checkpoint, "__file__", str(tmp_path / "scripts/azoth_checkpoint.py"))
    before = checkpoint.fingerprint(["make", "azoth-general"], [])
    for name in ("Makefile", "scripts/train.py", "scripts/run.sh", "src/collimator/features.py"):
        (tmp_path / name).write_text("changed code")
    assert checkpoint.fingerprint(["make", "azoth-general"], []) == before
    (tmp_path / "PIPELINE_VERSION").write_text("2\n")
    assert checkpoint.fingerprint(["make", "azoth-general"], []) != before


def test_receipts_written_before_versions_existed_still_resume(tmp_path):
    output = tmp_path / "model.txt"
    output.write_text("trained model")
    state = tmp_path / "state"
    command = [sys.executable, str(ROOT / "scripts/azoth_checkpoint.py"),
               "--state-dir", str(state), "--stage", "general", "--output", str(output),
               "--", sys.executable, "-c", "raise SystemExit(9)"]

    def run():
        return subprocess.run(command, text=True, capture_output=True, timeout=10)

    sys.path.insert(0, str(ROOT / "scripts"))
    import azoth_checkpoint as checkpoint
    identity = checkpoint.fingerprint(command[command.index("--") + 1:], [])
    legacy = {key: value for key, value in identity.items() if key != "version"}
    legacy["code"] = "hash of python files from an older run"
    state.mkdir()
    (state / "general.json").write_text(json.dumps(
        {"identity": legacy, "outputs": checkpoint.manifest([output])}))
    assert "skipping" in run().stdout
    # A different version is reported as the reason for the rerun, then fails here by design.
    legacy["version"] = "0"
    (state / "general.json").write_text(json.dumps(
        {"identity": legacy, "outputs": checkpoint.manifest([output])}))
    result = run()
    assert result.returncode == 9
    assert "rerunning; changed: version" in result.stdout


def test_calibration_by_products_do_not_invalidate_a_finished_stage(tmp_path):
    """Calibrate writes into the production bundle after its stages finish; a rerun would wipe it."""
    bundle = tmp_path / "azoth"
    (bundle / "general").mkdir(parents=True)
    (bundle / "filegroups/native").mkdir(parents=True)
    (bundle / "general/model.txt").write_text("general model")
    (bundle / "filegroups/native/model.txt").write_text("native model")
    (bundle / "specialists.json").write_text('{"results": []}')
    calls = tmp_path / "calls"
    script = tmp_path / "train.py"
    script.write_text(
        "from pathlib import Path\n"
        f"calls = Path({str(calls)!r})\n"
        "calls.write_text(calls.read_text() + 'x' if calls.exists() else 'x')\n"
    )
    command = [sys.executable, str(ROOT / "scripts/azoth_checkpoint.py"),
               "--state-dir", str(tmp_path / "state"), "--stage", "prod-specialists",
               "--output", str(bundle), "--", sys.executable, str(script)]

    def run():
        result = subprocess.run(command, text=True, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr
        return result.stdout

    run()
    assert calls.read_text() == "x"
    # What calibration adds afterwards.
    (bundle / "filegroups/native/calibration_scores.npz").write_bytes(b"scores")
    (bundle / "general/threshold_scores.npz").write_bytes(b"scores")
    (bundle / "specialists.json").write_text('{"results": [{"retained_artifact": true}]}')
    assert "skipping" in run()
    assert calls.read_text() == "x"
    # A changed model still reruns, and says why.
    (bundle / "general/model.txt").write_text("a different model")
    assert "rerunning; changed: outputs" in run()
    assert calls.read_text() == "xx"


def test_retiring_an_auxiliary_does_not_invalidate_finished_stages(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import azoth_checkpoint as checkpoint

    monkeypatch.setattr(checkpoint, "__file__", str(tmp_path / "scripts/azoth_checkpoint.py"))
    bundle = tmp_path / "azoth"
    (bundle / "filegroups/native").mkdir(parents=True)
    (bundle / "filegroups/general_oct26/models").mkdir(parents=True)
    (bundle / "filegroups/native/model.txt").write_text("native")
    (bundle / "filegroups/general_oct26/models/seed_42.onnx").write_text("auxiliary")
    recorded = checkpoint.manifest([bundle])
    assert any("general_oct26" in key for key in recorded)
    (tmp_path / "retired-auxiliaries.json").write_text(
        json.dumps({"routes": ["filegroups/general_oct26"]}))
    assert checkpoint.manifest([bundle]).keys() == {str(bundle / "filegroups/native/model.txt")}
    # A receipt written before the retirement still matches once the directory is gone.
    import shutil
    shutil.rmtree(bundle / "filegroups/general_oct26")
    assert checkpoint.relevant(recorded) == checkpoint.manifest([bundle])


def test_a_diagnostic_setting_does_not_invalidate_finished_stages(monkeypatch):
    """Setting the stall watchdog once made a resume rerun, and so wipe, every finished stage."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import azoth_checkpoint as checkpoint

    monkeypatch.setenv("THRESHOLD_MAX_ID", "123")
    before = checkpoint.fingerprint(["make", "azoth-general"], [])
    for name in ("COLLIMATOR_EXTRACTION_STALL_SECONDS", "COLLIMATOR_FIT_STALL_SECONDS"):
        monkeypatch.setenv(name, "0")
    assert checkpoint.fingerprint(["make", "azoth-general"], [])["environment"] == before["environment"]
