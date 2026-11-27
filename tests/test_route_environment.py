"""A route's recorded environment may not override the run's own resource settings."""
import importlib.util
import os
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "azoth_specialist_suite_routeenv", Path(__file__).resolve().parents[1] / "scripts" / "azoth_specialist_suite.py")
suite = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(suite)


def test_recorded_machine_settings_do_not_replace_the_runs_own(monkeypatch):
    monkeypatch.setenv("COLLIMATOR_MEM_CEILING_GB", "144")
    monkeypatch.setenv("COLLIMATOR_MEM_SHARES", "2")
    recorded = {"COLLIMATOR_MEM_CEILING_GB": "48", "COLLIMATOR_MEM_SHARES": "1", "COLLIMATOR_FIT_POLL_SECONDS": "1",
                "COLLIMATOR_MEM_RESERVE_GB": "0", "COLLIMATOR_BIGRAM_MAX": "123"}
    monkeypatch.delenv("COLLIMATOR_BIGRAM_MAX", raising=False)
    with suite._temporary_feature_env(recorded):
        assert os.environ["COLLIMATOR_MEM_CEILING_GB"] == "144"
        assert os.environ["COLLIMATOR_MEM_SHARES"] == "2"
        assert "COLLIMATOR_FIT_POLL_SECONDS" not in os.environ
        assert "COLLIMATOR_MEM_RESERVE_GB" not in os.environ
        assert os.environ["COLLIMATOR_BIGRAM_MAX"] == "123"          # features still apply
    assert "COLLIMATOR_BIGRAM_MAX" not in os.environ                 # and are restored


def test_feature_settings_that_merely_contain_mem_still_apply():
    kept = suite._route_feature_settings({"COLLIMATOR_ARCHIVE_MEMBER_CONTEXT": "0", "COLLIMATOR_MEMBER_DEPTH": "2",
                                          "COLLIMATOR_MEM_CEILING_GB": "48"})
    assert kept == {"COLLIMATOR_ARCHIVE_MEMBER_CONTEXT": "0", "COLLIMATOR_MEMBER_DEPTH": "2"}


def test_the_gate_keeps_seeing_the_runs_ceiling_inside_a_route(monkeypatch):
    from collimator import fit_resources, memory
    from pathlib import Path as P
    monkeypatch.setenv("COLLIMATOR_MEM_CEILING_GB", "144")
    monkeypatch.setattr(memory, "available_memory_gb", lambda **kw: 200.0)
    monkeypatch.setattr(memory, "cgroup_headroom_gb", lambda **kw: None)
    group = P(os.environ.get("TMPDIR", "/tmp")) / "fake-cgroup"
    group.mkdir(exist_ok=True)
    (group / "memory.stat").write_text(f"anon {62 * 2**30}\nkernel {2**30}\n")
    monkeypatch.setattr(memory, "cgroup_path", lambda: group)
    with suite._temporary_feature_env({"COLLIMATOR_MEM_CEILING_GB": "48"}):
        assert fit_resources._terms()["ceiling"] > 70               # 144 - 63, not max(0, 48 - 63) = 0
