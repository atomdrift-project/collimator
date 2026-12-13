#!/usr/bin/env python3
"""Write one evaluation cohort per route of a built bundle, for autocollie screens and `make experiment`.

Autocollie's job is to let the default operating level move stricter without losing recall. The default
chooser (scripts/azoth_level_ladder.choose_default) decides from one shared level curve. So a route
candidate is judged by the false positives the shipped decision actually spends on that route:

* at the incumbent default (config.json ``default_severity_level``), and
* at the route's next stricter rung: the first grid level below the default where the shipped decision
  spends fewer false positives on the route. That is where tightening the default starts to cost the route
  recall, so gaining there is what lets the default move. A route that spends the same at the next grid
  level as at the default (rust and c flag one dev benign file at both 1500 and 1250) would otherwise be
  measured twice at one point. A route that spends nothing at the default keeps the next grid level.

Those spends come from the cross-fitted dev margins (out/level_ladder/held_out.npz) read through the
published level curve. They are stored as rates (the share of the route's dev benign files flagged), so a
cohort of any size applies them the same way.

A cohort holds the route's dev rows the build scored:
* every malware file (sampled uniformly past ``--malware-cap``, with weights);
* the benign files the built route ranks highest (at least ``--top-min``, and four times the incumbent
  allowance), since any model's strict cut lies among the hardest benign files;
* a uniform sample of the remaining benign files, weighted so the cohort's benign total equals the
  route's.

With each row it stores the built route's score. A screen then compares itself with the build on the
same rows without scoring the deployed model again (collimator.tail.paired_cohort).

Output: ``<output-dir>/<route>.npz`` (route like ``filetypes/ruby``), replaced as a whole on each run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import shutil
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from collimator import data, ladder, tail  # noqa: E402
from collimator.cohort import SCHEMA  # noqa: E402

LOG = logging.getLogger("autocollie_cohorts")
TOP_MIN = 1000
SAMPLE = 20_000
MALWARE_CAP = 20_000


def flagged_rates(held: dict[str, ladder.HeldOut], curve: dict, levels: tuple[int, ...]
                  ) -> dict[str, tuple[int, ...]]:
    """Per filetype: benign flagged at each of ``levels`` under the shipped curve, then the dev benign count."""
    knots = [tuple(k) for k in curve["knots"]]
    out = {}
    for ft, h in held.items():
        benign = h.labels == 0
        if not benign.any():
            continue
        t = ladder.path_coordinate(h.m0[benign], h.m25[benign], curve["a_last"], a_max=curve["a_max"])
        lv = ladder.wire_levels(ladder.level_of(t, curve["l0_t"], knots))
        fired = ~np.isnan(lv)
        out[ft] = (*(int((fired & (lv <= level)).sum()) for level in levels), int(benign.sum()))
    return out


def malware_caught(held: dict[str, ladder.HeldOut], curve: dict, levels: tuple[int, ...]
                   ) -> dict[str, tuple[int, ...]]:
    """Per filetype: dev malware flagged at each of ``levels`` under the shipped curve, then the malware count."""
    knots = [tuple(k) for k in curve["knots"]]
    out = {}
    for ft, h in held.items():
        malware = h.labels == 1
        if not malware.any():
            continue
        t = ladder.path_coordinate(h.m0[malware], h.m25[malware], curve["a_last"], a_max=curve["a_max"])
        lv = ladder.wire_levels(ladder.level_of(t, curve["l0_t"], knots))
        fired = ~np.isnan(lv)
        out[ft] = (*(int((fired & (lv <= level)).sum()) for level in levels), int(malware.sum()))
    return out


def select_rows(labels: np.ndarray, baseline: np.ndarray, incumbent_rate: float, rng: np.random.Generator,
                *, top_min: int = TOP_MIN, sample: int = SAMPLE, malware_cap: int = MALWARE_CAP
                ) -> tuple[np.ndarray, np.ndarray]:
    """Positions to keep and their weights: malware (capped), the hardest benign, a weighted sample."""
    malware = np.flatnonzero(labels == 1)
    benign = np.flatnonzero(labels == 0)
    keep, weight = [], []
    if malware.size > malware_cap:
        keep.append(np.sort(rng.choice(malware, malware_cap, replace=False)))
        weight.append(np.full(malware_cap, malware.size / malware_cap))
    else:
        keep.append(malware)
        weight.append(np.ones(malware.size))
    top = min(benign.size, max(top_min, math.ceil(4 * incumbent_rate * benign.size) + 200))
    order = benign[np.argsort(-baseline[benign], kind="stable")]
    keep.append(order[:top])
    weight.append(np.ones(top))
    rest = order[top:]
    if rest.size:
        take = min(sample, rest.size)
        keep.append(np.sort(rng.choice(rest, take, replace=False)))
        weight.append(np.full(take, rest.size / take))
    positions = np.concatenate(keep)
    weights = np.concatenate(weight)
    order = np.argsort(positions, kind="stable")
    return positions[order], weights[order]


def build(azoth_root: Path, held_out: Path, output_dir: Path, *, seed: int = 0, top_min: int = TOP_MIN,
          sample: int = SAMPLE, malware_cap: int = MALWARE_CAP) -> list[dict]:
    import azoth_level_ladder as step  # noqa: PLC0415  (scripts/ sibling)

    config_path = azoth_root / "config.json"
    config = json.loads(config_path.read_text())
    levels = tail.operating_levels(config_path)
    if levels is None:
        raise SystemExit(f"{config_path}: no population-rate default level to measure against")
    curve = config["level_curve"]
    held, _ = step.load_held_out(held_out)
    # The default, then every stricter grid level, strictest last.
    grid = (levels[0], *sorted({int(entry["level"]) for entry in config.get("levels", [])
                                if int(entry["level"]) < levels[0]} | {levels[1]}, reverse=True))
    by_ft = flagged_rates(held, curve, grid)
    caught_by_ft = malware_caught(held, curve, grid)
    # Which filetypes' shipped decisions consult each route: only those files can a better route model win.
    consulted: dict[str, set[str]] = {}
    policies_path = azoth_root / "route_policies.json"
    if policies_path.is_file():
        for policy in json.loads(policies_path.read_text()).get("routes", {}).values():
            for model in policy.get("models", []):
                consulted.setdefault(model, set()).add(str(policy.get("filetype")))

    table = np.load(azoth_root / "score_table.npz")
    buckets = table["sha_bucket"]
    dev = np.flatnonzero((buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX))
    row_ids = table["row_ids"][dev]
    labels = table["labels"][dev].astype(np.int8)
    file_types = table["file_types"][dev].astype(str)
    routes = [str(r) for r in table["route_names"]]
    logits = table["logits"]
    identity = {"schema": SCHEMA, "azoth_root": str(azoth_root.resolve()),
                "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
                "score_table_hash": config.get("score_table_hash"), "levels": list(levels),
                "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}

    staging = output_dir.with_name(output_dir.name + ".tmp")
    shutil.rmtree(staging, ignore_errors=True)
    written = []
    rng = np.random.default_rng(seed)
    for j, route in enumerate(routes):
        scores = logits[j][dev].astype(np.float64)
        rows = np.flatnonzero(np.isfinite(scores))
        y = labels[rows]
        if not (y == 1).any() or not (y == 0).any():
            continue
        fts = set(np.unique(file_types[rows]).tolist())
        spent = [by_ft[ft] for ft in fts if ft in by_ft]
        n_benign = sum(s[-1] for s in spent)
        if not n_benign:
            continue
        flagged = [sum(s[i] for s in spent) for i in range(len(grid))]
        step_to = next((i for i in range(1, len(grid)) if flagged[i] < flagged[0]), 1)
        route_levels = (grid[0], grid[step_to])
        k_inc, k_target = flagged[0], flagged[step_to]
        # What a better route model could still win: the dev malware its filetypes miss at the target rung
        # (autocollie's low-hanging-fruit order ranks routes by it).
        caught = [caught_by_ft[ft] for ft in consulted.get(route, fts) if ft in caught_by_ft]
        malware_dev = sum(c[-1] for c in caught)
        missed_target = malware_dev - sum(c[step_to] for c in caught)
        rates = (k_inc / n_benign, k_target / n_benign)
        keep, weights = select_rows(y, scores[rows], rates[0], rng, top_min=top_min, sample=sample,
                                    malware_cap=malware_cap)
        meta = {**identity, "route": route, "levels": list(route_levels), "rates": list(rates), "flagged": [k_inc, k_target],
                "dev_benign_measured": n_benign, "dev_malware_measured": malware_dev,
                "malware_missed_at_target": missed_target, "n_malware": int((y == 1).sum()), "n_benign": int((y == 0).sum()),
                "cohort_rows": int(keep.size)}
        path = staging / f"{route}.npz"
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path, row_ids=row_ids[rows][keep], labels=y[keep], weights=weights,
                            baseline=scores[rows][keep].astype(np.float32), meta=np.asarray(json.dumps(meta)))
        written.append(meta)
    (staging / "index.json").write_text(json.dumps({**identity, "routes": written}, indent=1))
    old = output_dir.with_name(output_dir.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if output_dir.exists():
        output_dir.rename(old)
    staging.rename(output_dir)
    shutil.rmtree(old, ignore_errors=True)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--azoth-root", type=Path, required=True)
    parser.add_argument("--held-out", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--top-min", type=int, default=TOP_MIN)
    parser.add_argument("--sample", type=int, default=SAMPLE)
    parser.add_argument("--malware-cap", type=int, default=MALWARE_CAP)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    started = time.time()
    written = build(args.azoth_root, args.held_out, args.output_dir, seed=args.seed, top_min=args.top_min,
                    sample=args.sample, malware_cap=args.malware_cap)
    zero = sum(1 for m in written if m["flagged"][0] == 0)
    targets: dict[int, int] = {}
    for m in written:
        targets[m["levels"][1]] = targets.get(m["levels"][1], 0) + 1
    LOG.info("wrote %d route cohorts to %s in %.0fs (default %s; stricter rungs %s; %d routes spend no false "
             "positives at the default and are judged on recall above every benign file)", len(written),
             args.output_dir, time.time() - started, written[0]["levels"][0] if written else "-",
             dict(sorted(targets.items(), reverse=True)), zero)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
