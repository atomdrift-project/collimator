#!/usr/bin/env python3
"""LEVEL_PLAN.md: the false-positive tail on the out-of-fold pool (train + dev, never test).

Stages 3 and 6 score every non-test row with fold models that did not train on it. This applies the
shipped policies (fit on dev, production scores) with a shared logit shift delta to those fold-model
scores, per filetype, and counts benign hits on:

  train rows: unseen by the fold model, and never used to fit the policies: a clean, large sample;
  dev rows:   the same fold-model scores, for comparison with the production-score curve.

Fold models are not the production models, so the counts are a proxy. `level_curve.py` gives the
production curve on dev (cross-fitted). Where dev has enough events, the ratio of the two measures
the proxy's bias; applying that ratio further out extrapolates a ratio, not a tail.

A row's filetype is the specialist file it appears in, so only filetypes with a specialist route are
covered; coverage is reported. Routes a policy names but the pool has no score for are skipped and
counted.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from collimator import data, policy  # noqa: E402
from level_curve import DELTAS, counts_at, swept_logit_margin  # noqa: E402

HEX = np.full(128, -1, dtype=np.int16)
for _i, _ch in enumerate("0123456789abcdef"):
    HEX[ord(_ch)] = _i
    HEX[ord(_ch.upper())] = _i


def buckets_of(canonical: np.ndarray) -> np.ndarray:
    """Partition bucket (last hex byte) of each canonical sha256."""
    chars = np.ascontiguousarray(canonical).view("<U1").reshape(len(canonical), -1)[:, -2:]
    codes = np.ascontiguousarray(chars).view(np.uint32).astype(np.int64)
    return (HEX[codes[:, 0]] * 16 + HEX[codes[:, 1]]).astype(np.int16)


def load(path: Path, keys=("row_ids", "labels", "logits", "canonical_shas")) -> dict:
    with np.load(path) as z:
        return {k: z[k] for k in keys}


class Lookup:
    """probs by row id."""

    def __init__(self, row_ids: np.ndarray, probs: np.ndarray):
        order = np.argsort(row_ids)
        self.ids, self.probs = row_ids[order], probs[order]

    def __call__(self, rows: np.ndarray) -> np.ndarray:
        pos = np.searchsorted(self.ids, rows)
        pos[pos == len(self.ids)] = 0
        out = self.probs[pos].astype(np.float32)
        out[self.ids[pos] != rows] = np.nan
        return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--azoth-root", type=Path, default=ROOT / "out/models/azoth")
    parser.add_argument("--output", type=Path, default=ROOT / "out/level_plan/oof_pool.json")
    args = parser.parse_args()
    oof = args.azoth_root / "oof_route_scores"
    config = json.loads((args.azoth_root / "config.json").read_text())
    policies = json.loads((args.azoth_root / "route_policies.json").read_text())
    ft_group = {str(k): str(v) for k, v in config.get("filetype_to_group", {}).items()}

    print("loading general out-of-fold scores", flush=True)
    general = load(oof / "general/threshold_scores.npz", keys=("row_ids", "logits"))
    general_lookup = Lookup(general["row_ids"], general["logits"])
    total_rows = len(general["row_ids"])
    del general
    groups: dict[str, Lookup] = {}

    out: dict[str, dict] = {}
    covered = 0
    missing_routes: dict[str, int] = {}
    for ft_dir in sorted((oof / "filetypes").iterdir()):
        ft = ft_dir.name
        z = load(ft_dir / "threshold_scores.npz")
        bucket = buckets_of(z["canonical_shas"])
        covered += len(bucket)
        keep = bucket >= data.TEST_BUCKET_MAX  # train and dev only
        rows, labels, bucket = z["row_ids"][keep], z["labels"][keep], bucket[keep]
        scores = {f"filetypes/{ft}": z["logits"][keep].astype(np.float32), "general": general_lookup(rows)}
        group = ft_group.get(ft)
        if group and (oof / "filegroups" / group).is_dir():
            if group not in groups:
                g = load(oof / "filegroups" / group / "threshold_scores.npz", keys=("row_ids", "logits"))
                groups[group] = Lookup(g["row_ids"], g["logits"])
            scores[f"filegroups/{group}"] = groups[group](rows)
        levels = policy.routing_levels(scores, config, policies, ft)
        for item in levels:
            best = (item.get("hostile") or {}).get("best") or {}
            named = set(best.get("thresholds") or {}) | set((best.get("blend") or {}).get("routes") or [])
            for route in named - scores.keys():
                missing_routes[route] = missing_routes.get(route, 0) + 1
        is_dev = bucket < data.DEV_BUCKET_MAX
        entry = {}
        for base, level in (("L0", 0), ("L25", 25)):
            m = swept_logit_margin(scores, levels, level, len(rows))
            for part, mask in (("train", ~is_dev), ("dev", is_dev)):
                entry[f"{base}_{part}_fp"] = counts_at(m[mask & (labels == 0)]).tolist()
                entry[f"{base}_{part}_tp"] = counts_at(m[mask & (labels == 1)]).tolist()
        for part, mask in (("train", ~is_dev), ("dev", is_dev)):
            entry[f"{part}_benign"] = int((mask & (labels == 0)).sum())
            entry[f"{part}_malware"] = int((mask & (labels == 1)).sum())
        out[ft] = entry
        print(f"{ft:<18} train benign {entry['train_benign']:>10,}  dev benign {entry['dev_benign']:>9,}", flush=True)

    print(f"\nspecialist filetypes cover {covered:,} of {total_rows:,} out-of-fold rows ({100 * covered / total_rows:.1f}%)")
    if missing_routes:
        print("routes named by a policy but absent from the pool (skipped):", dict(sorted(missing_routes.items())))
    args.output.write_text(json.dumps({"deltas": DELTAS.tolist(), "filetypes": out,
                                       "covered_rows": covered, "total_rows": total_rows,
                                       "missing_routes": missing_routes}))
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
