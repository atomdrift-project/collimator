"""OOF route files assemble into the score table layout the calibrate script writes."""

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import azoth_oof_score_table as table  # noqa: E402


def _route(root, name, row_ids, probs):
    path = root / name
    path.mkdir(parents=True)
    np.savez(path / "threshold_scores.npz", row_ids=np.asarray(row_ids, dtype=np.int64),
             logits=np.asarray(probs, dtype=np.float32))


def test_routes_align_to_the_general_row_order_and_missing_routes_are_reported(tmp_path, monkeypatch):
    oof = tmp_path / "oof"
    (oof / "general").mkdir(parents=True)
    # Unsorted ids, as the merge writes them, with one test-bucket and two train-bucket hashes.
    ids = np.array([30, 10, 20, 40], dtype=np.int64)
    shas = np.array(["a" * 62 + "05", "b" * 62 + "ff", "c" * 62 + "40", "d" * 62 + "zz"])
    np.savez(oof / "general" / "threshold_scores.npz", row_ids=ids,
             labels=np.array([1, 0, 0, 1], dtype=np.int8),
             logits=np.array([.9, .1, .2, .8], dtype=np.float32), canonical_shas=shas)
    _route(oof, "filetypes/pe", [20, 30, 999], [.25, .95, .5])  # 999 is not in the corpus
    summary = tmp_path / "specialists.json"
    summary.write_text(json.dumps({"results": [
        {"name": "general", "kind": "general"},
        {"name": "pe", "kind": "filetype"},
        {"name": "elf", "kind": "filetype"},
    ]}))
    monkeypatch.setattr(table, "_fetch_file_types",
                        lambda db, rows: {30: "pe", 10: "pe", 20: "pe", 40: "txt"})
    out = tmp_path / "score_table.npz"
    result = table.assemble(oof, summary, "unused", out)

    assert result["missing"] == ["filetypes/elf"]
    with np.load(out) as t:
        assert [str(n) for n in t["route_names"]] == ["general", "filetypes/pe"]
        assert t["row_ids"].tolist() == [30, 10, 20, 40]
        assert t["sha_bucket"].tolist() == [5, 255, 64, 255]  # unusable hash -> train bucket
        pe = t["logits"][1]
        assert pe[0] == np.float32(.95) and pe[2] == np.float32(.25)
        assert np.isnan(pe[1]) and np.isnan(pe[3])
        assert str(t["score_space"]) == "raw"
        assert t["file_types"].tolist() == ["pe", "pe", "pe", "txt"]
