#!/usr/bin/env python3
"""Fixture cases for Scan's level-curve parity test (LEVEL_PLAN.md, Parity).

Reads a bundle with a ``level_curve`` and its score table, computes each chosen dev row's real level exactly as
the bundle contract defines it (base margins, path coordinate, knots), and writes the cases Scan's
``curve_levels_match_collimator`` test replays:

    SCAN_CURVE_PARITY_BUNDLE=<bundle> SCAN_CURVE_PARITY_CASES=<cases.json> \\
        cargo test --release --lib curve_levels_match_collimator -- --ignored

With ``--scan-dir`` it runs that test itself and exits non-zero on disagreement (the bundle gates). With
``--if-curve`` a bundle without a level curve passes with nothing to check.

Rows: the strictest-ranked benign files (they decide the low levels), malware nearest the cuts of the
reported levels, and a random sample. Test rows are never read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from collimator import data, ladder, policy  # noqa: E402

LEVELS = (0, 1, 10, 100, 250, 1000, 2500, 10000)  # per 100M


def row_levels(table: dict, config: dict, policies: dict, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Each row's path coordinate and real level (NaN: flagged at no level)."""
    curve = config["level_curve"]
    routes = [str(r) for r in table["route_names"]]
    t = np.full(len(rows), -np.inf)
    fts = table["file_types"][rows]
    for ft in np.unique(fts):
        pick = np.flatnonzero(fts == ft)
        idx = rows[pick]
        scores = {name: table[policy.SCORE_KEY][j][idx] for j, name in enumerate(routes)}
        route = policies["routes"].get(f"filetypes/{ft}", {})
        if policy.routing_levels(scores, config, policies, str(ft)) is route.get("levels"):
            base = route["ladder_base"]
            l0, sweep = base["l0"], base["sweep"]
        else:
            cut = curve["fallback"]
            l0 = {"thresholds": {name: cut["l0"] for name in scores}} if cut["l0"] is not None else {}
            sweep = {"thresholds": {name: cut["sweep"] for name in scores}} if cut["sweep"] is not None else {}
        m0 = policy.margin(scores, l0, len(idx))
        m25 = policy.margin(scores, sweep, len(idx))
        t[pick] = ladder.path_coordinate(m0, m25, curve["a_last"])
    return t, ladder.level_of(t, curve["l0_t"], curve["knots"])


def _score_table(args, config: dict) -> Path:
    """The bundle's score table: given, carried, or the one config.json names (checked against its hash)."""
    if args.score_table:
        return args.score_table
    if (args.bundle / "score_table.npz").is_file():
        return args.bundle / "score_table.npz"
    named = Path(config.get("score_table") or "")
    path = named if named.is_absolute() else ROOT / named
    if not path.is_file():
        raise SystemExit(f"no score table for {args.bundle}: pass --score-table")
    expected = config.get("score_table_hash")
    if expected:
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1 << 24), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            raise SystemExit(f"{path} is not the score table {args.bundle} was calibrated on")
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--score-table", type=Path, help="default: <bundle>/score_table.npz")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--top-benign", type=int, default=2000)
    ap.add_argument("--near-cut", type=int, default=200, help="malware rows per reported level")
    ap.add_argument("--random", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--scan-dir", type=Path, help="run Scan's parity test from this checkout")
    ap.add_argument("--if-curve", action="store_true", help="pass when the bundle has no level curve")
    args = ap.parse_args()

    config = json.loads((args.bundle / "config.json").read_text())
    policies = json.loads((args.bundle / "route_policies.json").read_text())
    if "level_curve" not in config:
        if args.if_curve:
            print(f"{args.bundle}: no level curve; nothing to check")
            return 0
        raise SystemExit(f"{args.bundle}/config.json has no level_curve")
    npz = np.load(_score_table(args, config), allow_pickle=True)
    table = {key: npz[key] for key in ("labels", "file_types", "route_names", policy.SCORE_KEY, "sha_bucket")}
    buckets = table["sha_bucket"]
    dev = np.flatnonzero((buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX))

    t, _ = row_levels(table, config, policies, dev)
    labels = table["labels"][dev]
    benign, malware = np.flatnonzero(labels == 0), np.flatnonzero(labels == 1)
    chosen = set(benign[np.argsort(-t[benign], kind="stable")[: args.top_benign]].tolist())
    curve = config["level_curve"]
    for level in LEVELS:
        cut = ladder.t_of(float(level), curve["l0_t"], curve["knots"])
        near = malware[np.argsort(np.abs(t[malware] - cut), kind="stable")[: args.near_cut]]
        chosen.update(near.tolist())
    rng = np.random.default_rng(args.seed)
    chosen.update(rng.choice(len(dev), size=min(args.random, len(dev)), replace=False).tolist())
    rows = dev[np.array(sorted(chosen))]

    t, level = row_levels(table, config, policies, rows)
    routes = [str(r) for r in table["route_names"]]
    cases = []
    for k, row in enumerate(rows):
        values = table[policy.SCORE_KEY][:, row]
        scores = {routes[j]: float(v) for j, v in enumerate(values) if np.isfinite(v)}
        cases.append({"file_type": str(table["file_types"][row]), "logits": scores,
                      "t": float(t[k]) if np.isfinite(t[k]) else None,
                      "level": None if np.isnan(level[k]) else float(level[k])})
    args.output.write_text(json.dumps({"bundle": str(args.bundle), "cases": cases}))
    flagged = sum(c["level"] is not None for c in cases)
    print(f"wrote {len(cases):,} cases ({flagged:,} flagged at some level) to {args.output}")
    if args.scan_dir:
        env = {**os.environ, "SCAN_CURVE_PARITY_BUNDLE": str(args.bundle.resolve()),
               "SCAN_CURVE_PARITY_CASES": str(args.output.resolve())}
        done = subprocess.run(["cargo", "test", "--release", "--lib", "curve_levels_match_collimator", "--",
                               "--ignored", "--nocapture"], cwd=args.scan_dir, env=env, check=False)
        if done.returncode:
            print("error: Scan's level-curve decisions disagree with collimator's", file=sys.stderr)
        return done.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
