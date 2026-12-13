"""Leverage on the default FPR (scripts/triage_default_leverage.py) and the ladder's margin cache."""
import importlib.util
import math
import sys
from pathlib import Path

import numpy as np
import pytest

from collimator import ladder


def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent.parent / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lev = _load("triage_default_leverage")
step = _load("azoth_level_ladder")


def test_ten_percent_fewer_false_positives_is_one_recall_point():
    assert lev.rate_points(1000, 900) == pytest.approx(1.0)
    assert lev.rate_points(1000, 1000 / 0.9) == pytest.approx(-1.0)  # adding rate costs points
    # Steps compound: two 10% cuts are two points.
    assert lev.rate_points(1000, 810) == pytest.approx(2.0)


def test_the_cut_setters_are_the_allowed_benign_files_and_the_next_one():
    labels = np.array([0, 0, 0, 0, 1, 1])
    margins = np.array([0.5, -0.2, -1.0, -3.0, 2.0, -0.6])  # one benign allowed (fires), cut above -0.2
    setters, gap = lev.cut_setters(margins, labels)
    assert sorted(setters.tolist()) == [0, 1]
    assert gap == pytest.approx(0.8)  # without one of them the cut drops from above -0.2 to above -1.0
    zero = lev.cut_setters(np.array([-0.1, -2.0, -2.5, 1.0]), np.array([0, 0, 0, 1]))
    assert zero[0].tolist() == [0] and zero[1] == pytest.approx(1.9)
    assert lev.cut_setters(np.array([-0.1, 1.0]), np.array([0, 1])) is None  # nothing to drop to


def test_the_margin_cache_keeps_row_ids_and_its_bundle_identity(tmp_path):
    held = {"pe": ladder.HeldOut(np.array([0, 1]), np.array([0.1, 2.0]), np.array([-1.0, 1.0]),
                                 np.array([11, 12]))}
    root = tmp_path / "bundle"
    root.mkdir()
    for name in ("route_policies.base.json", "config.base.json", "score_table.npz"):
        (root / name).write_text(name)
    identity = step.held_out_identity(root, root / "score_table.npz", 8)
    step.save_held_out(tmp_path / "held.npz", held, identity)
    back, saved = step.load_held_out(tmp_path / "held.npz")
    assert saved == identity
    assert back["pe"].row_ids.tolist() == [11, 12] and back["pe"].m25.tolist() == [-1.0, 1.0]
    (root / "config.base.json").write_text("another bundle")
    assert step.held_out_identity(root, root / "score_table.npz", 8) != saved


def test_a_cache_without_row_ids_still_loads(tmp_path):
    np.savez(tmp_path / "old.npz", **{"labels/pe": np.array([0]), "m0/pe": np.array([1.0]),
                                      "m25/pe": np.array([0.0])})
    back, identity = step.load_held_out(tmp_path / "old.npz")
    assert identity is None and back["pe"].row_ids is None and math.isclose(back["pe"].m0[0], 1.0)


def test_post_sends_the_benign_ranking_to_hopper(tmp_path, monkeypatch):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = {}

    class Hopper(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - http.server's spelling
            seen["path"], seen["auth"] = self.path, self.headers.get("Authorization")
            seen["agent"] = self.headers.get("User-Agent", "")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answer = json.dumps({"rows": len(seen["body"]["rows"]), "matched": 1}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Hopper)
    threading.Thread(target=server.handle_request, daemon=True).start()
    monkeypatch.setenv("HOPPER_TOKEN", "t0k")
    (tmp_path / "config.json").write_text("{}")
    rows = [{"sha256": "ab" * 32, "channel": "fp", "points": 0.35, "level": 1832.0, "fpr_drop": 218.3},
            {"sha256": "", "channel": "fp", "points": 0.2, "level": 10.0, "fpr_drop": 100.0}]
    message = lev.post(f"http://127.0.0.1:{server.server_port}", tmp_path, 6000, rows)
    server.server_close()
    assert seen["path"] == "/v1/intake/leverage" and seen["auth"] == "Bearer t0k"
    assert seen["agent"].startswith("collimator-")  # hopper refuses an unnamed client
    body = seen["body"]
    assert body["source"].endswith(":6000")
    assert [r["rank"] for r in body["rows"]] == [1] and body["rows"][0]["channel"] == "fp"
    assert "1 rows had no digest" in message
