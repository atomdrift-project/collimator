#!/usr/bin/env python3
"""Set every severity level of a bundle from one shared logit shift (LEVEL_PLAN.md, src/collimator/ladder.py).

Runs after azoth_route_policy_search.py. Level L > 0 targets L false positives per 10 million benign files
across the file population; L0 sits one step stricter than L1.

  1. Cross-fit within dev: for each of K folds (by sha bucket), recalibrate the per-route levels and rerun
     policy search on the other K-1 folds, then take the held-out fold's margins against the fold's L0 and
     L25 entries. Test is never read.
  2. Weight each filetype by its share of the file population (a sample of hopper's `unknown` files,
     cached as population_mix.json) and choose one shift per level on the cross-fitted path.
  3. Rewrite route_policies.json (every level's decision, with dev metrics recomputed for the sweep) and
     config.json (the per-route fallback thresholds per level, default level 100). The inputs are kept as
     route_policies.base.json and config.base.json, and a rerun starts from them, so the step is
     idempotent.

Writes level_ladder.json: per level, its shift, estimated rate, held-out events, recall and basis.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from collimator import data, ladder, model_bounds, policy, thresholds  # noqa: E402

# The default level (user, 2026-12-07): start at the strictest grid level whose cross-fitted dev recall reaches
# RECALL_GOAL, then step to stricter levels while each step pays for itself: every point of recall given up must
# cut the false-positive rate by at least TRADE_PER_POINT ("I'd trade 1% of recall to reduce false-positives by
# 10%"), never below RECALL_FLOOR (77%, user). Steps are judged one grid level at a time on the fitted rates, in
# log rate so they compound; the walk stops at the first step that does not pay, keeping the recall. Test
# confirms; it never chooses.
RECALL_GOAL = 0.84
RECALL_FLOOR = 0.77
TRADE_PER_POINT = 0.10


def choose_default(rungs: list[ladder.Rung], goal: float = RECALL_GOAL, floor: float = RECALL_FLOOR,
                   trade: float = TRADE_PER_POINT, override: int | None = None) -> dict:
    """The default level and the evidence for it: where the goal is met, and each stricter step weighed."""
    ordered = sorted((r for r in rungs if r.level > 0), key=lambda r: r.level)
    if not ordered:
        raise ValueError("the ladder has no positive levels")
    at_goal = next((r for r in ordered if r.recall >= goal), None)
    chosen = at_goal or ordered[-1]
    need_per_point = -math.log1p(-trade)  # log-rate cut each recall point must buy
    steps, stop = [], "no stricter level"
    for stricter in reversed(ordered[:ordered.index(chosen)] if at_goal else []):
        if stricter.recall < floor:
            stop = f"L{stricter.level} is below the {100 * floor:.0f}% recall floor"
            break
        if chosen.rate <= 0 or stricter.rate <= 0:
            stop = f"L{stricter.level} has no fitted rate"
            break
        points = 100 * (chosen.recall - stricter.recall)
        cut = math.log(chosen.rate / stricter.rate)
        pays = cut >= need_per_point * max(points, 0.0)
        steps.append({"from": chosen.level, "to": stricter.level, "recall_points": points,
                      "fp_cut": -math.expm1(-cut), "fp_cut_per_point": -math.expm1(-cut / points) if points > 0
                      else None, "pays": pays})
        if not pays:
            stop = f"L{chosen.level} -> L{stricter.level} cuts less than {100 * trade:.0f}% per recall point"
            break
        chosen = stricter
    reason = (f"from L{at_goal.level} ({100 * goal:.0f}% recall) stepped stricter while each recall point bought "
              f">= {100 * trade:.0f}% fewer false positives; stopped: {stop}" if at_goal else
              f"no level reaches {100 * goal:.0f}% dev recall: the loosest level")
    out = {"goal": goal, "floor": floor, "trade_per_point": trade,
           "goal_level": at_goal.level if at_goal else None, "steps": steps,
           "level": chosen.level, "recall": chosen.recall, "rate": chosen.rate, "reason": reason}
    if override is not None:
        rung = next((r for r in ordered if r.level == override), None)
        out.update(level=override, recall=rung.recall if rung else None, rate=rung.rate if rung else None,
                   reason=f"reviewed override (--default-level {override})")
    return out


SEVERITY = "hostile"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_default(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(type(value).__name__)


def _write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=_json_default))
    tmp.replace(path)


def load_inputs(root: Path) -> tuple[dict, dict]:
    """The pre-ladder route_policies and config, kept as *.base.json.

    A file without the ladder's marker is fresh from policy search / calibration and replaces the kept
    base; one with the marker is this step's own output, so a rerun starts again from the kept base.
    """
    out = []
    for name, marker in (("route_policies", "level_ladder"), ("config", "level_semantics")):
        current, base = root / f"{name}.json", root / f"{name}.base.json"
        if marker not in json.loads(current.read_text()):
            shutil.copy2(current, base)
        elif not base.exists():
            raise FileNotFoundError(f"{current} is already laddered but {base} is missing; rerun policy search")
        out.append(json.loads(base.read_text()))
    return out[0], out[1]


def fold_buckets(k: int, fold: int) -> np.ndarray:
    """Dev buckets of one fold: every k-th bucket, so folds interleave across the bucket range."""
    return np.arange(data.TEST_BUCKET_MAX, data.DEV_BUCKET_MAX)[fold::k]


def population_mix(path: Path, dsn: str, percent: float, refresh: bool) -> dict[str, int]:
    """File-type counts of a sample of hopper's unlabelled files, cached at ``path``."""
    if path.exists() and not refresh:
        return json.loads(path.read_text())["counts"]
    import psycopg  # noqa: PLC0415

    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SET statement_timeout = '1800s'")
        cur.execute("SELECT coalesce(file_type, '(null)'), count(*) FROM verdict.samples"
                    f" TABLESAMPLE SYSTEM ({float(percent)}) WHERE label = 'unknown' GROUP BY 1")
        counts = {str(ft): int(n) for ft, n in cur}
    _write_json(path, {"sampled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "percent": percent, "counts": counts})
    return counts


def build_fold(table: dict, config: dict, k: int, fold: int, out: Path) -> tuple[Path, Path]:
    """A dev-only score table whose held-out fold sits in the test bucket range, and its calibration."""
    import azoth_calibrate_ensemble as cal  # noqa: PLC0415 - heavy import

    buckets = table["sha_bucket"]
    dev = (buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX)
    keep = np.flatnonzero(dev)
    held = np.isin(buckets[keep], fold_buckets(k, fold))
    fold_bucket = buckets[keep].copy()
    fold_bucket[held] -= data.TEST_BUCKET_MAX
    fold_table = {key: (table[key][:, keep] if key == policy.SCORE_KEY else
                        table[key][keep] if key in {"row_ids", "labels", "file_types", "file_groups"} else
                        table[key]) for key in table}
    fold_table["sha_bucket"] = fold_bucket
    out.mkdir(parents=True, exist_ok=True)
    table_path = out / "score_table.npz"
    np.savez(table_path, **fold_table)

    fit = ~held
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
        hostile = cal._calibrate_one(labels, route_scores, target_per_million=float(target["hostile_per_million"]))
        levels.append({"level": int(target["level"]), "hostile": hostile})
    fold_config.update(levels=levels, score_table=str(table_path), score_table_hash=_sha256(table_path),
                       fit_rows=int(fit.sum()), fit_malware=int((labels == 1).sum()),
                       fit_benign=int((labels == 0).sum()))
    config_path = out / "config.json"
    config_path.write_text(json.dumps(fold_config, default=_json_default))
    return table_path, config_path


def held_out(table: dict, routes: list[str], fold_config: dict, fold_policies: dict, rows: np.ndarray,
             into: dict[str, list]) -> None:
    """Margins of the held-out ``rows`` against the fold's L0 entry and L0..L25 sweep, per filetype."""
    fts = table["file_types"][rows]
    for ft in np.unique(fts):
        idx = rows[fts == ft]
        scores = {name: table[policy.SCORE_KEY][j][idx] for j, name in enumerate(routes)}
        levels = policy.routing_levels(scores, fold_config, fold_policies, str(ft))
        m0 = ladder.logit_margin(scores, ladder.entry_decision(levels, 0), len(idx))
        m25 = ladder.logit_margin(scores, ladder.sweep_decision(levels, 25), len(idx))
        into.setdefault(str(ft), []).append((table["labels"][idx], m0, m25))


def cross_fit(table: dict, config: dict, args) -> dict[str, ladder.HeldOut]:
    routes = [str(r) for r in table["route_names"]]
    buckets = table["sha_bucket"]
    dev = (buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX)
    parts: dict[str, list] = {}
    work = Path(tempfile.mkdtemp(prefix="level_ladder_", dir=args.work_dir))
    try:
        for fold in range(args.folds):
            out = work / f"fold{fold}"
            started = time.monotonic()
            table_path, config_path = build_fold(table, config, args.folds, fold, out)
            subprocess.run([
                sys.executable, str(ROOT / "scripts/azoth_route_policy_search.py"),
                "--config", str(config_path), "--score-table", str(table_path),
                "--azoth-root", str(args.azoth_root),
                "--output", str(out / "route_policies.json"), "--csv", str(out / "route_policies.csv"),
                "--markdown", str(out / "route_policies.md"), "--parallelism", str(args.parallelism),
                *args.policy_search_arg,
            ], check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
            table_path.unlink()
            rows = np.flatnonzero(dev & np.isin(buckets, fold_buckets(args.folds, fold)))
            held_out(table, routes, json.loads(config_path.read_text()),
                     json.loads((out / "route_policies.json").read_text()), rows, parts)
            print(f"fold {fold + 1}/{args.folds}: {len(rows):,} held-out rows, "
                  f"{time.monotonic() - started:.0f}s", flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {ft: ladder.HeldOut(np.concatenate([p[0] for p in ps]), np.concatenate([p[1] for p in ps]),
                               np.concatenate([p[2] for p in ps])) for ft, ps in parts.items()}


def rung_decision(rung: ladder.Rung, d0: dict, d25: dict) -> dict:
    return ladder.shift_decision(d0 if rung.phase == 1 else d25, rung.delta)


def apply(policies: dict, config: dict, rungs: list[ladder.Rung], upper: dict[str, float] | None = None) -> None:
    """Write each rung into every filetype's grid and into the config's per-route fallback thresholds.

    ``upper`` is each route's largest reachable log-odds: a fallback cut shifted past it can never fire and
    is written as null, as calibration writes such a cut.
    """
    upper = upper or {}
    by_level = {r.level: r for r in rungs}
    for entry in policies["routes"].values():
        levels = entry.get("levels") or []
        d0, d25 = ladder.entry_decision(levels, 0), ladder.sweep_decision(levels, 25)
        for item in levels:
            rung = by_level.get(int(item["level"]))
            if rung is None:
                continue
            slot = item.setdefault(SEVERITY, {})
            slot["best"] = rung_decision(rung, d0, d25)
            slot["target_per_100M"] = rung.target_rate
            slot["target_per_million"] = rung.target_rate / 100
            slot.pop("budget", None)
    c0 = next(item for item in config["levels"] if int(item["level"]) == 0)[SEVERITY]["thresholds"]
    c25 = next(item for item in config["levels"] if int(item["level"]) == 25)[SEVERITY]["thresholds"]
    c0, c25 = dict(c0), dict(c25)
    for item in config["levels"]:
        rung = by_level.get(int(item["level"]))
        if rung is None:
            continue
        base = c0 if rung.phase == 1 else c25
        cuts = {route: ladder.shift(t, rung.delta) for route, t in base.items()}
        item[SEVERITY]["thresholds"] = {
            route: None if t is not None and route in upper and upper[route] < t else t
            for route, t in cuts.items()}
        item[SEVERITY]["target_per_100M"] = rung.target_rate
        item[SEVERITY]["target_per_million"] = rung.target_rate / 100


CURVE_SCHEMA = ladder.CURVE_SCHEMA


def level_curve(policies: dict, config: dict, curve: ladder.Curve) -> dict:
    """The bundle's continuous-level contract: two base decisions per filetype and one curve on ``t``.

    Scan computes each file's path coordinate from the base decisions (``ladder.path_coordinate``) and reads
    its level off the knots, so any real level works. Call with the policy search's own decisions, before
    ``apply`` rewrites the grid. Writes ``ladder_base`` into each filetype route and returns the config
    block.
    """
    for entry in policies["routes"].values():
        levels = entry.get("levels") or []
        entry["ladder_base"] = {"l0": ladder.decision_only(ladder.entry_decision(levels, 0)),
                                "sweep": ladder.decision_only(ladder.sweep_decision(levels, 25))}
    # Filetypes without a usable grid take Scan's general fallback (``policy.routing_levels``): the general
    # route's cut at each level applied to every route's score, so the bases are the L0 cut and the loosest
    # cut at or below L25.
    cuts = {int(item["level"]): ((item.get(SEVERITY) or {}).get("thresholds") or {}).get("general")
            for item in config["levels"]}
    usable = {level: float(cut) for level, cut in cuts.items() if cut is not None}
    fallback = {"l0": usable.get(0), "sweep": min((c for lv, c in usable.items() if lv <= 25), default=None)}
    return {
        "schema": CURVE_SCHEMA, "per": ladder.PER, "a_last": curve.a_last, "a_max": ladder.A_MAX,
        "l0_t": curve.l0_t, "l0_target_per_100M": ladder.L0_TARGET_RATE,
        "knots": [[level, t] for level, t in curve.knots()],
        "fallback": fallback,
        "tail": {"u": curve.tail.u, "rate_u": curve.tail.rate_u, "scale": curve.tail.scale,
                 "shape": curve.tail.shape, "shape_unconstrained": curve.tail.shape_unconstrained,
                 "events": curve.tail.events},
        "saturated_rate_per_100M": curve.saturated_rate, "saturated_events": curve.saturated_events,
    }


def dev_metrics(policies: dict, config: dict, table: dict) -> None:
    """Observed dev metrics of the served curve, not of its compatibility grid."""
    buckets = table["sha_bucket"]
    dev = np.flatnonzero((buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX))
    _, real_levels = ladder.row_levels(table, config, policies, dev)
    markers = ladder.wire_levels(real_levels)
    fts = table["file_types"][dev]
    for ft in np.unique(fts):
        entry = policies["routes"].get(f"filetypes/{ft}")
        if not entry:
            continue
        mask = fts == ft
        idx = dev[mask]
        labels = table["labels"][idx]
        for item in sorted(entry.get("levels") or [], key=lambda x: int(x["level"])):
            best = (item.get(SEVERITY) or {}).get("best") or {}
            fired = markers[mask] <= int(item["level"])
            tp, fp = int((fired & (labels == 1)).sum()), int((fired & (labels == 0)).sum())
            mal, ben = int((labels == 1).sum()), int((labels == 0).sum())
            best.update(tp=tp, fp=fp, fn=mal - tp, tn=ben - fp, recall=tp / mal if mal else 0.0,
                        precision=tp / (tp + fp) if tp + fp else 1.0, fpr=fp / ben if ben else 0.0,
                        fp_per_100M=1e8 * fp / ben if ben else 0.0, decision_rule="served_curve")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--azoth-root", type=Path, default=ROOT / "out/models/azoth")
    parser.add_argument("--score-table", type=Path, default=None, help="default: <azoth-root>/score_table.npz")
    parser.add_argument("--db", default="postgres://hopper@localhost:5432/hopper")
    parser.add_argument("--population-percent", type=float, default=1.0)
    parser.add_argument("--refresh-population", action="store_true")
    parser.add_argument("--folds", type=int, default=8)
    parser.add_argument("--parallelism", type=int, default=16)
    parser.add_argument("--work-dir", type=Path, default=None, help="scratch for fold score tables")
    parser.add_argument("--policy-search-arg", action="append", default=[],
                        help="extra argument for the fold policy searches (repeatable)")
    parser.add_argument("--default-level", type=int, default=None,
                        help="override the recall-goal default with a reviewed grid level")
    parser.add_argument("--recall-goal", type=float, default=RECALL_GOAL)
    parser.add_argument("--recall-floor", type=float, default=RECALL_FLOOR)
    parser.add_argument("--trade-per-point", type=float, default=TRADE_PER_POINT,
                        help="fraction of false positives each recall point given up must remove")
    parser.add_argument("--held-out", type=Path, default=None,
                        help="cache of the cross-fitted margins: read when present, else written "
                             "(for reruns on the same bundle; never shared across bundles)")
    args = parser.parse_args()
    root = args.azoth_root
    if args.work_dir is None:
        # Beside the bundle, never in it: a crashed run must not leave fold tables where a deploy copies from.
        args.work_dir = root.resolve().parent

    try:
        policies, config = load_inputs(root)
    except FileNotFoundError as e:
        parser.error(str(e))
    grid = [int(item["level"]) for item in config["levels"]]
    if args.default_level is not None and args.default_level not in grid:
        parser.error(f"--default-level {args.default_level} is not on the level grid")

    mix = population_mix(root / "population_mix.json", args.db, args.population_percent, args.refresh_population)
    with np.load(args.score_table or root / "score_table.npz") as npz:
        table = {key: npz[key] for key in npz.files}
    if args.held_out and args.held_out.exists():
        with np.load(args.held_out) as npz:
            fts = sorted({key.split("/", 1)[1] for key in npz.files})
            held = {ft: ladder.HeldOut(npz[f"labels/{ft}"], npz[f"m0/{ft}"], npz[f"m25/{ft}"]) for ft in fts}
        print(f"held-out margins from {args.held_out}")
    else:
        held = cross_fit(table, config, args)
        if args.held_out:
            np.savez(args.held_out, **{f"{name}/{ft}": getattr(h, name) for ft, h in held.items()
                                       for name in ("labels", "m0", "m25")})
    rungs, curve = ladder.choose_ladder(held, mix, grid, scale=(args.folds - 1) / args.folds)
    curve_block = level_curve(policies, config, curve)
    choice = choose_default(rungs, args.recall_goal, args.recall_floor, args.trade_per_point,
                            args.default_level)
    default = choice["level"]

    upper = {}
    for route in {r for item in config["levels"] for r in (item.get(SEVERITY) or {}).get("thresholds") or {}}:
        try:
            bounds = model_bounds.logit_bounds(root / route)
        except (ValueError, OSError):
            bounds = None
        if bounds is not None:
            upper[route] = float(bounds[1])
    apply(policies, config, rungs, upper)
    config["default_severity_level"] = default
    config["level_semantics"] = "population_rate_per_100M_v1"
    config["level_curve"] = curve_block
    dev_metrics(policies, config, table)
    report = {
        "schema": "azoth.level_ladder.v2", "per": ladder.PER, "folds": args.folds,
        "default_level": default, "population_coverage": curve.coverage,
        "population_sampled_files": int(sum(mix.values())), "a_last": curve.a_last,
        "rungs": [{**vars(r), "target_per_100M": r.target_rate} for r in rungs],
        "tail": curve_block["tail"],
        "saturated_rate_per_100M": curve.saturated_rate, "saturated_events": curve.saturated_events,
        "default_choice": choice,
        "weights": curve.weights,  # population weight of each measurable filetype
    }
    policies["budget_semantics"] = "population_rate_per_100M_v1"
    policies["level_ladder"] = report
    _write_json(root / "route_policies.json", policies)
    _write_json(root / "config.json", config)
    _write_json(root / "level_ladder.json", report)

    print(f"\npopulation coverage {100 * curve.coverage:.1f}%; default L{default} ({choice['reason']}); tail shape "
          f"{curve.tail.shape:.3f} (unconstrained {curve.tail.shape_unconstrained:+.3f}); "
          f"{curve.saturated_events} saturated benign files ({curve.saturated_rate:.1f} per 100M at every level)")
    for s in choice["steps"]:
        per = f"{100 * s['fp_cut_per_point']:.0f}%/pt" if s["fp_cut_per_point"] is not None else "free"
        print(f"  L{s['from']} -> L{s['to']}: recall -{s['recall_points']:.1f}pt, false positives "
              f"-{100 * s['fp_cut']:.0f}% ({per}) {'take' if s['pays'] else 'stop'}")
    print(f"{'level':>7} {'phase':>5} {'shift':>7} {'fit/100M':>9} {'raw/100M':>9} {'events':>6} {'recall':>7}  basis")
    for r in rungs:
        print(f"L{r.level:<6} {r.phase:>5} {r.delta:>+7.2f} {r.rate:>9.1f} {r.raw_rate:>9.1f} {r.events:>6} "
              f"{100 * r.recall:>6.1f}%  {r.basis}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
