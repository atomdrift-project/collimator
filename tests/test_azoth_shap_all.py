"""azoth_shap_all.sh runs one `collimator explain` per route, in parallel, failing loudly."""
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "azoth_shap_all.sh"


def _bundle(root: Path, names, booster=True) -> None:
    for name in names:
        route = root / name
        (route / "models").mkdir(parents=True)
        (route / "feature_spec.json").write_text("{}")
        if booster:
            (route / "models" / "seed_42.txt").write_text("booster")


def _fake_python(tmp_path: Path, fail_on: str = "") -> Path:
    log = tmp_path / "calls.log"
    fake = tmp_path / "python"
    fake.write_text(
        "#!/bin/bash\n"
        'while [[ $# -gt 0 ]]; do [[ $1 == --output ]] && out=$2; shift; done\n'
        f'echo "$out" >> {log}\n'
        f'[[ -n "{fail_on}" && "$out" == *"{fail_on}" ]] && exit 3\n'
        "exit 0\n"
    )
    fake.chmod(0o755)
    return fake


def _run(root, python, parallel="4"):
    return subprocess.run([str(SCRIPT), str(root), "postgres://x", "10", parallel, str(python)],
                          capture_output=True, text=True)


def test_every_route_with_a_booster_is_explained_once(tmp_path):
    root = tmp_path / "bundle"
    _bundle(root, ["general", "filegroups/scripts", "filetypes/zip", "filetypes/pe"])
    (root / "filetypes/nobooster/models").mkdir(parents=True)
    (root / "filetypes/nobooster/feature_spec.json").write_text("{}")
    result = _run(root, _fake_python(tmp_path))
    assert result.returncode == 0, result.stderr
    called = sorted(Path(line).relative_to(root).as_posix()
                    for line in (tmp_path / "calls.log").read_text().split())
    assert called == ["filegroups/scripts", "filetypes/pe", "filetypes/zip", "general"]
    assert "skip" in result.stdout and "nobooster" in result.stdout


def test_a_failing_route_fails_the_stage(tmp_path):
    root = tmp_path / "bundle"
    _bundle(root, ["general", "filetypes/zip", "filetypes/pe"])
    result = _run(root, _fake_python(tmp_path, fail_on="filetypes/zip"))
    assert result.returncode == 1
    assert "FAILED" in result.stderr and "filetypes/zip" in result.stderr


def test_a_bad_parallelism_is_rejected(tmp_path):
    root = tmp_path / "bundle"
    _bundle(root, ["general"])
    assert _run(root, _fake_python(tmp_path), parallel="0").returncode == 2
