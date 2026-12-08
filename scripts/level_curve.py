#!/usr/bin/env python3
"""LEVEL_PLAN.md step 1b: a cross-fitted FP/recall curve per filetype, and levels chosen on it.

Uses the fold policies written by scripts/level_crossfit.py (fit on K-1 dev folds each). For every
filetype, the fold's L25 swept decision (the union of its policies at L0..L25, as Scan applies it)
is shifted by delta in logit space: every cut t becomes expit(logit(t) + delta). delta > 0 is stricter,
delta < 0 looser; the decisions nest, and a shifted policy is still an ordinary thresholds / blend /
conjunction policy. Each fold's family is scored on that fold's held-out dev rows, so summing over
folds gives, per delta, the false positives and detections on an unseen pool the size of dev.

Levels are then chosen per filetype on that curve:
  L0:     the loosest delta with zero held-out false positives (zero known FPs, cross-fitted).
  L > 0:  the loosest delta whose estimated unseen FPs fit allowance(L) = 1 + (L-1) * N / 1e8,
          unfloored, with N the filetype's dev benign count.
The estimate scales held-out counts by (K-1)/K for the smaller fit folds. Test rows are never read.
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
from level_crossfit import _fold_buckets  # noqa: E402

DELTAS = np.round(np.arange(-3.0, 8.0001, 0.05), 4)
LEVELS = (0, 1, 5, 25, 100, 1000)
BASE_LEVEL = 25
MIN_BENIGN = 300  # below this the held-out estimate is too noisy; such pools keep the current rule


def logit_margin(scores: dict[str, np.ndarray], decision: dict, size: int) -> np.ndarray:
    """policy.margin: route log-odds against log-odds cuts; fire at shift delta iff the result is >= delta."""
    return policy.margin(scores, decision, size)


def swept_logit_margin(scores, levels, level, size):
    result = np.full(size, -np.inf)
    for item in levels:
        if int(item["level"]) <= level:
            entry = item.get("hostile") or {}
            np.maximum(result, logit_margin(scores, entry.get("best", entry) or {}, size), out=result)
    return result


def counts_at(margins: np.ndarray) -> np.ndarray:
    """How many margins are >= each delta."""
    ordered = np.sort(margins[np.isfinite(margins)])
    return len(ordered) - np.searchsorted(ordered, DELTAS, side="left")


def allowance(level: int, n_benign: int) -> float:
    return 0.0 if level == 0 else 1.0 + (level - 1) * n_benign / 1e8


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--azoth-root", type=Path, default=ROOT / "out/models/azoth")
    parser.add_argument("--crossfit", type=Path, default=ROOT / "out/level_plan/crossfit8")
    parser.add_argument("--output", type=Path, default=ROOT / "out/level_plan/curve.json")
    args = parser.parse_args()

    folds = sorted(args.crossfit.glob("fold*"), key=lambda p: int(p.name[4:]))
    k = len(folds)
    with np.load(args.azoth_root / "score_table.npz") as npz:
        table = {key: npz[key] for key in ("row_ids", "labels", "file_types", "sha_bucket", "route_names", policy.SCORE_KEY)}
    buckets = table["sha_bucket"]
    routes = [str(r) for r in table["route_names"]]
    dev = (buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX)
    file_types = table["file_types"]

    # Per filetype, per fold: held-out counts at every delta, plus the current L0 decision.
    per_fold: dict[str, list] = {}
    for i, fold_dir in enumerate(folds):
        policies = json.loads((fold_dir / "route_policies.json").read_text())
        config = json.loads((fold_dir / "config.json").read_text())
        held = dev & np.isin(buckets, _fold_buckets(k, i))
        held_idx = np.flatnonzero(held)
        held_ft = file_types[held_idx]
        for ft in np.unique(held_ft):
            rows = held_idx[held_ft == ft]
            labels = table["labels"][rows]
            scores = {name: table[policy.SCORE_KEY][j][rows] for j, name in enumerate(routes)}
            levels = policy.routing_levels(scores, config, policies, str(ft))
            m = swept_logit_margin(scores, levels, BASE_LEVEL, len(rows))
            m0 = swept_logit_margin(scores, levels, 0, len(rows))
            slot = per_fold.setdefault(str(ft), [None] * k)
            slot[i] = {
                "fp": counts_at(m[labels == 0]), "tp": counts_at(m[labels == 1]),
                "benign": int((labels == 0).sum()), "malware": int((labels == 1).sum()),
                "l0_fp": int((m0[labels == 0] >= 0).sum()), "l0_tp": int((m0[labels == 1] >= 0).sum()),
                "l0_fp_curve": counts_at(m0[labels == 0]), "l0_tp_curve": counts_at(m0[labels == 1]),
            }
        print(f"fold {i + 1}/{k} scored", flush=True)
    empty = {"fp": np.zeros(len(DELTAS)), "tp": np.zeros(len(DELTAS)), "benign": 0, "malware": 0,
             "l0_fp": 0, "l0_tp": 0, "l0_fp_curve": np.zeros(len(DELTAS)), "l0_tp_curve": np.zeros(len(DELTAS))}
    for ft, slots in per_fold.items():
        per_fold[ft] = [s_ if s_ is not None else empty for s_ in slots]

    scale = (k - 1) / k
    total_benign = {ft: sum(f["benign"] for f in slots) for ft, slots in per_fold.items()}

    def pick(ft: str, level: int, use: list[int]) -> int | None:
        """Loosest delta qualifying on the held-out counts of folds ``use``, scaled to all of dev."""
        fp = sum(per_fold[ft][i]["fp"] for i in use)
        benign = sum(per_fold[ft][i]["benign"] for i in use)
        if level == 0:
            ok = fp == 0
        else:
            est = fp * scale * (total_benign[ft] / max(benign, 1))
            ok = est <= allowance(level, total_benign[ft]) + 1e-9
        return int(np.argmax(ok)) if ok.any() else None

    zero = int(np.flatnonzero(DELTAS == 0.0)[0])

    def evaluate(level: int, rule: str) -> tuple[float, int, float]:
        """(estimated unseen FPs, dev benign, recall). 'curve' picks delta on the same folds it
        reports (optimistic); 'nested' picks on the other folds and reports the outer one."""
        fp = tp = 0.0
        mal = ben = 0
        for ft, slots in per_fold.items():
            mal += sum(f["malware"] for f in slots)
            ben += total_benign[ft]
            current = rule == "current" or total_benign[ft] < MIN_BENIGN
            for j, f in enumerate(slots):
                if current and level == 0:
                    fp, tp = fp + f["l0_fp"] * scale, tp + f["l0_tp"]
                    continue
                if current:
                    idx = zero
                elif rule == "curve":
                    idx = pick(ft, level, list(range(k)))
                else:
                    idx = pick(ft, level, [i for i in range(k) if i != j])
                if idx is not None:
                    fp, tp = fp + f["fp"][idx] * scale, tp + f["tp"][idx]
        return fp, ben, 100 * tp / max(mal, 1)

    print(f"\n{k} folds, {len(per_fold)} filetypes; estimated unseen FPs on a dev-sized pool "
          f"((K-1)/K-scaled held-out)\n")
    print(f"{'level':>6} {'allowance':>9}  {'current rule':>22}   {'curve, picked in-sample':>24}   {'curve, nested':>22}")
    for level in LEVELS:
        allow = sum(allowance(level, n) for n in total_benign.values() if n >= MIN_BENIGN)
        cells = []
        for rule in ("current", "curve", "nested"):
            fp, ben, rec = evaluate(level, rule)
            cells.append(f"{fp:>7.1f} {1e6 * fp / ben:>6.1f}/M {rec:>6.2f}%")
        print(f"L{level:<5} {allow:>9.1f}  " + "   ".join(cells))

    args.output.write_text(json.dumps({
        "deltas": DELTAS.tolist(), "folds": k, "base_level": BASE_LEVEL, "min_benign": MIN_BENIGN,
        "filetypes": {ft: {"benign": total_benign[ft],
                           "per_fold": [{key: (v.tolist() if isinstance(v, np.ndarray) else v)
                                         for key, v in f.items()} for f in slots],
                           "chosen_delta": {str(lv): (None if (ix := pick(ft, lv, list(range(k)))) is None
                                                      else float(DELTAS[ix])) for lv in LEVELS}}
                      for ft, slots in per_fold.items()},
    }))
    print(f"\nwrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
