#!/usr/bin/env python3
"""Publish gate: ship the staged bundle when it is better overall across the tail band.

Reads ``route_policy_eval_oof.json`` from the staged bundle and from the
bundle currently deployed — each bundle's deployed ensemble scored on the
locked test partition — and pools it across every filetype:

    recall(L) = sum(tp at L) / malware      fp(L) = sum(fp at L)

The judged FPRs (``--levels``) are 100/250/500/1000 false positives per 100
million files, the same tail band training and Autocollie optimize. The bundle
chooses its own default. The strictest settings are too noisy to judge. The rule:

  * better:   at least one band level's recall rises by more than
              ``--min-gain`` (0.1pp), or all rise by at least 0.02pp
              with a combined rise of at least 0.06pp, and
  * no worse: no band level falls by more than ``--max-loss`` (0.2pp), and
              neither guard level (``--guards``, 2500 and 10000) does, and
  * honest:   FPs at each band and guard level stay within noise of the
              deployed bundle's, so recall was not bought with false positives,
              and the ladder's dev estimate at the default level sits within
              ``--default-range`` (0.8-1.25 times) of its label.

This is confirmation on the locked test partition, never selection: nothing
here feeds back into a choice.

A bundle whose levels are stricter than the deployed bundle's (fewer FPs and
less recall at those levels) is a better model when it catches more at the same FP
count, but the level-for-level rule reads it as a loss. So when that rule fails
and only on recall, the same rule is applied at matched FPs: the deployed
bundle's recall at each level against the staged bundle's recall at no more FPs
(the deployed count rescaled to the staged benign population), read off the
staged bundle's whole level grid, interpolating between neighbouring levels.
That path never relaxes the honesty check, so it cannot ship more FPs; what
ships is quieter at those levels, and the output says by how much.

Per-filetype and per-model swings do not decide anything — a bundle that
trades a few hundred catches on one filetype for thousands elsewhere is a
better bundle. Both are printed so they can be looked at: the largest
per-filetype catch swings at each level, and every model (route) whose PR-AUC
moved, marked retrained or unchanged.

Bypass with ``AZOTH_ALLOW_REGRESSION=1`` for a reviewed trade-off. Passes
(exit 0) when the deployed bundle has no eval to compare against.

Exit codes:
  0 — better overall (or nothing to compare against); ship
  1 — not better overall; do not ship
  2 — usage / IO error
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

LEVELS = (100, 250, 500, 1000)  # per 100M
GUARDS = (2500, 10000)
# The ladder's dev estimate at the default, as a fraction of the default's label. Circular (the cut is read
# off the same fit), so it only catches a broken inversion; the independent check replaces it (LEVEL_PLAN.md).
DEFAULT_RANGE = (0.8, 1.25)
LADDER_FILE = "level_ladder.json"
EVAL_FILE = "route_policy_eval_oof.json"
# Per-filetype swings listed for context, per level and direction.
TOP_MOVES = 5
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


def _grid(report: dict) -> list[tuple[int, int]]:
    """(pooled fp, pooled tp) at every level the report carries, by FP, then TP."""
    levels = {
        int(m.group(1))
        for entry in (report.get("filetypes") or {}).values()
        for key in ((entry or {}).get("deployed_or_by_level") or {})
        if (m := re.fullmatch(r"L(\d+)_hostile", key))
    }
    return sorted({(p.fp, p.tp) for p in map(lambda lvl: _pool(report, lvl), levels) if p})


def _tp_at_fp(grid: list[tuple[int, int]], limit: float) -> float:
    """Most malware the grid catches at no more than ``limit`` FPs.

    Between two neighbouring levels the count is interpolated: alternating their
    thresholds reaches every point on the line between them. Flagging nothing
    (0 FP, 0 TP) is always reachable.
    """
    best, prev = 0.0, (0, 0)
    for fp, tp in grid:
        if fp <= limit:
            best = max(best, tp)
        elif prev[0] <= limit and fp > prev[0]:
            best = max(best, prev[1] + (tp - prev[1]) * (limit - prev[0]) / (fp - prev[0]))
        if tp >= prev[1]:
            prev = (fp, tp)
    return best


def _judge(deltas: dict[int, float], min_gain: float, max_loss: float, what: str) -> tuple[list[str], list[str]]:
    """(gains, problems) for recall deltas at the judged levels."""
    names = [f"L{level}" for level in deltas]
    gains, problems = [], []
    for level, delta in deltas.items():
        if delta > min_gain:
            gains.append(f"L{level} {delta*100:+.2f}pp{what}")
        if -delta > max_loss:
            problems.append(f"L{level} recall{what} fell {-delta*100:.2f}pp (more than {max_loss*100:.2f}pp)")
    if not gains and all(d >= 0.0002 - 1e-12 for d in deltas.values()) and sum(deltas.values()) >= 0.0006 - 1e-12:
        gains.append(f"{' and '.join(names)} combined {sum(deltas.values())*100:+.2f}pp{what}")
    if not gains:
        problems.append(f"neither {' nor '.join(names)} recall{what} rose more than {min_gain*100:.2f}pp")
    return gains, problems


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


def _moves(staged: dict, deployed: dict, level: int) -> list[tuple[int, str, float, float]]:
    """(tp delta, filetype, deployed recall, staged recall) for every filetype in both."""
    out = []
    s_ft, d_ft = staged.get("filetypes") or {}, deployed.get("filetypes") or {}
    for ft in s_ft.keys() & d_ft.keys():
        s, d = _row(s_ft[ft], level), _row(d_ft[ft], level)
        if not s or not d:
            continue
        out.append((
            int(s.get("tp") or 0) - int(d.get("tp") or 0), ft,
            float(d.get("recall") or 0.0), float(s.get("recall") or 0.0),
        ))
    return out


def _print_moves(staged: dict, deployed: dict, levels: tuple[int, ...]) -> None:
    for level in levels:
        moves = _moves(staged, deployed, level)
        losses = sorted(m for m in moves if m[0] < 0)[:TOP_MOVES]
        gains = sorted((m for m in moves if m[0] > 0), reverse=True)[:TOP_MOVES]
        if not losses and not gains:
            continue
        print(f"\nlargest per-filetype moves at L{level} (informational):")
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
        "--min-gain", type=float, default=0.001,
        help="Recall rise (fraction) at a judged level that counts as better. Default 0.001 = 0.1pp.",
    )
    parser.add_argument(
        "--max-loss", type=float, default=0.002,
        help="Largest recall fall (fraction) tolerated at a judged level. Default 0.002 = 0.2pp.",
    )
    parser.add_argument(
        "--levels", default=",".join(map(str, LEVELS)),
        help=f"Comma-separated levels to judge. Default {','.join(map(str, LEVELS))}.",
    )
    parser.add_argument(
        "--guards", default=",".join(map(str, GUARDS)),
        help=f"Comma-separated looser levels whose recall must not fall. Default {','.join(map(str, GUARDS))}.",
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
        levels = tuple(int(x) for x in args.levels.split(",") if x.strip())
        guards = tuple(int(x) for x in args.guards.split(",") if x.strip() and int(x) not in levels)
        lo, hi = (float(x) for x in args.default_range.split(","))
    except ValueError:
        parser.error("--levels/--guards must be comma-separated integers and --default-range two numbers")
    if not levels:
        parser.error("--levels names no level")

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

    pooled: dict[int, tuple[Pooled, Pooled]] = {}
    for level in levels:
        s, d = _pool(staged, level), _pool(deployed, level)
        if s is None:
            print(f"error: staged eval has no L{level}_hostile rows", file=sys.stderr)
            return 2
        if d is None:
            if deployed_per is not None:
                print(f"error: deployed served curve has incomplete L{level}_hostile rows", file=sys.stderr)
                return 2
            print(f"publish gate: deployed eval has no L{level}_hostile rows (older grid); passing")
            return 0
        pooled[level] = (s, d)
    guarded: dict[int, tuple[Pooled, Pooled]] = {}
    for level in guards:
        s, d = _pool(staged, level), _pool(deployed, level)
        if s is None or d is None:
            if staged_per is not None:
                print(f"error: served curve guard L{level} is incomplete", file=sys.stderr)
                return 2
            print(f"publish gate: guard L{level} missing from the {'staged' if s is None else 'deployed'} eval; "
                  "not judged")
            continue
        guarded[level] = (s, d)

    s0, d0 = pooled[levels[0]]
    print(
        f"publish gate: staged {args.staged} vs deployed {args.deployed}\n"
        f"  test partition: {d0.malware:,} → {s0.malware:,} malware, "
        f"{d0.benign:,} → {s0.benign:,} benign"
    )
    deltas: dict[int, float] = {}
    fp_problems: list[str] = []
    for level, (s, d) in pooled.items():
        delta = s.recall - d.recall
        deltas[level] = delta
        allowed = _fp_allowance(s, d)
        print(
            f"  L{level:<3} recall {d.recall*100:6.2f}% → {s.recall*100:6.2f}% ({delta*100:+.2f}pp)"
            f"   FP {d.fp:,} → {s.fp:,} (allowed ≤ {allowed:,.0f})"
        )
        if s.fp > allowed:
            fp_problems.append(f"L{level} FPs rose {d.fp:,} → {s.fp:,} (more than noise allows: ≤ {allowed:,.0f})")
    gains, problems = _judge(deltas, args.min_gain, args.max_loss, "")
    print(f"  band L{'/L'.join(map(str, levels))} mean recall {sum(deltas.values()) / len(deltas) * 100:+.2f}pp")
    for level, (s, d) in guarded.items():
        delta = s.recall - d.recall
        allowed = _fp_allowance(s, d)
        print(
            f"  L{level:<3} recall {d.recall*100:6.2f}% → {s.recall*100:6.2f}% ({delta*100:+.2f}pp)"
            f"   FP {d.fp:,} → {s.fp:,} (allowed ≤ {allowed:,.0f})   guard"
        )
        if -delta > args.max_loss:
            problems.append(f"guard L{level} recall fell {-delta*100:.2f}pp (more than {args.max_loss*100:.2f}pp)")
        if s.fp > allowed:
            fp_problems.append(f"L{level} FPs rose {d.fp:,} → {s.fp:,} (more than noise allows: ≤ {allowed:,.0f})")
    ladder_problem = _ladder_problem(args.staged, lo, hi)
    if ladder_problem:
        fp_problems.append(ladder_problem)

    # The staged bundle's recall at the deployed bundle's FP count at each level.
    grid = _grid(staged)
    matched: dict[int, float] = {}
    print("  at matched FPs (staged recall at no more FPs than deployed, across its level grid):")
    for level, (s, d) in pooled.items():
        limit = d.fp * (s.benign / d.benign) if d.benign else d.fp
        recall = _tp_at_fp(grid, limit) / s.malware if s.malware else 0.0
        matched[level] = recall - d.recall
        print(
            f"  L{level:<3} recall {d.recall*100:6.2f}% → {recall*100:6.2f}% ({matched[level]*100:+.2f}pp)"
            f"   at ≤ {limit:,.0f} FP"
        )
    m_gains, m_problems = _judge(matched, args.min_gain, args.max_loss, " at matched FPs")
    for level, (s, d) in guarded.items():
        limit = d.fp * (s.benign / d.benign) if d.benign else d.fp
        delta = (_tp_at_fp(grid, limit) / s.malware if s.malware else 0.0) - d.recall
        if -delta > args.max_loss:
            m_problems.append(f"guard L{level} recall at matched FPs fell {-delta*100:.2f}pp")

    _print_moves(staged, deployed, levels)
    _print_route_moves(staged, deployed, _retrained(args.staged, args.deployed))
    print()
    if fp_problems or (problems and m_problems):
        print("FAIL: not better overall, not shipping —")
        for p in fp_problems + problems + (m_problems if problems else []):
            print(f"  - {p}")
        print("Set AZOTH_ALLOW_REGRESSION=1 to ship anyway after review.")
        return 1
    if problems:
        quieter = ", ".join(
            f"L{level} recall {deltas[level]*100:+.2f}pp, FP {d.fp:,} → {s.fp:,}"
            for level, (s, d) in pooled.items()
        )
        print(
            f"PASS: better at matched FPs ({', '.join(m_gains)}); no level fell more than "
            f"{args.max_loss*100:.2f}pp at matched FPs and FPs are within noise.\n"
            f"  Ships stricter levels than deployed: {quieter}."
        )
        return 0
    print(
        f"PASS: better overall ({', '.join(gains)}); no level fell more than "
        f"{args.max_loss*100:.2f}pp and FPs are within noise."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
