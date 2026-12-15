"""README generation supports unchanged retained-model benchmarks."""

import json

import pytest

from scripts import write_azoth_readmes as readmes


@pytest.mark.parametrize("metadata", [
    {},
    {"name": "general", "kind": "general"},
    {"name": "elf", "kind": "filetype"},
])
def test_retained_route_uses_bundle_slot_without_rewriting_benchmark(tmp_path, metadata):
    route = tmp_path / "filegroups" / "general_oct26"
    route.mkdir(parents=True)
    benchmark = route / "benchmark.json"
    original = json.dumps({"file_types": [], "train_config": {}, **metadata})
    benchmark.write_text(original)

    readmes._write_route(tmp_path, route)

    content = (route / "README.md").read_text()
    assert content.startswith("# `filegroup/general_oct26`\n")
    assert "for all file types." in content
    assert benchmark.read_text() == original


def test_filetype_route_keeps_held_out_metrics(tmp_path):
    route = tmp_path / "filetypes" / "elf"
    route.mkdir(parents=True)
    (route / "benchmark.json").write_text(json.dumps({
        "name": "elf", "kind": "filetype", "file_types": ["elf"],
    }))
    (tmp_path / "per_filetype_metrics.json").write_text(json.dumps({
        "filetypes": {"elf": {"n_files": 12, "n_malware": 9, "n_benign": 3,
                              "ensemble_allowed_routes": ["general", "filetypes/elf"]}},
    }))

    readmes._write_route(tmp_path, route)

    content = (route / "README.md").read_text()
    assert content.startswith("# `filetype/elf`\n")
    assert "9 malware / 3 benign (12 rows)" in content
    assert "scored by `general`, `filetypes/elf`" in content


def test_ladder_readme_shows_default_and_uncovered_population_headroom(tmp_path, monkeypatch):
    ladder = {"per": 100_000_000, "default_level": 333, "population_coverage": .8,
              "weights": {"elf": .75, "pdf": .25}, "rungs": [
                  {"level": 333, "target_per_100M": 333, "rate": 333, "basis": "measured"},
              ]}
    eval_data = {"decision_rule": "served_curve", "benign": 1_000_000, "malware": 2, "filetypes": {
        "elf": {"benign": 1_000_000, "deployed_or_by_level": {"L333_hostile": {"fp": 2, "tp": 1}}},
        "pdf": {"benign": 0, "deployed_or_by_level": {"L333_hostile": {"fp": 0, "tp": 1}}},
    }}
    for name in ("DEFAULT_RECALL_LEVEL", "_DEFAULT_LEVEL_LABEL", "_DEFAULT_LEVEL_PHRASE", "_DEPLOYED_DEFAULT_PHRASE"):
        monkeypatch.setattr(readmes, name, getattr(readmes, name))
    readmes._use_ladder_labels(ladder, {"decision_rule": "served_curve", "operating_level": 333})
    assert readmes._operating_recall_field() == "recall_at_333_per_100M"
    assert 333 in readmes._chart_levels()
    output = "\n".join(readmes._ladder_section(tmp_path, ladder, eval_data))
    # Only 60% of the population is measurable on both dev and test. Two
    # hits per million there contribute 120/100M to the population total.
    assert "| FPR333 | 333 | 333.0 | (0) | measured | 200.00 | 60.0% | 532.50 | 2 |" in output
    assert "80.0% of it is measurable on dev" in output
    ladder.update(default_level=0, rungs=[])
    section = "\n".join(readmes._ladder_section(tmp_path, ladder, eval_data))
    assert "FPR0 (targeting 0.5 false positives" in section


def test_write_levels_doc_renders_preset_table_and_exact_fpr_reference(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({
        "default_severity_level": 500,
        "level_curve": {"per": 100_000_000, "knots": [[1.0, 6.0], [10000.0, -2.0]]},
    }))
    (tmp_path / "level_ladder.json").write_text(json.dumps({
        "per": 100_000_000,
        "default_level": 500,
        "population_coverage": 0.8,
        "weights": {"elf": 0.75, "pdf": 0.25},
        "rungs": [],
    }))
    fpr_grid = (0, 1, 10, 16, 25, 31, 50, 63, 100, 125, 250, 500, 1000, 2000, 2500, 4000, 8000, 10000)
    by_level_elf = {
        f"L{fpr}_hostile": {"fp": idx, "tp": 40 + idx}
        for idx, fpr in enumerate(fpr_grid)
    }
    by_level_pdf = {
        f"L{fpr}_hostile": {"fp": 0, "tp": 10}
        for fpr in fpr_grid
    }
    (tmp_path / "route_policy_eval_oof.json").write_text(json.dumps({
        "decision_rule": "served_curve",
        "benign": 1_000_000,
        "malware": 100,
        "filetypes": {
            "elf": {"benign": 750_000, "malware": 80, "deployed_or_by_level": by_level_elf},
            "pdf": {"benign": 250_000, "malware": 20, "deployed_or_by_level": by_level_pdf},
        },
    }))

    assert readmes._write_levels_doc(tmp_path) is True
    content = (tmp_path / "LEVELS.md").read_text()
    assert "## Sensitivity levels (S0–S9)" in content
    assert "| S0 | `-0` / `level=0` | `16` | 53.00% |" in content
    assert "| **S5 (default)** | `-5` / `level=5` (or omit) | `500` | 61.00% |" in content
    assert "| S9 | `-9` / `level=9` | `8,000` | 66.00% |" in content
    assert "## Recall by false-positive-rate level (`--fpr N`)" in content
    assert "| **500** | **S5** | `--fpr 500` / `fpr=500` | 500 |" in content
    assert "| 10,000 |  | `--fpr 10000` / `fpr=10000` | 10,000 |" in content
    # A sensitivity level off the round list gets its own row; an unmeasured round level is left out.
    assert "| 16 | S0 | `--fpr 16` / `fpr=16` | 16 |" in content
    assert "`--fpr 150`" not in content
    # elf's FP count at a row is its index in fpr_grid: 1 at FPR 1 is few events, 11 at FPR 500 is not.
    assert "| 1 (few events) |" in content and "| 11 |" in content


def test_write_levels_doc_skips_pre_curve_bundle(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"levels": [{"level": 0}, {"level": 25}]}))
    assert readmes._write_levels_doc(tmp_path) is False
    assert not (tmp_path / "LEVELS.md").exists()


def test_bundle_readme_summarizes_operating_points_and_delegates_tables_to_levels_md(tmp_path, monkeypatch):
    for name in ("DEFAULT_RECALL_LEVEL", "_DEFAULT_LEVEL_LABEL", "_DEFAULT_LEVEL_PHRASE", "_DEPLOYED_DEFAULT_PHRASE"):
        monkeypatch.setattr(readmes, name, getattr(readmes, name))
    (tmp_path / "config.json").write_text(json.dumps({
        "default_severity_level": 6000,
        "fit_rows": 1000,
        "level_curve": {"per": 100_000_000, "knots": [[1.0, 6.0], [32767.0, -3.0]]},
        "models": [
            {"route": "general"},
            {"route": "filegroups/scripts"},
            {"route": "filetypes/elf"},
        ],
    }))
    (tmp_path / "level_ladder.json").write_text(json.dumps({
        "per": 100_000_000,
        "default_level": 6000,
        "population_coverage": 0.9,
        "weights": {"elf": 1.0},
        "default_choice": {"floor": 0.77, "goal": 0.84, "level": 6000},
        "rungs": [{"level": 6000, "target_per_100M": 6000, "rate": 6045.3, "basis": "measured"}],
    }))
    (tmp_path / "route_policy_eval_oof.json").write_text(json.dumps({
        "decision_rule": "served_curve",
        "rows": 100_100,
        "benign": 100_000,
        "malware": 100,
        "filetypes": {
            "elf": {
                "benign": 100_000,
                "malware": 100,
                "deployed_or_by_level": {"L6000_hostile": {"fp": 4, "tp": 80}},
            },
        },
    }))
    (tmp_path / "per_filetype_metrics.json").write_text(json.dumps({
        "decision_rule": "served_curve",
        "operating_level": 6000,
        "n_rows_evaluated": 100_100,
        "filetypes": {},
    }))

    readmes._write_bundle(tmp_path)
    readmes._write_levels_doc(tmp_path)

    readme = (tmp_path / "README.md").read_text()
    levels = (tmp_path / "LEVELS.md").read_text()
    assert "## Operating points" in readme
    assert "77–84% recall" in readme
    assert "**FPR6000** (**S5**)" in readme
    assert "**80.00% recall**" in readme
    assert "[LEVELS.md](LEVELS.md)" in readme
    assert "## False-positive levels" not in readme
    assert "| Dev fit |" not in readme
    assert "## Calibration diagnostics" in levels
    assert "| FPR6000 | 6,000 | 6,045.3 |" in levels
