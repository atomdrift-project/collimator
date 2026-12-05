"""Restore archived experiment recipes and evidence to Autocollie's run history."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from collimator.bundle import atomic_write_json

HISTORY = Path(__file__).resolve().parents[1] / "experiments/autocollie"
SOURCE = HISTORY / "package-l25-history.json"
EVIDENCE_FIELDS = ("research_notes", "research_recipes", "research_evaluations", "routed_assessments")


def _recipe_key(recipe: dict) -> tuple:
    return (recipe.get("route"), recipe.get("trainer"), recipe.get("calibrator"),
            recipe.get("feature_spec_version"), recipe.get("variant"))


def import_history(runs_dir: Path, source: Path = SOURCE) -> None:
    records = json.loads(source.read_text())["runs"]
    for saved in records:
        key = saved["experiment_key"]
        if not re.fullmatch(r"[0-9a-f]{16}", key) or saved.get("research_only") is not True:
            raise ValueError(f"Invalid research entry {key!r} in {source}")
        path = runs_dir / f"{key}.json"
        if path.is_file():
            current = json.loads(path.read_text())
            if current.get("experiment_key") != key or current.get("route") != saved["route"]:
                raise ValueError(f"Conflicting research history at {path}")
            if current.get("package_replay") != saved.get("package_replay"):
                raise ValueError(f"Conflicting package replay at {path}")
            combined = dict(current)
            # The existing record owns its scorecard and promotion status.
            for field in EVIDENCE_FIELDS:
                if field not in saved:
                    continue
                values = list(current.get(field, []))
                for entry in saved[field]:
                    if field == "research_recipes" and entry.get("route") and (entry.get("trainer") or entry.get("calibrator")):
                        slot = _recipe_key(entry)
                        values = [recipe for recipe in values if _recipe_key(recipe) != slot]
                    if entry not in values:
                        values.append(entry)
                combined[field] = values
            if combined == current:
                continue
        else:
            combined = saved
        atomic_write_json(path, combined)
        print(f"Autocollie research: {saved['route']} ({key}) -> {path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", type=Path, default=Path("out/experiments/azoth/runs"))
    parser.add_argument("--source", type=Path, action="append", help="History JSON to import. Repeat for multiple campaigns.")
    args = parser.parse_args()
    for source in args.source or [SOURCE]:
        import_history(args.runs_dir, source)
