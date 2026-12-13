#!/usr/bin/env python3
"""Publish gate: ship the staged bundle when its chosen default beats the deployed one's.

Each bundle chooses its own default FPR (``default_level`` in its locked-test
report, ``route_policy_eval_oof.json``). The gate compares what each default
actually delivers on that bundle's locked test partition, pooled across every
filetype:

    FP/100M = sum(fp at default) / benign      recall = sum(tp at default) / malware

  * no more false positives: the staged default's FPs stay within noise of the
    deployed default's, rescaled to the staged benign population (two standard
    deviations of Poisson noise on that expected count), and
  * recall either held or traded: the staged default's recall does not fall by
    more than two standard errors of the difference of the two proportions
    (plus ``--max-recall-loss``, 0 by default), or, when the FP rate improved
    beyond noise, it stays at or above ``--min-recall`` (77%), and
  * honest: the ladder's dev estimate at the default level sits within
    ``--default-range`` (0.8-1.25 times) of its label, when a ladder is shipped.

The output says whether the default's FP rate improved, held or worsened.

For context, never deciding: recall at every documented FPR (``ladder.REFERENCE_FPRS``
plus the staged presets and default, the rows LEVELS.md documents) with its
change from the deployed bundle at the same FPR, the largest per-filetype catch
swings between the two defaults, and every model (route) whose PR-AUC moved.

This is confirmation on the locked test partition, never selection: nothing
here feeds back into a choice.

Bypass with ``AZOTH_ALLOW_REGRESSION=1`` for a reviewed trade-off. Passes
(exit 0) when the deployed bundle has no eval to compare against.

Exit codes:
  0 — default no worse (or nothing to compare against); ship
  1 — default worse; do not ship
  2 — usage / IO error
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path

# The ladder's dev estimate at the default, as a fraction of the default's label. Circular (the cut is read
# off the same fit), so it only catches a broken inversion; the independent check replaces it (LEVEL_PLAN.md).
DEFAULT_RANGE = (0.8, 1.25)
LADDER_FILE = "level_ladder.json"
EVAL_FILE = "route_policy_eval_oof.json"
PER = 100_000_000
# A default whose FP rate improved may give up recall down to this floor (user, 2026-12-11).
MIN_RECALL = 0.77
# Per-filetype swings listed for context, per direction.
TOP_MOVES = 5
# A filetype is listed as collapsed when its recall at the default falls this much (the ladder's guard).
COLLAPSE_POINTS = 0.25
COLLAPSE_MIN_MALWARE = 50
# A model (route) is listed as better or worse when its malware-weighted PR-AUC
# moves at least this much — autocollie's PR-AUC tolerance.
ROUTE_PR_AUC_MOVE = 0.001


@dataclass(frozen=True)
class Pooled:
    tp: int
    fp: int
    malware: int
    benign: int

    @property
    def recall(self) -> float:
        return self.tp / self.malware if self.malware else 0.0

    @property
    def fp_rate(self) -> float:
        """False positives per PER benign files."""
        return self.fp * PER / self.benign if self.benign else 0.0


def _load(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as e:
        print(f"warning: failed to load {path}: {e}", file=sys.stderr)
        return {}


def _row(entry: dict, level: int) -> dict | None:
    return ((entry or {}).get("deployed_or_by_level") or {}).get(f"L{level}_hostile")


def _pool(report: dict, level: int) -> Pooled | None:
    """Pooled counts at ``level``, or None when no filetype carries the level."""
    filetypes = report.get("filetypes") or {}
    rows = [r for r in (_row(e, level) for e in filetypes.values()) if r]
    if not rows:
        return None
    if report.get("decision_rule") == "served_curve":
        # A missing slice must not contribute its denominator without its hits.
        if len(rows) != len(filetypes) or any(
            sum(int(e.get(label, 0)) for e in filetypes.values()) != report.get(label)
            for label in ("malware", "benign")
        ):
            return None
    malware = report.get("malware") or sum(e.get("malware", 0) or 0 for e in filetypes.values())
    benign = report.get("benign") or sum(e.get("benign", 0) or 0 for e in filetypes.values())
    return Pooled(
        tp=sum(int(r.get("tp") or 0) for r in rows),
        fp=sum(int(r.get("fp") or 0) for r in rows),
        malware=int(malware),
        benign=int(benign),
    )


def _check_curve_report(root: Path, report: dict) -> int | None:
    """Refuse a stale or grid-based report for a bundle that serves a curve."""
    from collimator import ladder

    config = _load(root / "config.json")
    curve = config.get("level_curve")
    if not curve:
        if report.get("decision_rule") == "served_curve":
            raise ValueError(f"{root}: report claims a served curve but bundle has none")
        return None
    if report.get("decision_rule") != "served_curve" or report.get("default_level") != config.get("default_severity_level"):
        raise ValueError(f"{root}: missing evaluation of the served FPR curve and default")
    if report.get("partition") != "test":
        raise ValueError(f"{root}: served FPR curve report is not from the locked test partition")
    expected = ladder.curve_identity(config, _load(root / "route_policies.json"))
    if report.get("served_curve_sha256") != expected:
        raise ValueError(f"{root}: evaluation does not match the bundle's served FPR curve and base policies")
    return int(curve["per"])


def _ladder_problem(staged_dir: Path, lo: float, hi: float) -> str | None:
    """The ladder's dev estimate at its default level, if outside [lo, hi] times the level's label."""
    ladder = _load(staged_dir / LADDER_FILE)
    if not ladder:
        print(f"  no {LADDER_FILE}: default-level honesty check skipped")
        return None
    per = int(ladder.get("per") or 0)
    if per != 100_000_000:
        return f"{LADDER_FILE} counts levels per {per or '?'} files, not per 100M; rerun the ladder"
    default = int(ladder.get("default_level", 0))
    rung = next((r for r in ladder.get("rungs") or [] if int(r.get("level", -1)) == default), None)
    if rung is None or rung.get("rate") is None:
        return f"{LADDER_FILE} has no estimate for its default level L{default}"
    rate = float(rung["rate"])
    print(f"  ladder: L{default} dev estimate {rate:.1f} per 100M ({rung.get('basis', '?')}), "
          f"allowed {lo:g}-{hi:g} times the label")
    if default > 0 and not lo * default <= rate <= hi * default:
        return f"L{default} dev estimate {rate:.1f} per 100M is outside {lo:g}-{hi:g} times its label"
    return None


def _fp_allowance(staged: Pooled, deployed: Pooled) -> float:
    """Most FPs the staged bundle may show and still count as no worse.

    The deployed FP count rescaled to the staged benign population, plus two
    standard deviations of Poisson noise on it.
    """
    expected = deployed.fp * (staged.benign / deployed.benign) if deployed.benign else deployed.fp
    return expected + 2 * math.sqrt(max(expected, 1.0))


def _recall_noise(staged: Pooled, deployed: Pooled) -> float:
    """Two standard errors of the difference between the two recalls."""
    var = sum(p.recall * (1 - p.recall) / p.malware for p in (staged, deployed) if p.malware)
    return 2 * math.sqrt(var)


def _default_level(root: Path, report: dict) -> int | None:
    level = report.get("default_level")
    if level is None:
        level = _load(root / "config.json").get("default_severity_level")
    return None if level is None else int(level)


def _documented_fprs(default: int) -> list[int]:
    """The FPRs LEVELS.md documents for a bundle with this default: the reference set, its presets, the default."""
    from collimator import ladder

    presets = {ladder.resolve_preset_fpr(p, default) for p in ladder.PRESET_LEVELS}
    return sorted(f for f in {*ladder.REFERENCE_FPRS, *presets, default} if f <= int(ladder.WIRE_MAX_LEVEL))


def _print_documented(staged: dict, deployed: dict, s_default: int, d_default: int) -> None:
    from collimator import ladder

    presets: dict[int, list[int]] = {}
    for p in ladder.PRESET_LEVELS:
        presets.setdefault(ladder.resolve_preset_fpr(p, s_default), []).append(p)
    fprs = _documented_fprs(s_default)
    print(f"\nrecall at the {len(fprs)} documented FPRs (staged vs deployed at the same FPR, informational):")
    print(f"  {'FPR':>7}  {'level':<7}  {'recall':>7}  {'vs deployed':>11}  {'FP/100M':>8}  {'deployed FP/100M':>16}")
    for fpr in fprs:
        s, d = _pool(staged, fpr), _pool(deployed, fpr)
        level = "=".join(f"L{p}" for p in presets.get(fpr, []))
        recall = f"{s.recall*100:6.2f}%" if s else "    n/a"
        delta = f"{round((s.recall - d.recall) * 100, 2) + 0.0:+.2f}pp" if s and d else "n/a"
        s_rate = f"{s.fp_rate:,.0f}" if s else "n/a"
        d_rate = f"{d.fp_rate:,.0f}" if d else "n/a"
        marks = [m for m, on in (("staged default", fpr == s_default), ("deployed default", fpr == d_default)) if on]
        tail = f"   ← {', '.join(marks)}" if marks else ""
        print(f"  {fpr:>7,}  {level:<7}  {recall:>7}  {delta:>11}  {s_rate:>8}  {d_rate:>16}{tail}")


def _moves(staged: dict, deployed: dict, s_level: int, d_level: int) -> list[tuple[int, str, float, float]]:
    """(tp delta, filetype, deployed recall, staged recall) for every filetype in both."""
    out = []
    s_ft, d_ft = staged.get("filetypes") or {}, deployed.get("filetypes") or {}
    for ft in s_ft.keys() & d_ft.keys():
        s, d = _row(s_ft[ft], s_level), _row(d_ft[ft], d_level)
        if not s or not d:
            continue
        out.append((
            int(s.get("tp") or 0) - int(d.get("tp") or 0), ft,
            float(d.get("recall") or 0.0), float(s.get("recall") or 0.0),
        ))
    return out


def _print_collapses(staged: dict, deployed: dict, s_level: int, d_level: int) -> None:
    """Filetypes whose recall at the default fell at least COLLAPSE_POINTS (informational)."""
    s_ft, d_ft = staged.get("filetypes") or {}, deployed.get("filetypes") or {}
    rows = []
    for ft in s_ft.keys() & d_ft.keys():
        s, d = _row(s_ft[ft], s_level), _row(d_ft[ft], d_level)
        malware = int((s_ft[ft] or {}).get("malware") or 0)
        if not s or not d or malware < COLLAPSE_MIN_MALWARE:
            continue
        d_rec, s_rec = float(d.get("recall") or 0.0), float(s.get("recall") or 0.0)
        if d_rec - s_rec >= COLLAPSE_POINTS - 1e-12:
            rows.append((s_rec - d_rec, ft, malware, d_rec, s_rec))
    if not rows:
        return
    print(f"\nfiletypes whose recall at the default fell ≥ {COLLAPSE_POINTS*100:.0f} points (informational):")
    for delta, ft, malware, d_rec, s_rec in sorted(rows):
        print(f"  {ft:<16} {d_rec*100:6.2f}% → {s_rec*100:6.2f}%   {malware:,} malware")


def _print_moves(staged: dict, deployed: dict, s_level: int, d_level: int) -> None:
    moves = _moves(staged, deployed, s_level, d_level)
    losses = sorted(m for m in moves if m[0] < 0)[:TOP_MOVES]
    gains = sorted((m for m in moves if m[0] > 0), reverse=True)[:TOP_MOVES]
    if not losses and not gains:
        return
    print(f"\nlargest per-filetype moves, deployed default FPR {d_level:,} → staged default FPR {s_level:,} "
          "(informational):")
    for delta, ft, d_rec, s_rec in gains + losses:
        print(f"  {ft:<16} {delta:+7,} caught   recall {d_rec*100:6.2f}% → {s_rec*100:6.2f}%")


def _route_metrics(report: dict) -> dict[str, dict[str, tuple[float, float, int]]]:
    """{route: {filetype: (pr_auc, recall_at_0fp, malware)}} from each slice."""
    out: dict = {}
    for ft, entry in (report.get("filetypes") or {}).items():
        malware = int((entry or {}).get("malware") or 0)
        for route, m in (((entry or {}).get("slice_metrics") or {}).get("routes") or {}).items():
            if isinstance(m, dict) and m.get("pr_auc") is not None:
                out.setdefault(route, {})[ft] = (
                    float(m["pr_auc"]), float(m.get("recall_at_0fp") or 0.0), malware,
                )
    return out


def _retrained(staged_dir: Path, deployed_dir: Path) -> set[str] | None:
    """Routes whose model or feature spec changed, or None when it can't be told."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from azoth_impact import changed_routes  # noqa: PLC0415
        return changed_routes(staged_dir, deployed_dir)[0]
    except Exception as e:  # noqa: BLE001 — attribution only; never blocks
        print(f"note: could not tell which models were retrained ({e})", file=sys.stderr)
        return None


def _print_route_moves(staged: dict, deployed: dict, retrained: set[str] | None) -> None:
    """Each model's PR-AUC and zero-FP recall, malware-weighted over the filetype
    slices it scores in both bundles, listed when PR-AUC moved at least
    ROUTE_PR_AUC_MOVE. Informational: models are judged by the bundle they make."""
    s_routes, d_routes = _route_metrics(staged), _route_metrics(deployed)
    rows = []
    for route in s_routes.keys() & d_routes.keys():
        common = s_routes[route].keys() & d_routes[route].keys()
        weight = sum(s_routes[route][ft][2] for ft in common)
        if not weight:
            continue
        def avg(side, i):  # noqa: E306
            return sum(side[route][ft][i] * s_routes[route][ft][2] for ft in common) / weight
        d_auc, s_auc = avg(d_routes, 0), avg(s_routes, 0)
        if abs(s_auc - d_auc) >= ROUTE_PR_AUC_MOVE:
            rows.append((s_auc - d_auc, route, d_auc, s_auc, avg(s_routes, 1) - avg(d_routes, 1), weight))
    for title, picked in (
        ("models that got better", sorted((r for r in rows if r[0] > 0), reverse=True)),
        ("models that got worse", sorted(r for r in rows if r[0] < 0)),
    ):
        if not picked:
            continue
        print(f"\n{title} (PR-AUC moved ≥ {ROUTE_PR_AUC_MOVE}, informational):")
        width = max(len(r[1]) for r in rows)
        for delta, route, d_auc, s_auc, d_r0, weight in picked:
            tag = "" if retrained is None else ("  retrained" if route in retrained else "  unchanged model")
            print(
                f"  {route:<{width}}  PR-AUC {d_auc:.4f} → {s_auc:.4f} ({delta:+.4f})"
                f"   zero-FP recall {d_r0*100:+.2f}pp   {weight:,} malware{tag}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--staged", type=Path, required=True)
    parser.add_argument(
        "--deployed", type=Path,
        default=Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
        / "atomdrift" / "scan" / "models" / "azoth",
    )
    parser.add_argument(
        "--max-recall-loss", type=float, default=0.0,
        help="Recall fall (fraction) tolerated at the default beyond noise. Default 0.",
    )
    parser.add_argument(
        "--min-recall", type=float, default=MIN_RECALL,
        help=f"Recall floor (fraction) at the default when a lower FP rate pays for lost recall. "
             f"Default {MIN_RECALL:g}.",
    )
    parser.add_argument(
        "--default-range", default=f"{DEFAULT_RANGE[0]:g},{DEFAULT_RANGE[1]:g}",
        help="Allowed dev estimate at the ladder's default level, as a fraction of its label (level_ladder.json).",
    )
    parser.add_argument(
        "--default-confirmation", type=Path,
        help="Manifest for a fresh cohort scored at the frozen candidate and incumbent defaults.",
    )
    parser.add_argument(
        "--require-default-confirmation", action="store_true",
        help="Require independent default confirmation once an incumbent bundle exists.",
    )
    args = parser.parse_args(argv)
    try:
        lo, hi = (float(x) for x in args.default_range.split(","))
    except ValueError:
        parser.error("--default-range must be two numbers")

    if args.default_confirmation:
        from azoth_default_confirmation import confirm

        try:
            result = confirm(args.default_confirmation, args.staged, args.deployed)
        except (KeyError, TypeError, ValueError, OSError) as error:
            print(f"invalid default confirmation: {error}", file=sys.stderr)
            return 2
        print(f"default confirmation: {json.dumps(result, sort_keys=True)}")
        if result["status"] != "pass":
            return 1
    elif args.require_default_confirmation and (args.deployed / "config.json").is_file():
        print("publish gate: missing --default-confirmation for the deployed incumbent", file=sys.stderr)
        return 2

    if os.environ.get("AZOTH_ALLOW_REGRESSION", "").strip().lower() in {"1", "true", "yes"}:
        print("AZOTH_ALLOW_REGRESSION set; skipping publish gate")
        return 0

    staged = _load(args.staged / EVAL_FILE)
    deployed = _load(args.deployed / EVAL_FILE)
    if not staged:
        print(f"error: staged bundle has no {EVAL_FILE} at {args.staged}", file=sys.stderr)
        return 2
    try:
        staged_per = _check_curve_report(args.staged, staged)
        if deployed:
            deployed_per = _check_curve_report(args.deployed, deployed)
            if staged_per != deployed_per:
                raise ValueError("staged and deployed FPRs are not on the same scale; a reviewed transition is required")
    except (ValueError, KeyError, TypeError) as error:
        print(f"publish gate: {error}", file=sys.stderr)
        return 2
    if not deployed:
        print(f"publish gate: no {EVAL_FILE} at {args.deployed}; nothing to compare against, passing")
        return 0
    if (staged_per or PER) != PER:
        print(f"publish gate: FPRs count per {staged_per:,} files, not per {PER:,}", file=sys.stderr)
        return 2

    s_default, d_default = _default_level(args.staged, staged), _default_level(args.deployed, deployed)
    if s_default is None or d_default is None:
        side = "staged" if s_default is None else "deployed"
        print(f"error: the {side} bundle names no default FPR", file=sys.stderr)
        return 2
    s, d = _pool(staged, s_default), _pool(deployed, d_default)
    if s is None or d is None:
        side, level = ("staged", s_default) if s is None else ("deployed", d_default)
        print(f"error: {side} eval has incomplete L{level}_hostile rows at its default", file=sys.stderr)
        return 2

    fp_allowed = _fp_allowance(s, d)
    expected = d.fp * (s.benign / d.benign) if d.benign else d.fp
    fp_word = (
        "improved" if s.fp < expected - 2 * math.sqrt(max(expected, 1.0))
        else "held" if s.fp <= fp_allowed else "worsened"
    )
    delta = s.recall - d.recall
    recall_allowed = _recall_noise(s, d) + args.max_recall_loss
    ratio = f" ({s.fp_rate / d.fp_rate:.2f}x)" if d.fp else ""
    print(
        f"publish gate: staged {args.staged} vs deployed {args.deployed}\n"
        f"  test partition: {d.malware:,} → {s.malware:,} malware, {d.benign:,} → {s.benign:,} benign\n"
        f"  chosen default: FPR {d_default:,} → FPR {s_default:,}\n"
        f"  FP/100M at default: {d.fp_rate:,.0f} → {s.fp_rate:,.0f}{ratio}"
    )
    print(
        f"    FPs {d.fp:,} of {d.benign:,} → {s.fp:,} of {s.benign:,} "
        f"(allowed ≤ {fp_allowed:,.0f}: deployed rate on the staged benign count, plus noise)\n"
        f"  recall at default: {d.recall*100:.2f}% → {s.recall*100:.2f}% ({delta*100:+.2f}pp, "
        f"allowed fall ≤ {recall_allowed*100:.2f}pp, or to {args.min_recall*100:.2f}% if the FP rate improved)"
    )
    traded = -delta > recall_allowed
    problems: list[str] = []
    if s.fp > fp_allowed:
        problems.append(
            f"FP/100M at the default rose {d.fp_rate:,.0f} → {s.fp_rate:,.0f} "
            f"({d.fp:,} → {s.fp:,} FPs; noise allows ≤ {fp_allowed:,.0f})"
        )
    if traded and fp_word != "improved":
        problems.append(
            f"recall at the default fell {-delta*100:.2f}pp ({d.recall*100:.2f}% → {s.recall*100:.2f}%; "
            f"allowed ≤ {recall_allowed*100:.2f}pp while the FP rate {fp_word})"
        )
    elif traded and s.recall < args.min_recall:
        problems.append(
            f"recall at the default fell to {s.recall*100:.2f}% ({d.recall*100:.2f}% before), below the "
            f"{args.min_recall*100:.2f}% floor for trading recall for a lower FP rate"
        )
    ladder_problem = _ladder_problem(args.staged, lo, hi)
    if ladder_problem:
        problems.append(ladder_problem)

    _print_documented(staged, deployed, s_default, d_default)
    _print_collapses(staged, deployed, s_default, d_default)
    _print_moves(staged, deployed, s_default, d_default)
    _print_route_moves(staged, deployed, _retrained(args.staged, args.deployed))
    print()
    if problems:
        print(f"FAIL: the default is worse, not shipping (FP rate {fp_word}) —")
        for p in problems:
            print(f"  - {p}")
        print("Set AZOTH_ALLOW_REGRESSION=1 to ship anyway after review.")
        return 1
    recall_word = (
        f"recall traded down to {s.recall*100:.2f}% (floor {args.min_recall*100:.2f}%)" if traded
        else f"recall held ({delta*100:+.2f}pp)"
    )
    print(f"PASS: FP rate at the default {fp_word} ({d.fp_rate:,.0f} → {s.fp_rate:,.0f} per 100M) and {recall_word}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
