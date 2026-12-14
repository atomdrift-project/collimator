#!/usr/bin/env python3
"""Rank samples by how much triaging them could lower the bundle's default FPR (LEVEL_PLAN.md).

The level ladder chooses the default from cross-fitted dev: the strictest FPR reaching the recall goal, then
stricter while each recall point given up buys at least 10% fewer false positives. A sample moves that choice
through one of three channels. Each is scored in recall points at the default, the 10:1 trade converting
false-positive changes (a rate change by a factor ``r`` is worth ``ln(r) / ln(1/0.9)`` points):

  fp    A held-out benign file that fires at or stricter than the default. If it is mislabelled malware, the
        default's fitted rate falls by the file's population weight.
  cut   A benign file that sets a filetype's cut in the full-dev policy families: the zero-FP family, or the
        one-FP sweep. If it is mislabelled, the family can drop to the next benign file. That catches more
        malware at the same shared shift, and the held-out benign files the lower cut reaches cost rate.
  miss  Held-out malware just below the default's cut. Each catch adds 1/N of recall: individually small,
        listed nearest first for trait and feature work.

The estimates hold the shared shift fixed and move one filetype's base cut the way the ladder moves cuts, by a
shift in log-odds. Policy search may choose a different rule after a relabel, so the numbers rank candidates;
they do not predict the next default. Dev only: test is never read.

Writes a report ``triage_error_samples.py`` stages: benign candidates as ``false_positives``, malware as
``uncaught``, each in rank order, plus the combined ranking under ``leverage``.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import sys
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from collimator import data, ladder, policy  # noqa: E402

TRADE = 0.10  # user, 2026-12-07: one recall point for 10% fewer false positives
POINT = -math.log1p(-TRADE)  # log-rate change worth one recall point


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def rate_points(before: float, after: float) -> float:
    """Recall points a change of the default's rate from ``before`` to ``after`` is worth (positive = fewer FPs)."""
    if before <= 0 or after <= 0:
        return 0.0
    return math.log(before / after) / POINT


def cut_setters(margins: np.ndarray, labels: np.ndarray) -> tuple[np.ndarray, float] | None:
    """The benign rows that hold a family's cut where it is, and how far it could drop without them.

    A family fires where its margin is at least 0; the benign files that fire are the ones its budget allows.
    The cut sits just above the next benign file. Taking any one of these ``allowed + 1`` files out of the
    benign pool frees one place, so the cut can drop to just above the following benign file: by the gap
    between the two, in log-odds.
    """
    benign = np.flatnonzero((labels == 0) & np.isfinite(margins))
    if benign.size < 2:
        return None
    order = benign[np.argsort(margins[benign])[::-1]]
    allowed = int((margins[order] >= 0).sum())
    if allowed + 2 > order.size:
        return None
    gap = float(margins[order[allowed]] - margins[order[allowed + 1]])
    return order[: allowed + 1], gap


def caught(t: np.ndarray, t_cut: float) -> np.ndarray:
    return t >= t_cut


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--azoth-root", type=Path, required=True, help="a laddered bundle (config.json with a curve)")
    p.add_argument("--score-table", type=Path, default=None, help="default: <azoth-root>/score_table.npz")
    p.add_argument("--held-out", type=Path, required=True,
                   help="cross-fitted margins with row ids: read when they match this bundle, else recomputed "
                        "(8 fold policy searches) and written here")
    p.add_argument("--fpr", type=int, default=None, help="the FPR to judge at (default: the bundle's default)")
    p.add_argument("--top", type=int, default=200, help="benign candidates to report")
    p.add_argument("--top-misses", type=int, default=200, help="missed malware to report")
    p.add_argument("--parallelism", type=int, default=16)
    p.add_argument("--work-dir", type=Path, default=None,
                   help="scratch for fold score tables (default: beside the bundle, never in it)")
    p.add_argument("--policy-search-arg", action="append", default=[])
    p.add_argument("--db", default=None, help="resolve row ids to paths (as mislabeled_by_scope.py does)")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--post", metavar="HOPPER_URL", default=None,
                   help="also post the benign ranking to hopper's leverage queue (POST /v1/intake/leverage); "
                        "needs --db for the digests. Token: $HOPPER_TOKEN, else ~/.tok/hopper")
    args = p.parse_args(argv)

    step = _script("azoth_level_ladder")
    root = args.azoth_root
    table_path = args.score_table or root / "score_table.npz"
    config = json.loads((root / "config.json").read_text())
    curve = config.get("level_curve")
    if not curve:
        p.error(f"{root}/config.json has no level_curve: run the level ladder first")
    report = json.loads((root / "level_ladder.json").read_text())
    folds = int(report["folds"])
    fpr = args.fpr if args.fpr is not None else int(config["default_severity_level"])
    base_config = json.loads((root / "config.base.json").read_text())
    base_policies = json.loads((root / "route_policies.base.json").read_text())

    with np.load(table_path) as npz:
        table = {key: npz[key] for key in npz.files}
    identity = step.held_out_identity(root, table_path, folds)
    blends = report.get("recall_blends") or {}
    offsets = report.get("filetype_offsets")
    if blends:
        identity.update(recall_blends=blends, filetype_offsets=offsets)
    held = None
    if args.held_out.exists():
        cached, cached_identity = step.load_held_out(args.held_out)
        if cached_identity == identity and all(h.row_ids is not None for h in cached.values()):
            held = cached
            print(f"held-out margins from {args.held_out}", file=sys.stderr)
        else:
            print(f"{args.held_out} belongs to another bundle or predates row ids: recomputing", file=sys.stderr)
    if held is None:
        fit_args = argparse.Namespace(azoth_root=root, folds=folds, parallelism=args.parallelism,
                                      work_dir=args.work_dir or root.resolve().parent,
                                      policy_search_arg=args.policy_search_arg)
        held = step.cross_fit(table, base_config, fit_args)
        if offsets:
            step.set_bases(base_policies)
            units = step.offset_units(held, ladder.curve_bases(base_policies))
            held = step.apply_fold_offsets(held, step.row_folds(table, held, folds), units, offsets["per_fold"])
        if blends.get("targets"):
            step.fit_recall_blends(table, base_policies, held, report["weights"], blends["targets"],
                                   folds, blends["max_rate"])
        step.save_held_out(args.held_out, held, identity)

    a_last, a_max, l0_t, knots = curve["a_last"], curve.get("a_max", ladder.A_MAX), curve["l0_t"], curve["knots"]
    t_cut = ladder.t_of(float(fpr), l0_t, knots)
    rung = next((r for r in report.get("rungs") or [] if int(r["level"]) == fpr), None)
    rate = float(rung["rate"]) if rung else float(fpr)
    weights = report.get("weights") or {}
    scale = (folds - 1) / folds
    n_malware = sum(h.malware for h in held.values())
    point_per_catch = 100.0 / n_malware if n_malware else 0.0

    rows: list[dict] = []
    misses: list[dict] = []
    routes = [str(r) for r in table["route_names"]]
    buckets = table["sha_bucket"]
    dev = (buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX)
    for ft, h in sorted(held.items()):
        t = ladder.path_coordinate(h.m0, h.m25, a_last, a_max=a_max)
        w = weights.get(ft, 0.0) * scale / h.benign * ladder.PER if h.benign else 0.0
        benign, malware = h.labels == 0, h.labels == 1
        for i in np.flatnonzero(benign & caught(t, t_cut)):
            rows.append({"row_id": int(h.row_ids[i]), "filetype": ft, "channel": "fp",
                         "points": rate_points(rate, max(rate - w, 1e-12)), "fpr_drop": w,
                         "level": float(ladder.level_of(t[i], l0_t, knots))})
        for i in np.flatnonzero(malware & ~caught(t, t_cut)):
            misses.append({"row_id": int(h.row_ids[i]), "filetype": ft, "channel": "miss",
                           "points": point_per_catch, "gap": float(t_cut - t[i])})

        # A positive quantile sets a recall blend's cut. Removing one of
        # the benign extremes below would not move that cut.
        if ft in blends.get("fitted", []):
            continue
        # Cut setters: margins of every dev row of this filetype against the full-dev families.
        idx = np.flatnonzero(dev & (table["file_types"] == ft))
        if not idx.size or ft not in {str(r.get("filetype")) for r in base_policies["routes"].values()}:
            continue
        scores = {name: table[policy.SCORE_KEY][j][idx] for j, name in enumerate(routes)}
        levels = policy.routing_levels(scores, base_config, base_policies, ft)
        labels = table["labels"][idx]
        for family, decision in (("zero-FP", ladder.entry_decision(levels, 0)),
                                 ("one-FP", ladder.sweep_decision(levels, 25))):
            found = cut_setters(ladder.logit_margin(scores, decision, idx.size), labels)
            if found is None:
                continue
            setters, gap = found
            m0 = h.m0 + (gap if family == "zero-FP" else 0.0)
            m25 = h.m25 + (gap if family == "one-FP" else 0.0)
            t_new = ladder.path_coordinate(m0, m25, a_last, a_max=a_max)
            gained = int((malware & caught(t_new, t_cut)).sum() - (malware & caught(t, t_cut)).sum())
            extra = w * int((benign & caught(t_new, t_cut)).sum() - (benign & caught(t, t_cut)).sum())
            points = gained * point_per_catch + rate_points(rate, rate + extra)  # the added rate costs points
            group = [int(table["row_ids"][idx[s]]) for s in setters]
            for s in setters:
                rows.append({"row_id": int(table["row_ids"][idx[s]]), "filetype": ft, "channel": "cut",
                             "family": family, "points": points, "gap": gap, "malware_gained": gained,
                             "fpr_added": extra, "group": group})

    # One entry per benign file: its best channel, with the others kept for context.
    best: dict[int, dict] = {}
    for row in rows:
        kept = best.get(row["row_id"])
        if kept is None or row["points"] > kept["points"]:
            row["also"] = ([] if kept is None else [{k: kept[k] for k in ("channel", "points")}] +
                           kept.get("also", []))
            best[row["row_id"]] = row
        else:
            kept.setdefault("also", []).append({k: row[k] for k in ("channel", "points")})
    benign_rows = sorted(best.values(), key=lambda r: -r["points"])[: args.top]
    miss_rows = sorted(misses, key=lambda r: r["gap"])[: args.top_misses]

    paths = {}
    if args.db:
        paths = _script("mislabeled_by_scope")._load_paths(args.db, [r["row_id"] for r in benign_rows + miss_rows])
    for row, label in [(r, "good") for r in benign_rows] + [(r, "bad") for r in miss_rows]:
        sha, path, parent, current_label, hopper_skip = paths.get(row["row_id"], ("", "", "", "", ""))
        row.update(sha256=sha, path=path, parent=parent, label=label, current_label=current_label,
                   hopper_skip=hopper_skip)

    payload = {
        "corpus": "score_table", "score_table": str(table_path), "azoth_root": str(root),
        "decision_semantics": "leverage on the default FPR: recall points at the default, 10:1 trade",
        "fpr": fpr, "fitted_rate": rate, "trade_per_point": TRADE, "held_out_malware": n_malware,
        "false_positives": benign_rows, "uncaught": miss_rows,
        "leverage": sorted(benign_rows + miss_rows, key=lambda r: -r["points"]),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=1))

    print(f"FPR {fpr} (fitted {rate:.0f} per 100M); {n_malware:,} held-out malware, one catch = "
          f"{point_per_catch:.5f} points")
    print(f"{'points':>8} {'channel':<8} {'filetype':<16} {'row_id':>12}  detail")
    for r in benign_rows[:25]:
        detail = (f"fires at FPR {r['level']:.0f}, -{r['fpr_drop']:.1f} per 100M" if r["channel"] == "fp" else
                  f"{r['family']} cut could drop {r['gap']:.2f}: +{r['malware_gained']} malware, "
                  f"+{r['fpr_added']:.0f} per 100M (group of {len(r['group'])})")
        print(f"{r['points']:>8.3f} {r['channel']:<8} {r['filetype']:<16} {r['row_id']:>12}  {detail}")
    near = sum(1 for r in misses if r["gap"] <= 0.5)
    print(f"missed malware within 0.5 log-odds of the cut: {near:,} ({near * point_per_catch:.2f} points if all caught)")
    print(f"wrote {args.output}")
    if args.post:
        print(post(args.post, root, fpr, benign_rows))
    return 0


def describe(row: dict) -> str:
    if row["channel"] == "fp":
        return f"fires at FPR {row['level']:.0f}; carries {row['fpr_drop']:.1f} per 100M of the default's rate"
    return (f"holds the {row['family']} cut of {row['filetype']}: without it the cut could drop {row['gap']:.2f} "
            f"log-odds (+{row['malware_gained']} malware, +{row['fpr_added']:.0f} per 100M)")


def post(url: str, root: Path, fpr: int, rows: list[dict]) -> str:
    """Send the benign ranking to hopper, replacing the one it has."""
    model = hashlib.sha256((root / "config.json").read_bytes()).hexdigest()[:16]
    ranked = [r for r in rows if r.get("sha256")]
    if not ranked:
        raise SystemExit("--post: no row has a digest (pass --db)")
    body = {"source": f"{model}:{fpr}",
            "rows": [{"sha256": r["sha256"], "rank": i + 1, "points": round(float(r["points"]), 6),
                      "channel": r["channel"], "detail": describe(r)} for i, r in enumerate(ranked)]}
    client = _script("triage_error_samples")
    token = client._hopper_token()
    # Hopper refuses requests whose User-Agent does not name the client.
    request = urllib.request.Request(f"{url.rstrip('/')}/v1/intake/leverage", data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json",
                                                             "User-Agent": client.USER_AGENT,
                                                             **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - operator-supplied hopper URL
        answer = json.loads(response.read())
    return (f"posted ranking {body['source']} to {url}: {answer['matched']} of {answer['rows']} files are in hopper"
            + (f" ({len(rows) - len(ranked)} rows had no digest)" if len(ranked) < len(rows) else ""))


if __name__ == "__main__":
    raise SystemExit(main())
