"""Frozen deployment decisions and disjoint selection/reporting populations."""

from __future__ import annotations

import numpy as np
from scipy.special import expit

from . import data


SCORE_KEY = "logits"  # score_table.npz: (routes, rows) float32 log-odds, NaN where a route did not score


def table_logits(table) -> np.ndarray:
    """A score table's (routes, rows) log-odds; refuses a probability table from before Stage 2."""
    if SCORE_KEY in table:
        return table[SCORE_KEY]
    if "scores" in table:
        raise ValueError("score table holds probabilities (key 'scores'), from before log-odds scores; "
                         "regenerate it with the current pipeline")
    raise ValueError(f"score table has no {SCORE_KEY!r} array")


def partition_table(table, partition: str) -> dict:
    """Subset a score table without changing route order or row alignment."""
    logits = table_logits(table)
    if "sha_bucket" not in table:
        raise ValueError("score table lacks canonical partitions; regenerate scores")
    buckets = np.asarray(table["sha_bucket"])
    if partition == "dev":
        mask = (buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX)
    elif partition == "test":
        mask = buckets < data.TEST_BUCKET_MAX
    else:
        raise ValueError("selection must use dev; reporting must use test")
    return {
        key: (logits[:, mask] if key == SCORE_KEY else
              np.asarray(table[key])[mask] if key in {
                  "row_ids", "labels", "file_types", "file_groups", "sha_bucket",
              } else table[key])
        for key in table
    }


# Route scores and cuts are log-odds (LEVEL_PLAN.md, Stage 2): score tables store float32 logits, and policy
# JSON stores cuts in log-odds under CUT_SPACE. A cut of None never fires.
CUT_SPACE = "logit"
BLEND_CLIP = 1e-6  # blend inputs are clipped to probabilities [1e-6, 1 - 1e-6], as trained
BLEND_LOGIT_CLIP = float(np.log1p(-BLEND_CLIP) - np.log(BLEND_CLIP))  # the same clip in log-odds; Scan's too


def require_cut_space(document: dict, where: str) -> None:
    """Refuse policy JSON whose cuts are not log-odds: a probability cut read as log-odds fires on nearly
    everything, silently."""
    if document.get("cut_space") != CUT_SPACE:
        raise ValueError(f"{where}: cut_space is {document.get('cut_space')!r}, not {CUT_SPACE!r}; "
                         "rebuild it with the current pipeline")


def _cut_logit(threshold) -> float | None:
    """A cut as float64 log-odds, or None for a cut that never fires."""
    if threshold is None:
        return None
    t = float(threshold)
    return None if np.isnan(t) else t


def _logits(values) -> np.ndarray:
    """A route's log-odds as float64 (tables store float32 logits)."""
    return np.asarray(values, dtype=np.float64)


def _distance(z: np.ndarray, cut: float) -> np.ndarray:
    """``z - cut``, with a score equal to its cut (also at 0 or 1, where both are infinite) at exactly 0
    and a missing score at -inf."""
    with np.errstate(invalid="ignore"):
        out = z - cut
    out[z == cut] = 0.0
    out[np.isnan(z)] = -np.inf
    return out


def blend_logit(scores: dict[str, np.ndarray], blend: dict, size: int) -> np.ndarray:
    """A learned blend's log-odds ``intercept + sum(w_i * clip(z_i))`` over route log-odds; NaN where an input
    is missing."""
    routes, weights = blend["routes"], blend["weights"]
    if not routes or len(routes) != len(weights):
        raise ValueError("invalid blend routes/weights")
    if any(route not in scores for route in routes):
        return np.full(size, np.nan)
    z = np.full(size, float(blend["intercept"]), dtype=np.float64)
    valid = np.ones(size, dtype=bool)
    for route, weight in zip(routes, weights, strict=True):
        x = _logits(scores[route])
        valid &= ~np.isnan(x)
        z += float(weight) * np.clip(x, -BLEND_LOGIT_CLIP, BLEND_LOGIT_CLIP)
    z[~valid] = np.nan
    return z


def blend_probability(scores: dict[str, np.ndarray], blend: dict, size: int) -> np.ndarray:
    """A learned blend's probability, for threshold selection and display; NaN where an input is missing."""
    return expit(blend_logit(scores, blend, size))


def margin(scores: dict[str, np.ndarray], decision: dict, size: int) -> np.ndarray:
    """Signed log-odds distance from a frozen policy's decision, in float64 (LEVEL_PLAN.md, logit space).

    ``scores`` are route log-odds. A rule's margin is ``z - logit(cut)``; an OR takes the max over its routes, a conjunction the min
    over its routes, a blend ``z - logit(threshold)``. The policy fires where the margin is >= 0, and the
    decision shifted by ``delta`` in log-odds fires where it is >= delta. Scan implements the same arithmetic
    (``scan/src/model/policy.rs``). Missing or NaN scores never fire.
    """
    result = np.full(size, -np.inf, dtype=np.float64)
    blend = decision.get("blend")
    conjunctions = decision.get("conjunctions") or []
    if blend:
        if conjunctions:
            raise ValueError("a policy cannot combine a learned blend with conjunctions")
        z = blend_logit(scores, blend, size)
        cut = _cut_logit(blend["threshold"])
        if cut is not None:
            result = _distance(z, cut)
        return result
    for route, threshold in (decision.get("thresholds") or {}).items():
        cut = _cut_logit(threshold)
        if route not in scores or cut is None:
            continue
        z = _logits(scores[route])
        np.maximum(result, _distance(z, cut), out=result)
    for group in conjunctions:
        cuts = {route: _cut_logit(t) for route, t in (group or {}).items()}
        if not cuts or any(c is None for c in cuts.values()):
            raise ValueError("conjunction thresholds must be nonempty and not null")
        if not group.keys() <= scores.keys():
            continue
        intersection = np.full(size, np.inf, dtype=np.float64)
        for route, cut in cuts.items():
            z = _logits(scores[route])
            np.minimum(intersection, _distance(z, cut), out=intersection)
        np.maximum(result, intersection, out=result)
    return np.where(np.isnan(result), -np.inf, result)  # keep +-inf: Scan's margins are infinite too


def union_threshold_rules(*decisions: dict) -> dict:
    """Combine pure OR rules without fitting or changing their decisions.

    For a route present in multiple rules, the lowest active threshold gives
    their union. A cut is active unless it is None (never fires), as in ``margin``, and the union
    retains the original numeric cut for anchor provenance. Blends and conjunctions require
    their original policy structure.
    Callers must separately check budgets and any wider-pool anchor safeguards.
    """
    cuts: dict[str, float] = {}
    for decision in decisions:
        if decision.get('blend'):
            raise ValueError('a learned blend cannot be flattened into OR thresholds')
        if decision.get('conjunctions'):
            raise ValueError('conjunctions cannot be flattened into OR thresholds')
        for route, threshold in (decision.get('thresholds') or {}).items():
            if threshold is None:
                continue
            cuts[route] = min(cuts.get(route, float('inf')), float(threshold))
    return {'thresholds': dict(sorted(cuts.items()))}


def swept_margin(scores: dict[str, np.ndarray], levels: list[dict], level: int,
                 size: int, *, severity: str = "hostile") -> np.ndarray:
    """Scan flags a file if any policy at or below the requested level fires."""
    result = np.full(size, -np.inf, dtype=np.float64)
    for item in levels:
        if int(item["level"]) <= level:
            entry = item.get(severity) or {}
            decision = entry.get("best", entry) or {}
            np.maximum(result, margin(scores, decision, size), out=result)
    return result


def routed_margin(scores: dict[str, np.ndarray], config: dict, policies: dict,
                  filetype: str, level: int, size: int, *, severity: str = "hostile") -> np.ndarray:
    """Apply the filetype grid, or scan's general-threshold fallback."""
    levels = routing_levels(scores, config, policies, filetype, severity=severity)
    return swept_margin(scores, levels, level, size, severity=severity)


def routing_levels(scores: dict, config: dict, policies: dict, filetype: str,
                   *, severity: str = "hostile") -> list[dict]:
    route = policies.get("routes", {}).get(f"filetypes/{filetype}", {})
    levels = route.get("levels", [])
    for item in levels:
        best = item.get(severity, {}).get("best") or {}
        if best.get("blend") or best.get("conjunctions") or any(
                value is not None for value in (best.get("thresholds") or {}).values()):
            return levels
    # scan omits grids with no usable policy and uses its general fallback.
    fallback = []
    for item in config["levels"]:
        threshold = item.get(severity, {}).get("thresholds", {}).get("general")  # absent: never fires
        fallback.append({"level": item["level"], severity: {
            "thresholds": {name: threshold for name in scores},
        }})
    return fallback


def first_firing_level(scores: dict, levels: list[dict], size: int, level: int,
                       *, severity: str = "hostile") -> tuple[np.ndarray, np.ndarray]:
    """Evaluate each saved policy once, retaining O(rows) state."""
    first = np.full(size, np.iinfo(np.int64).max, dtype=np.int64)
    rank = np.full(size, -np.inf, dtype=np.float64)
    for item in sorted(levels, key=lambda x: int(x["level"])):
        current = int(item["level"])
        entry = item.get(severity) or {}
        distance = margin(scores, entry.get("best", entry) or {}, size)
        first[(distance >= 0) & (first > current)] = current
        if current <= level:
            np.maximum(rank, distance, out=rank)
    return first, rank


def fixed_metrics(labels: np.ndarray, ranking: np.ndarray,
                  first: np.ndarray, grid: list[int], level: int, *, with_ci: bool = True,
                  probabilities: bool = False) -> dict:
    """Ranking diagnostics plus observed decisions; never fit on report labels."""
    from scipy.stats import beta
    from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

    positive = labels == 1
    n_pos, n_neg = int(positive.sum()), int((~positive).sum())
    rank = np.nan_to_num(ranking, nan=-1e30, neginf=-1e30, posinf=1e30)
    out = {"n_evaluated": len(labels),
           "roc_auc": float(roc_auc_score(labels, rank)) if n_pos and n_neg else None,
           "pr_auc": float(average_precision_score(labels, rank)) if n_pos else None,
           "brier": float(brier_score_loss(labels, rank)) if probabilities and len(labels) else None}
    for current in grid:
        hit = first <= current
        tp, fp = int((hit & positive).sum()), int((hit & ~positive).sum())
        field = f"recall_at_{current}_per_100M"
        out[field] = tp / n_pos if n_pos else None
        out[f"fp_at_{current}_per_100M"] = fp / n_neg * 1e8 if n_neg else None
        if with_ci and n_pos:
            out[field + "_ci_low"] = float(beta.ppf(.025, tp, n_pos - tp + 1)) if tp else 0.
            out[field + "_ci_high"] = float(beta.ppf(.975, tp + 1, n_pos - tp)) if tp < n_pos else 1.
        if current == level:
            out.update(tp=tp, fp=fp, tn=n_neg - fp, fn=n_pos - tp,
                       f1=2 * tp / (n_pos + tp + fp) if n_pos + tp + fp else 0.,
                       recall=out[field], fp_per_100M=out[f"fp_at_{current}_per_100M"])
    return out


def report(table, config: dict, policies: dict, *, level: int, severity: str = "hostile",
           with_ci: bool = True) -> dict:
    """Report locked-test performance of saved production decisions."""
    from collimator import ladder

    table = partition_table(table, "test")
    labels, filetypes = table["labels"], table["file_types"]
    scores = dict(zip(map(str, table["route_names"]), table_logits(table), strict=True))
    curve = config.get("level_curve")
    grid = sorted({level} | {int(item["level"]) for item in config["levels"]})
    # Retain only the two ensemble arrays needed for reporting: margin at the
    # requested operating point and first firing level. Avoid rows × levels RAM.
    if curve:
        grid = sorted(set(grid) | {0, level, config["default_severity_level"]})
        rank, real_levels = ladder.row_levels(table, config, policies, np.arange(len(labels)))
        first = ladder.wire_levels(real_levels)
        bases = ladder.curve_bases(policies)
    else:
        first = np.full(len(labels), np.iinfo(np.int64).max, dtype=np.int64)
        rank = np.full(len(labels), -np.inf, dtype=np.float64)
    allowed_routes = {}
    for ft in np.unique(filetypes):
        mask = filetypes == ft
        subset = {name: values[mask] for name, values in scores.items()}
        if curve:
            base = ladder.curve_base_for(bases, str(ft))
            members = set(subset) if base is None else {
                route
                for decision in (base["l0"], base["sweep"])
                for route in (
                    list((decision.get("thresholds") or {}).keys())
                    + (decision.get("blend") or {}).get("routes", [])
                    + [name for group in decision.get("conjunctions") or [] for name in group]
                )
            }
            allowed_routes[str(ft)] = sorted(
                name for name in members if name in subset and np.isfinite(subset[name]).any())
            continue
        levels = routing_levels(subset, config, policies, str(ft), severity=severity)
        members = set()
        for item in levels:
            if int(item["level"]) > level:
                continue
            entry = item.get(severity) or {}
            chosen = entry.get("best", entry) or {}
            members.update((chosen.get("thresholds") or {}).keys())
            members.update((chosen.get("blend") or {}).get("routes", []))
            for group in chosen.get("conjunctions") or []:
                members.update(group)
        allowed_routes[str(ft)] = sorted(
            name for name in members if name in subset and np.isfinite(subset[name]).any())
        first[mask], rank[mask] = first_firing_level(
            subset, levels, int(mask.sum()), level, severity=severity)

    def entry(mask, specialist=None):
        y = labels[mask]
        result = {"n_files": len(y), "n_malware": int((y == 1).sum()), "n_benign": int((y == 0).sum()),
                  "ensemble_strategy": "deployed_policy",
                  "ensemble": fixed_metrics(y, rank[mask], first[mask], grid, level, with_ci=with_ci)}
        for key, route in (("general", "general"), ("specialist", specialist)):
            if route not in scores:
                continue
            valid = mask & np.isfinite(scores[route])
            p = scores[route][valid]
            alone = {route: p}
            fired, _ = first_firing_level(alone, config["levels"], len(p), level, severity=severity)
            result[key] = fixed_metrics(labels[valid], expit(p), fired, grid, level, with_ci=with_ci,
                                        probabilities=True)  # Brier needs probabilities
        return result

    return {
        "schema": "azoth.per_filetype_metrics.v3",
        "calibration_snapshot_id": config.get("calibration_snapshot_id"),
        "operating_level": level, "severity": severity, "evaluated_on": "test_bucket_only",
        "calibration_fit_partition": config.get("fit_partition"),
        "decision_rule": "served_curve" if curve else "saved_policy_sweep",
        "ranking_score": "ladder_coordinate" if curve else "signed_policy_margin",
        **({"served_curve_sha256": ladder.curve_identity(config, policies)} if curve else {}),
        "n_rows_evaluated": len(labels), "with_ci": with_ci, "stacked_diagnostics": False,
        "filetypes": {str(ft): dict(entry(filetypes == ft, f"filetypes/{ft}"),
                                   ensemble_allowed_routes=allowed_routes[str(ft)])
                      for ft in np.unique(filetypes)},
        "filegroups": {str(fg): entry(table["file_groups"] == fg, f"filegroups/{fg}")
                       for fg in np.unique(table["file_groups"]) if fg},
        "all_files": entry(np.ones(len(labels), dtype=bool)),
    }
