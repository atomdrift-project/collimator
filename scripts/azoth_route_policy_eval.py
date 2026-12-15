#!/usr/bin/env python3
"""Evaluate routed-ensemble policies against single-route baselines.

The user-visible complaint this script measures: at fixed false-positive
budgets (recall@0FP, recall@3FP) and on PR-AUC, our deployed ensemble OR-rule
underperforms the specialist alone. We want a clean side-by-side number on
the locked test partition before changing any calibration.

Per filetype slice, on test-partition rows only, we compute:

* Single-route Pareto: recall@0FP, recall@3FP, PR-AUC for each of
  ``general``, ``filegroups/<group>``, ``filetypes/<type>`` independently.
* Free ensemble baseline (``max_rule``): operate on
  ``max(p_general, p_group, p_specialist)`` as a continuous score. No
  training needed; demonstrates that any sensible continuous combinator
  beats hard-thresholded OR.
* Deployed OR-rule: apply the per-route thresholds from
  ``route_policies.json`` and report the single operating point (FP count
  actually observed, recall achieved). For each level/severity we report
  the delta vs the best single-route Pareto at the OR's observed FP count.

Output is markdown + JSON. The markdown sorts filetypes by malware count,
so the cases worth fixing first surface at the top.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from collimator import data, ladder, policy, thresholds  # noqa: E402


def _route_probs_dense(scores: np.ndarray, route_idx: int) -> np.ndarray:
    """Return route's dense prob row (NaN where the route doesn't apply)."""
    return scores[route_idx].astype(np.float32, copy=False)


def _recall_pr_at_fp(
    probs: np.ndarray,
    labels: np.ndarray,
    fp_budget: int,
) -> tuple[float, float | None, int]:
    """Recall at the tightest threshold with FP <= fp_budget.

    Returns (recall, threshold_or_None, fp_count). Threshold is None when
    no row passes (e.g., budget=0 and the top benign outranks every
    malware). Ties in probability are handled by the standard
    sort-by-(-prob, label_desc) convention so a tie containing benigns is
    resolved against the malware (worst case for recall).

    Delegates to the shared implementation so the screen experiment's measured
    anchors and these deploy-scale slice metrics cannot drift apart.
    """
    return thresholds.recall_at_fp_budget(labels, probs, fp_budget)


def _pr_auc(probs: np.ndarray, labels: np.ndarray) -> float:
    """Average precision with tied scores evaluated as one threshold."""
    valid = ~np.isnan(probs)
    if not np.any(valid):
        return math.nan
    p = probs[valid]
    y = labels[valid].astype(np.int8)
    n_mal = int(np.sum(y == 1))
    if n_mal == 0 or n_mal == len(y):
        return math.nan
    from sklearn.metrics import average_precision_score
    return float(average_precision_score(y, p))


def _deployed_blend_metrics(
    probs_by_route: dict[str, np.ndarray],
    labels: np.ndarray,
    blend: dict[str, Any],
) -> dict[str, Any]:
    """Learned-blend semantics over route log-odds:
    ``intercept + sum(w_i * clip(z_i)) >= threshold`` (policy.margin).

    Mirrors what azoth_route_policy_search._make_learned_blend_candidate_at_fp
    fit on calibration, so the test-side eval here exactly matches the
    deploy-side behavior litmus will eventually implement. Rows where any
    blend-route is NaN (specialist missing on that file) are treated as
    ineligible — same as OR-rule behavior at deploy.
    """
    from collimator.policy import margin
    routes = blend["routes"]
    hit = margin(probs_by_route, {"blend": blend}, len(labels)) >= 0
    malware = labels == 1
    benign = labels == 0
    tp = int(np.sum(hit & malware))
    fp = int(np.sum(hit & benign))
    n_mal = int(np.sum(malware))
    return {
        "tp": tp,
        "fp": fp,
        "recall": (tp / n_mal) if n_mal else math.nan,
        "active_routes": list(routes),
    }


def _deployed_or_metrics(
    probs_by_route: dict[str, np.ndarray],
    labels: np.ndarray,
    thresholds: dict[str, float],
    blend: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """OR-rule across routes at the deployed per-route thresholds.

    When ``blend`` is set, switch to learned-blend semantics instead —
    the candidate carries fit metadata (weights/intercept/threshold) and
    the OR-rule thresholds map is empty. Keeps the call site uniform.

    Scores and cuts are log-odds, compared in float64 as the scanner does; a null cut is inactive.
    """
    if blend:
        return _deployed_blend_metrics(probs_by_route, labels, blend)
    n_rows = len(labels)
    hit = np.zeros(n_rows, dtype=bool)
    active_routes: list[str] = []
    for route_name, threshold in thresholds.items():
        if threshold is None:
            continue
        probs = probs_by_route.get(route_name)
        if probs is None:
            continue
        hit |= policy.margin({route_name: probs}, {"thresholds": {route_name: threshold}}, n_rows) >= 0
        active_routes.append(route_name)
    malware = labels == 1
    benign = labels == 0
    tp = int(np.sum(hit & malware))
    fp = int(np.sum(hit & benign))
    n_mal = int(np.sum(malware))
    return {
        "tp": tp,
        "fp": fp,
        "recall": (tp / n_mal) if n_mal else math.nan,
        "active_routes": active_routes,
    }


def _slice_metrics(
    probs_by_route: dict[str, np.ndarray],
    labels: np.ndarray,
    *,
    fp_budgets: tuple[int, ...],
) -> dict[str, Any]:
    """Per-route + max-rule baselines on the slice."""
    out: dict[str, Any] = {"routes": {}, "max_rule": {}}
    for route_name, probs in probs_by_route.items():
        route_out: dict[str, Any] = {
            "pr_auc": _pr_auc(probs, labels),
        }
        for budget in fp_budgets:
            recall, threshold, fp = _recall_pr_at_fp(probs, labels, budget)
            route_out[f"recall_at_{budget}fp"] = recall
            route_out[f"threshold_at_{budget}fp"] = threshold
            route_out[f"fp_at_{budget}fp"] = fp
        out["routes"][route_name] = route_out

    # Max-rule combines routes by taking the element-wise max of their
    # probabilities — a free continuous "ensemble" with no training. Rows
    # where a route is NaN fall back to the surviving route(s); if all
    # routes are NaN for a row it stays NaN and the metric ignores it.
    stack = np.stack(list(probs_by_route.values()), axis=0)
    with np.errstate(invalid="ignore"):
        max_probs = np.nanmax(stack, axis=0)
    all_nan = np.all(np.isnan(stack), axis=0)
    max_probs[all_nan] = np.nan
    out["max_rule"]["pr_auc"] = _pr_auc(max_probs, labels)
    for budget in fp_budgets:
        recall, threshold, fp = _recall_pr_at_fp(max_probs, labels, budget)
        out["max_rule"][f"recall_at_{budget}fp"] = recall
        out["max_rule"][f"threshold_at_{budget}fp"] = threshold
        out["max_rule"][f"fp_at_{budget}fp"] = fp
    return out


def _best_route_recall_at_fp(
    slice_metrics: dict[str, Any],
    fp_budget: int,
) -> tuple[str, float]:
    """Among single routes, the route with the highest recall@fp_budget."""
    best_route = ""
    best_recall = -1.0
    for route_name, route_metrics in slice_metrics["routes"].items():
        recall = route_metrics.get(f"recall_at_{fp_budget}fp")
        if recall is None or (isinstance(recall, float) and math.isnan(recall)):
            continue
        if recall > best_recall:
            best_recall = recall
            best_route = route_name
    return best_route, best_recall if best_recall >= 0 else math.nan


def _present_route_probs(
    score_table: np.lib.npyio.NpzFile,
    scores: np.ndarray,
    route_name_to_idx: dict[str, int],
    file_type: str,
    file_group: str,
    slice_mask: np.ndarray,
    policy_payload: dict[str, Any] | None = None,
) -> dict[str, np.ndarray]:
    """Include base routes and every retained component used by the policy."""
    out: dict[str, np.ndarray] = {}
    candidates = [("general", "general")]
    if file_group:
        candidates.append((f"filegroups/{file_group}", "group"))
    candidates.append((f"filetypes/{file_type}", "specialist"))
    policy_payload = policy_payload or {}
    members = set(policy_payload.get("models") or [])
    for level in policy_payload.get("levels", []):
        entry = level.get("hostile") or {}
        decision = entry.get("best", entry) or {}
        members.update((decision.get("thresholds") or {}).keys())
        members.update((decision.get("blend") or {}).get("routes", []))
    candidates.extend((name, "auxiliary") for name in sorted(members))
    for route_name, _kind in candidates:
        idx = route_name_to_idx.get(route_name)
        if idx is None:
            continue
        probs = scores[idx, slice_mask].astype(np.float32, copy=False)
        if np.all(np.isnan(probs)):
            continue
        out[route_name] = probs
    return out


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "—"
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if math.isnan(f):
        return "—"
    return f"{f:.{digits}f}"


def _pct(value: Any) -> str:
    if value is None:
        return "—"
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if math.isnan(f):
        return "—"
    return f"{100 * f:.2f}%"


def _write_markdown(path: Path, payload: dict[str, Any]) -> None:
    fp_budgets = payload["fp_budgets"]
    lines: list[str] = [
        "# Azoth Route Policy Eval",
        "",
        f"- Partition: `{payload['partition']}`",
        f"- Score table: `{payload['score_table']}`",
        f"- Route policies: `{payload['route_policies']}`",
        f"- Decision rule: `{payload['decision_rule']}`",
        f"- Rows in partition: {payload['rows']} "
        f"({payload['malware']} malware, {payload['benign']} benign)",
        "",
        "## Per-filetype: single-route Pareto vs deployed OR-rule",
        "",
        "Columns: best single route's recall at FP budget, vs deployed "
        "OR-rule's recall at its **own** observed FP count. A negative "
        "delta means the ensemble loses to the best single route AT THE "
        "OR's actual operating point — the headline regression.",
        "",
        "| Filetype | Mal | Ben | Routes | Best route@0FP | OR FP | OR recall | Δ vs best@OR-FP | Best route@1FP | Spec PR-AUC | Max-rule PR-AUC |",
        "| --- | ---: | ---: | --- | --- | ---: | ---: | ---: | --- | ---: | ---: |",
    ]
    rows = []
    for file_type, ft_payload in payload["filetypes"].items():
        n_mal = ft_payload["malware"]
        n_ben = ft_payload["benign"]
        slice_metrics = ft_payload["slice_metrics"]
        # Pick a representative L/severity for the headline row: L50 hostile
        # (deploy default) if present, else L100 hostile, else first available.
        op_summary = ft_payload.get("deployed_or_summary") or {}
        or_fp = op_summary.get("fp")
        or_recall = op_summary.get("recall")
        best_route_0, best_recall_0 = _best_route_recall_at_fp(slice_metrics, 0)
        best_route_3, best_recall_3 = _best_route_recall_at_fp(slice_metrics, 1)
        # Delta vs best-single-route recall at the OR-rule's own FP count.
        # If OR observed FP=k, find best single-route recall@k and compare.
        if or_fp is not None and not math.isnan(float(or_fp)):
            _, best_at_or = _best_route_recall_at_fp(slice_metrics, int(or_fp))
            delta = (or_recall - best_at_or) if (
                or_recall is not None and not math.isnan(or_recall) and not math.isnan(best_at_or)
            ) else math.nan
        else:
            delta = math.nan
        spec_route = f"filetypes/{file_type}"
        spec_metrics = slice_metrics["routes"].get(spec_route, {})
        max_metrics = slice_metrics.get("max_rule", {})
        rows.append((
            n_mal,
            file_type,
            n_ben,
            ",".join(slice_metrics["routes"].keys()),
            f"{best_route_0}: {_pct(best_recall_0)}" if best_route_0 else "—",
            or_fp if or_fp is not None else "—",
            _pct(or_recall),
            _pct(delta),
            f"{best_route_3}: {_pct(best_recall_3)}" if best_route_3 else "—",
            _fmt(spec_metrics.get("pr_auc"), 3),
            _fmt(max_metrics.get("pr_auc"), 3),
        ))
    rows.sort(key=lambda r: (-int(r[0]), r[1]))
    for r in rows:
        lines.append(
            "| " + " | ".join([
                str(r[1]),
                str(r[0]),
                str(r[2]),
                f"`{r[3]}`",
                r[4],
                str(r[5]),
                r[6],
                r[7],
                r[8],
                r[9],
                r[10],
            ]) + " |",
        )

    # Per-level appendix only if anything was deployed.
    levels = sorted({
        (lvl, sev)
        for ft in payload["filetypes"].values()
        for lvl, sev in (ft.get("deployed_or_by_level") or {})
    }, key=lambda pair: (pair[0], pair[1]))
    for lvl, sev in levels:
        lines.extend([
            "",
            f"## Deployed OR-rule at FPR{lvl} {sev}",
            "",
            "Per filetype, the OR-rule operating point and the gap to the "
            "best single route's recall at the SAME FP count.",
            "",
            "| Filetype | OR routes | OR FP | OR recall | Best single@OR-FP | Δ |",
            "| --- | --- | ---: | ---: | --- | ---: |",
        ])
        op_rows = []
        for file_type, ft_payload in payload["filetypes"].items():
            entry = (ft_payload.get("deployed_or_by_level") or {}).get((lvl, sev))
            if entry is None:
                continue
            slice_metrics = ft_payload["slice_metrics"]
            fp = int(entry["fp"])
            recall = entry["recall"]
            _, best_at_fp = _best_route_recall_at_fp(slice_metrics, fp)
            delta = (recall - best_at_fp) if (
                not math.isnan(recall) and not math.isnan(best_at_fp)
            ) else math.nan
            op_rows.append((
                ft_payload["malware"],
                file_type,
                ",".join(entry["active_routes"]),
                fp,
                recall,
                best_at_fp,
                delta,
            ))
        op_rows.sort(key=lambda r: (r[6] if not math.isnan(r[6]) else 0.0,))
        for r in op_rows:
            lines.append(
                f"| {r[1]} | `{r[2]}` | {r[3]} | {_pct(r[4])} | {_pct(r[5])} | {_pct(r[6])} |",
            )

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def _partition_mask(table, partition: str, general_scores: Path | None = None) -> np.ndarray:
    """Use captured canonical buckets without reopening/rebuilding general scores."""
    row_ids = table["row_ids"]
    if partition == "all":
        return np.ones(len(row_ids), dtype=bool)
    if "sha_bucket" in table:
        buckets = np.asarray(table["sha_bucket"])
        if buckets.shape != row_ids.shape or np.any((buckets < 0) | (buckets > 255)):
            raise ValueError("invalid canonical buckets in score table")
        if partition == "test":
            return buckets < data.TEST_BUCKET_MAX
        if partition == "dev":
            return (buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX)
        if partition == "train":
            return buckets >= data.DEV_BUCKET_MAX
        raise ValueError(f"unknown partition {partition}")
    if general_scores is None:
        raise ValueError("legacy score table needs --general-scores for canonical partitions")
    with np.load(general_scores, allow_pickle=False) as cache:
        sha_by_row = dict(zip(cache["row_ids"].tolist(), cache["canonical_shas"].tolist(), strict=True))
    return np.asarray([data.partition_of(str(sha_by_row[int(r)])) == partition for r in row_ids])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--score-table", type=Path, default=Path("out/models/azoth/score_table.npz"))
    parser.add_argument(
        "--azoth-root",
        type=Path,
        default=Path("out/models/azoth"),
        help=(
            "Root containing per-route calibrator.json files. Used to "
            "apply isotonic calibration to route probs before evaluating "
            "learned_blend candidates — the blend was fit on calibrated "
            "probs (see azoth_route_policy_search._build_calibrated_route_probs), "
            "so eval-side must apply the same transform to match deploy."
        ),
    )
    parser.add_argument(
        "--general-scores",
        type=Path,
        help="Legacy fallback for score tables lacking canonical sha_bucket values",
    )
    parser.add_argument(
        "--route-policies",
        type=Path,
        default=Path("out/models/azoth/route_policies.json"),
    )
    parser.add_argument(
        "--partition",
        choices=("test", "dev", "train", "all"),
        default="test",
        help="Eval partition. test = locked headline slice (default).",
    )
    parser.add_argument("--config", type=Path, help="Bundle config.json, beside the route policies by default.")
    parser.add_argument(
        "--level", type=int, action="append", default=[],
        help="Additional integer budget per 100M to evaluate on the served curve. Repeatable.",
    )
    parser.add_argument(
        "--fp-budget",
        type=int,
        action="append",
        default=None,
        help="Repeatable. Default: 0 and 3.",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=Path("out/models/azoth/route_policy_eval.json"),
    )
    parser.add_argument(
        "--output-md",
        type=Path,
        default=Path("out/models/azoth/route_policy_eval.md"),
    )
    args = parser.parse_args()
    # These are diagnostic observed-FP counts, not severity levels. Shared
    # positive levels use 1 + (L - 1) * N / 100M on N benign calibration files.
    # Keep the 3-FP diagnostic for readers such as azoth_recall_headroom;
    # older report JSONs emitted only the 0-FP and 3-FP diagnostics.
    fp_budgets = tuple(sorted(set(args.fp_budget or [0, 1, 3])))

    score_table = np.load(args.score_table, allow_pickle=False)
    row_ids = score_table["row_ids"].astype(np.int64)
    partition_mask = _partition_mask(score_table, args.partition, args.general_scores)
    if not np.any(partition_mask):
        raise SystemExit(f"no rows in partition {args.partition!r}")

    labels_all = score_table["labels"].astype(np.int8)
    file_types_all = np.asarray([str(v) for v in score_table["file_types"]])
    file_groups_all = np.asarray([str(v) for v in score_table["file_groups"]])
    route_names = [str(v) for v in score_table["route_names"]]
    route_name_to_idx = {name: idx for idx, name in enumerate(route_names)}

    scores = policy.table_logits(score_table)

    with open(args.route_policies) as f:
        route_policies = json.load(f)
    if any(not 0 <= level <= 32767 for level in args.level):
        parser.error("--level must be between 0 and 32767")
    config_path = args.config or args.route_policies.with_name("config.json")
    config_bytes = config_path.read_bytes() if args.config or config_path.is_file() else None
    config = json.loads(config_bytes) if config_bytes is not None else {}
    curve_levels = None
    evaluated_levels = ()
    default_level = config.get("default_severity_level")
    if config.get("level_curve"):
        if type(default_level) is not int or not 0 <= default_level <= ladder.WIRE_MAX_LEVEL:
            raise ValueError("curve bundle is missing a valid default_severity_level")
        rows = np.flatnonzero(partition_mask)
        curve_levels = np.full(len(partition_mask), np.nan)
        _, real_levels = ladder.row_levels(
            {"route_names": route_names, "file_types": file_types_all, policy.SCORE_KEY: scores},
            config, route_policies, rows,
        )
        curve_levels[rows] = ladder.wire_levels(real_levels)
        grid = {int(item["level"]) for item in config.get("levels", [])}
        preset_fprs = {
            ladder.resolve_preset_fpr(preset, default_level)
            for preset in ladder.PRESET_LEVELS
        }
        # The documented FPRs too, so LEVELS.md and the publish gate read every row from this report.
        evaluated_levels = tuple(sorted(grid | preset_fprs | set(ladder.REFERENCE_FPRS)
                                        | {0, 1, 10, 25, 50, 100, 250, 500, 1000, 2500, 10000,
                                           default_level, *args.level}))
        curve_bases = ladder.curve_bases(route_policies)
    policies_by_filetype: dict[str, dict[str, Any]] = {}
    for route_name, route_payload in route_policies.get("routes", {}).items():
        if route_payload.get("filetype"):
            policies_by_filetype[route_payload["filetype"]] = route_payload

    n_rows = int(np.sum(partition_mask))
    n_mal = int(np.sum(labels_all[partition_mask] == 1))
    n_ben = int(np.sum(labels_all[partition_mask] == 0))

    per_filetype: dict[str, Any] = {}
    for file_type in sorted(set(file_types_all)):
        slice_mask_full = (file_types_all == file_type) & partition_mask
        slice_mask = np.flatnonzero(slice_mask_full)
        if len(slice_mask) == 0:
            continue
        labels_slice = labels_all[slice_mask]
        n_mal_slice = int(np.sum(labels_slice == 1))
        n_ben_slice = int(np.sum(labels_slice == 0))
        file_group = ""
        # Same row's file_group is constant across the slice; pick the first.
        groups_in_slice = set(file_groups_all[slice_mask].tolist()) - {""}
        if groups_in_slice:
            file_group = next(iter(groups_in_slice))

        policy_payload = policies_by_filetype.get(file_type)
        probs_by_route = _present_route_probs(
            score_table,
            scores,
            route_name_to_idx,
            file_type,
            file_group,
            slice_mask,
            policy_payload,
        )
        if not probs_by_route and curve_levels is None:
            continue
        slice_metrics = (
            _slice_metrics(probs_by_route, labels_slice, fp_budgets=fp_budgets)
            if probs_by_route else {"routes": {}}
        )

        # Deployed OR-rule operating points, by (level, severity).
        deployed_or_by_level: dict[tuple[int, str], dict[str, Any]] = {}
        deployed_or_summary: dict[str, Any] | None = None
        if curve_levels is not None:
            levels = curve_levels[slice_mask]
            source = "filetype_base" if ladder.curve_base_for(curve_bases, file_type) is not None else "general_fallback"
            for level_no in evaluated_levels:
                hit = levels <= level_no
                tp = int(np.count_nonzero(hit & (labels_slice == 1)))
                fp = int(np.count_nonzero(hit & (labels_slice == 0)))
                deployed_or_by_level[(level_no, "hostile")] = {
                    "tp": tp, "fp": fp,
                    "recall": tp / n_mal_slice if n_mal_slice else math.nan,
                    "active_routes": list(probs_by_route),
                    "decision_source": source,
                }
            deployed_or_summary = deployed_or_by_level.get((default_level, "hostile"))
        elif policy_payload:
            for level in policy_payload.get("levels", []):
                level_no = int(level["level"])
                for severity in ("hostile",):
                    from collimator.policy import swept_margin
                    hit = swept_margin(probs_by_route, policy_payload["levels"], level_no,
                                       len(labels_slice), severity=severity) >= 0
                    tp = int(np.sum(hit & (labels_slice == 1)))
                    fp = int(np.sum(hit & (labels_slice == 0)))
                    or_metrics = {"tp": tp, "fp": fp, "recall": tp / n_mal_slice if n_mal_slice else math.nan,
                                  "active_routes": list(probs_by_route)}
                    deployed_or_by_level[(level_no, severity)] = or_metrics
                    # Headline summary: prefer L50 hostile (the deployment
                    # default after the per-100M migration); fallback to L100
                    # hostile for the loose-end view. L500/L1000 from the old
                    # grid are gone — the new grid caps at L100.
                    if (level_no, severity) == (50, "hostile") or (
                        deployed_or_summary is None and (level_no, severity) == (100, "hostile")
                    ):
                        deployed_or_summary = or_metrics

        per_filetype[file_type] = {
            "malware": n_mal_slice,
            "benign": n_ben_slice,
            "file_group": file_group,
            "slice_metrics": slice_metrics,
            "deployed_or_by_level": deployed_or_by_level,
            "deployed_or_summary": deployed_or_summary,
        }

    payload = {
        "schema": "azoth.route_policy_eval.v1",
        "partition": args.partition,
        "score_table": str(args.score_table),
        "route_policies": str(args.route_policies),
        "decision_rule": "served_curve" if curve_levels is not None else "saved_policy_sweep",
        "rows": n_rows,
        "malware": n_mal,
        "benign": n_ben,
        "fp_budgets": list(fp_budgets),
        "filetypes": per_filetype,
    }
    if curve_levels is not None:
        payload["bundle_config_sha256"] = hashlib.sha256(config_bytes).hexdigest()
        payload["served_curve_sha256"] = ladder.curve_identity(config, route_policies)
        payload["default_level"] = default_level

    # JSON keys must be strings — flatten (level, severity) tuples.
    def _flatten(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {
                (f"L{k[0]}_{k[1]}" if isinstance(k, tuple) else str(k)): _flatten(v)
                for k, v in obj.items()
            }
        if isinstance(obj, (list, tuple)):
            return [_flatten(v) for v in obj]
        if isinstance(obj, float) and not math.isfinite(obj):
            return None
        if isinstance(obj, np.floating):
            f = float(obj)
            return None if not math.isfinite(f) else f
        if isinstance(obj, np.integer):
            return int(obj)
        return obj

    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(_flatten(payload), indent=2) + "\n")
    _write_markdown(args.output_md, payload)
    print(f"wrote {args.output_json}")
    print(f"wrote {args.output_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
