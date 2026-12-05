"""Archive L25 campaign recipes and paired evidence for Autocollie's history."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from collimator.bundle import atomic_write_json


CAMPAIGN = "out/experiments/l25-campaign-20261203/"
FIELDS = (
    "route", "experiment_key", "idea", "model_name", "timestamp", "elapsed_seconds",
    "learner", "snapshot_max_id", "training_partitions", "evaluation_revision",
    "experiment_spec", "ensemble_seeds", "save_all_seeds", "seed_search_k",
    "keyword_selection", "keyword_vocab_sizes", "research_notes", "research_recipes",
)
METRICS = (
    "level_budget_contract", "level_budget_level", "level_budget_fp_budget", "level_budget_fp",
    "level_budget_recall", "level_budget_threshold", "recall_at_0fp", "recall_at_1fp",
    "avg_precision", "roc_auc", "f1", "n_malware_holdout", "n_benign_holdout",
)


def collect(runs_dir: Path) -> list[dict]:
    archived = []
    for path in sorted(runs_dir.glob("*.json")):
        if not re.fullmatch(r"[0-9a-f]{16}", path.stem):
            continue
        run = json.loads(path.read_text())
        evaluations = [item for item in run.get("research_evaluations", [])
                       if item.get("evidence_path", "").startswith(CAMPAIGN)]
        assessments = [item for item in run.get("routed_assessments", [])
                       if item.get("evidence", "").startswith(CAMPAIGN)]
        campaign_fit = run.get("research_only") is True and run.get("idea", "").startswith("l25_")
        if not evaluations and not assessments and not campaign_fit:
            continue
        if run["experiment_key"] != path.stem or run["route"].endswith("_frozen"):
            raise ValueError(f"Invalid L25 campaign run at {path}")
        saved = {key: run[key] for key in FIELDS if key in run}
        # Autocollie rebuilds feature settings from feature_env. The derived
        # feature_config duplicates those settings and is large across runs.
        saved["experiment_spec"] = {key: value for key, value in run["experiment_spec"].items()
                                    if key != "feature_config"}
        saved["research_only"] = True
        saved["sampled_test_metrics"] = {key: run["sampled_test_metrics"][key] for key in METRICS
                                         if key in run.get("sampled_test_metrics", {})}
        saved["research_evaluations"] = evaluations
        if assessments:
            saved["routed_assessments"] = assessments
            notes = [
                f"Routed L{item['level']} {item['status']} on {item['validation_scope']}: "
                f"{item['candidate_tp']} TP and {item['candidate_fp']} FP against a budget of {item['fp_budget']}. "
                f"Evidence: {item['evidence']}"
                for item in assessments
            ]
            saved["research_notes"] = list(dict.fromkeys([*saved.get("research_notes", []), *notes]))
        archived.append(saved)
    return sorted(archived, key=lambda run: (run["route"], run.get("timestamp", ""), run["experiment_key"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", type=Path, default=Path("out/experiments/azoth/runs"))
    parser.add_argument("--output", type=Path, default=Path("experiments/autocollie/azoth-l25-history.json"))
    args = parser.parse_args()
    runs = collect(args.runs_dir)
    if not runs:
        parser.error("no L25 campaign runs found")
    atomic_write_json(args.output, {"runs": runs})
    print(f"Archived {len(runs)} L25 research records in {args.output}")
