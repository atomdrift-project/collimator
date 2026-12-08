#!/usr/bin/env python3
"""LEVEL_PLAN.md step 1: cross-fitted estimate of unseen false positives, per level.

Splits dev (sha_bucket 32..63) into K folds by bucket. For each fold it builds a score table whose
fit partition is the other K-1 folds and whose evaluation partition is the held-out fold (its
buckets are moved into the test range; the real test rows are dropped, so test is never read for
selection). It then runs the real pipeline on that table:

  1. per-route level thresholds (azoth_calibrate_ensemble._calibrate_one) on the fit folds,
  2. scripts/azoth_route_policy_search.py on the fit folds,
  3. scripts/azoth_route_policy_eval.py on the held-out fold.

Summed over folds, the held-out benign hits estimate the false positives the current rule makes on
an unseen pool the size of dev. Comparing that estimate with the bundle's own test evaluation
checks the estimator before any selection rule is built on it.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from collimator import data, policy, thresholds  # noqa: E402

DEV_LO, DEV_HI = data.TEST_BUCKET_MAX, data.DEV_BUCKET_MAX
REPORT_LEVELS = (0, 1, 5, 25, 100, 1000)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            digest.update(block)
    return digest.hexdigest()


def _fold_buckets(k: int, fold: int) -> np.ndarray:
    """Dev buckets of one fold: every k-th bucket, so folds interleave across the bucket range."""
    return np.arange(DEV_LO, DEV_HI)[fold::k]


def build_fold(table: dict, config: dict, k: int, fold: int, out: Path) -> tuple[Path, Path]:
    import azoth_calibrate_ensemble as cal  # noqa: PLC0415 - heavy import, only when building

    buckets = table["sha_bucket"]
    dev = (buckets >= DEV_LO) & (buckets < DEV_HI)
    held = dev & np.isin(buckets, _fold_buckets(k, fold))
    keep = np.flatnonzero(dev)
    fold_buckets = buckets[keep].copy()
    held_keep = held[keep]
    # Held-out rows become the evaluation partition: same bucket order, shifted into test's range.
    fold_buckets[held_keep] -= DEV_LO
    fold_table = {
        key: (table[key][:, keep] if key == policy.SCORE_KEY else
              table[key][keep] if key in {"row_ids", "labels", "file_types", "file_groups"} else
              table[key])
        for key in table
    }
    fold_table["sha_bucket"] = fold_buckets
    out.mkdir(parents=True, exist_ok=True)
    table_path = out / "score_table.npz"
    np.savez(table_path, **fold_table)

    fit = ~held_keep
    labels = fold_table["labels"][fit]
    route_scores = []
    for i, name in enumerate(fold_table["route_names"]):
        probs = fold_table[policy.SCORE_KEY][i][fit].astype(np.float64)
        indices = np.flatnonzero(~np.isnan(probs))
        route_scores.append({"name": str(name), "kind": str(fold_table["route_kinds"][i]),
                             "indices": indices, "logits": probs[indices]})
    fold_config = copy.deepcopy(config)
    levels = []
    for target in thresholds.SEVERITY_LEVEL_TARGETS:
        hostile = cal._calibrate_one(labels, route_scores,
                                     target_per_million=float(target["hostile_per_million"]))
        levels.append({"level": int(target["level"]), "hostile": hostile})
    fold_config.update(
        levels=levels, score_table=str(table_path), score_table_hash=_sha256(table_path),
        fit_rows=int(fit.sum()), fit_malware=int((labels == 1).sum()), fit_benign=int((labels == 0).sum()),
    )
    config_path = out / "config.json"
    config_path.write_text(json.dumps(fold_config, default=_json_default))
    return table_path, config_path


def _json_default(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(type(value).__name__)


def run_fold(table_path: Path, config_path: Path, out: Path, parallelism: int) -> Path:
    py = sys.executable
    subprocess.run([
        py, str(ROOT / "scripts/azoth_route_policy_search.py"),
        "--config", str(config_path), "--score-table", str(table_path),
        "--output", str(out / "route_policies.json"), "--csv", str(out / "route_policies.csv"),
        "--markdown", str(out / "route_policies.md"), "--parallelism", str(parallelism),
    ], check=True, cwd=ROOT)
    subprocess.run([
        py, str(ROOT / "scripts/azoth_route_policy_eval.py"),
        "--score-table", str(table_path), "--route-policies", str(out / "route_policies.json"),
        "--partition", "test",
        "--output-md", str(out / "eval.md"), "--output-json", str(out / "eval.json"),
    ], check=True, cwd=ROOT)
    return out / "eval.json"


def _level_rows(report: dict, level: int) -> dict[str, tuple[int, int, int, int]]:
    """{filetype: (tp, fp, malware, benign)} at one level."""
    out = {}
    for ft, entry in (report.get("filetypes") or {}).items():
        row = ((entry or {}).get("deployed_or_by_level") or {}).get(f"L{level}_hostile")
        if row:
            out[ft] = (int(row.get("tp") or 0), int(row.get("fp") or 0),
                       int(entry.get("malware") or 0), int(entry.get("benign") or 0))
    return out


def summarize(fold_evals: list[Path], test_eval: Path, k: int) -> None:
    folds = [json.loads(p.read_text()) for p in fold_evals]
    test = json.loads(test_eval.read_text())
    print(f"{'level':>6}  {'cross-fitted dev (held-out, summed over folds)':>48}   {'test (bundle eval)':>28}")
    print(f"{'':>6}  {'FP':>8} {'benign':>10} {'FP/1M':>8} {'recall':>8}   {'FP':>6} {'benign':>10} {'FP/1M':>8} {'recall':>8}  {'ratio':>6} {'adj':>6}")
    for level in REPORT_LEVELS:
        tp = fp = mal = ben = 0
        for report in folds:
            for t, f, m, b in _level_rows(report, level).values():
                tp, fp, mal, ben = tp + t, fp + f, mal + m, ben + b
        rows = _level_rows(test, level)
        if not rows or not ben:
            continue
        ttp, tfp = sum(r[0] for r in rows.values()), sum(r[1] for r in rows.values())
        tmal, tben = test.get("malware") or sum(r[2] for r in rows.values()), test.get("benign") or sum(r[3] for r in rows.values())
        dev_rate, test_rate = 1e6 * fp / ben, 1e6 * tfp / tben
        print(f"L{level:<5}  {fp:>8,} {ben:>10,} {dev_rate:>8.1f} {100 * tp / max(mal, 1):>7.2f}%   "
              f"{tfp:>6,} {tben:>10,} {test_rate:>8.1f} {100 * ttp / max(tmal, 1):>7.2f}%  "
              f"{(test_rate / dev_rate if dev_rate else float('nan')):>6.2f} "
              f"{(test_rate / (dev_rate * (k - 1) / k) if dev_rate else float('nan')):>6.2f}")
    print("\nratio = test FP rate / cross-fitted dev FP rate. Fit folds hold (k-1)/k of dev, so count-based\n"
          "thresholds run looser per benign than a full-dev fit; adj scales the dev rate by (k-1)/k.\n"
          "adj near 1.0 means the cross-fitted estimate predicts test.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--azoth-root", type=Path, default=ROOT / "out/models/azoth")
    parser.add_argument("--out", type=Path, default=ROOT / "out/level_plan/crossfit")
    parser.add_argument("--folds", type=int, default=4)
    parser.add_argument("--parallelism", type=int, default=16)
    parser.add_argument("--summarize-only", action="store_true")
    args = parser.parse_args()

    evals = [args.out / f"fold{i}" / "eval.json" for i in range(args.folds)]
    if not args.summarize_only:
        config = json.loads((args.azoth_root / "config.json").read_text())
        with np.load(args.azoth_root / "score_table.npz") as npz:
            table = {key: npz[key] for key in npz.files}
        for i in range(args.folds):
            out = args.out / f"fold{i}"
            print(f"== fold {i + 1}/{args.folds}: building", flush=True)
            table_path, config_path = build_fold(table, config, args.folds, i, out)
            print(f"== fold {i + 1}/{args.folds}: policy search + held-out eval", flush=True)
            run_fold(table_path, config_path, out, args.parallelism)
    summarize(evals, args.azoth_root / "route_policy_eval_oof.json", args.folds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
