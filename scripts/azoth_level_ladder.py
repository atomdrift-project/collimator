#!/usr/bin/env python3
"""Set every severity level of a bundle from one shared logit shift (LEVEL_PLAN.md, src/collimator/ladder.py).

Runs after azoth_route_policy_search.py. Level L > 0 targets L false positives per 10 million benign files
across the file population; L0 sits one step stricter than L1.

  1. Cross-fit within dev: for each of K folds (by sha bucket), recalibrate the per-route levels and rerun
     policy search on the other K-1 folds, then take the held-out fold's margins against the fold's L0 and
     L25 entries. Test is never read.
  2. Weight each filetype by its share of the file population (a sample of hopper's `unknown` files,
     cached as population_mix.json). Fit one cross-fitted offset per filetype base (on by default; see
     OFFSET_SHRINK), then choose one shift per level on the cross-fitted path.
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

from collimator import data, ladder, model_bounds, policy, recall_blend, thresholds  # noqa: E402

# The default level (user, 2026-12-07): start at the strictest grid level whose cross-fitted dev recall reaches
# RECALL_GOAL, then step to stricter levels while each step pays for itself: every point of recall given up must
# cut the false-positive rate by at least TRADE_PER_POINT ("I'd trade 1% of recall to reduce false-positives by
# 10%"), never below RECALL_FLOOR (77%, user). Steps are judged one grid level at a time on the fitted rates, in
# log rate so they compound; the walk stops at the first step that does not pay, keeping the recall. Test
# confirms; it never chooses.
RECALL_GOAL = 0.84
RECALL_FLOOR = 0.77
TRADE_PER_POINT = 0.10
# No stricter step may wipe out a filetype (user, 2026-12-11): a step that costs any filetype with at least
# COLLAPSE_MIN_MALWARE held-out malware COLLAPSE_POINTS of its own recall is refused, however much it pays in
# pooled terms. The 2026-12-11 default (L500) took ruby from 85% to 0% and php from 82% to 22% on dev for
# a pooled step that looked cheap, because one shared shift crosses a filetype's malware all at once.
COLLAPSE_POINTS = 0.25
COLLAPSE_MIN_MALWARE = 50


def filetype_recalls(held: dict[str, ladder.HeldOut], rungs: list[ladder.Rung], a_last: float,
                     a_max: float = ladder.A_MAX) -> dict[int, dict[str, tuple[float, int]]]:
    """Per rung level, each filetype's cross-fitted dev recall and malware count at the rung's path point."""
    out: dict[int, dict[str, tuple[float, int]]] = {r.level: {} for r in rungs}
    for ft, h in held.items():
        malware = h.labels == 1
        n = int(malware.sum())
        if not n:
            continue
        t = ladder.path_coordinate(h.m0, h.m25, a_last, a_max=a_max)[malware]
        t = t[~np.isnan(t)]
        for r in rungs:
            out[r.level][ft] = (float((t >= r.t).sum()) / n, n)
    return out


def collapses(by_filetype: dict[int, dict[str, tuple[float, int]]] | None, looser: int, stricter: int,
              points: float = COLLAPSE_POINTS, min_malware: int = COLLAPSE_MIN_MALWARE) -> list[dict]:
    """The filetypes a step from ``looser`` to ``stricter`` costs at least ``points`` of their own recall."""
    if not by_filetype:
        return []
    before, after = by_filetype.get(looser) or {}, by_filetype.get(stricter) or {}
    out = [{"filetype": ft, "malware": n, "recall_before": rec, "recall_after": after[ft][0]}
           for ft, (rec, n) in before.items()
           if n >= min_malware and ft in after and rec - after[ft][0] >= points - 1e-12]
    return sorted(out, key=lambda c: c["recall_after"] - c["recall_before"])


def choose_default(rungs: list[ladder.Rung], goal: float = RECALL_GOAL, floor: float = RECALL_FLOOR,
                   trade: float = TRADE_PER_POINT, override: int | None = None,
                   by_filetype: dict[int, dict[str, tuple[float, int]]] | None = None,
                   collapse_points: float = COLLAPSE_POINTS, collapse_min_malware: int = COLLAPSE_MIN_MALWARE) -> dict:
    """The default level and the evidence for it: where the goal is met, and each stricter step weighed.

    ``by_filetype`` (filetype_recalls) arms the collapse guard: a step that costs a filetype with at least
    ``collapse_min_malware`` dev malware ``collapse_points`` of its recall stops the walk.
    """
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
        step = {"from": chosen.level, "to": stricter.level, "recall_points": points,
                "fp_cut": -math.expm1(-cut), "fp_cut_per_point": -math.expm1(-cut / points) if points > 0
                else None, "pays": pays}
        lost = collapses(by_filetype, chosen.level, stricter.level, collapse_points, collapse_min_malware)
        if lost:
            steps.append({**step, "pays": False, "collapses": lost})
            stop = (f"L{chosen.level} -> L{stricter.level} collapses " + ", ".join(
                f"{c['filetype']} {100 * c['recall_before']:.0f}% -> {100 * c['recall_after']:.0f}%" for c in lost))
            break
        steps.append(step)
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

    from collimator.mirror import live_dsn  # noqa: PLC0415

    # The unlabeled population is not in a mirror: ask the database it was copied from.
    with psycopg.connect(live_dsn(dsn)) as conn, conn.cursor() as cur:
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
        into.setdefault(str(ft), []).append((table["labels"][idx], m0, m25, table["row_ids"][idx]))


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
    return {ft: ladder.HeldOut(*(np.concatenate([p[i] for p in ps]) for i in range(4))) for ft, ps in parts.items()}


HELD_OUT_FIELDS = ("labels", "m0", "m25", "row_ids")

# Per-filetype offsets (on by default; --no-filetype-offsets for the shared shift alone). One shared shift leaves some filetypes with
# cheap recall unspent and others overspent. Each filetype that owns base decisions gets one log-odds offset
# (its base cuts move down by it, so its margins move up), fitted by coordinate ascent to maximise pooled
# cross-fitted dev recall at the fit level's population rate, then shrunk. Nested cross-fitting on the
# 2026-12-11 bundle (out/level_plan/offsets-20261211): one set fitted at L1500 and halved beat the shared
# shift at every level from L250 (+9.0 recall points) to L5000 (+2.4), in at least 7 of 8 held-out folds.
# Offsets fitted on the rows that also measure the rate make it look lower than it is, so the curve is fitted
# on cross-fitted offsets: each fold's rows carry the offsets fitted on the other folds. The bundle ships the
# offsets fitted on every fold. Filetypes the rate does not weigh (under ladder.MIN_BENIGN dev benign files,
# or outside the population mix) are never offset: their false positives would cost nothing here. Nor are
# filetypes with under OFFSET_MIN_MALWARE dev malware (the policy search's own slice minimum): a handful of
# malware files moves their offset to the grid's edge from one fold to the next.
OFFSET_MIN_MALWARE = 50
# No-collapse guard on the offsets (12-11): pooled recall alone moved budget from small filetypes to large ones
# (rust 18.6% -> 1.2% at L1250 on the 12-11 bundle). A move is kept only if, with the shipped (shrunk) offsets,
# no filetype with COLLAPSE_MIN_MALWARE dev malware loses more than OFFSET_MAX_LOSS recall against the shared
# shift at any of OFFSET_GUARD_LEVELS, the region where the default lands.
OFFSET_MAX_LOSS = 0.10
OFFSET_GUARD_LEVELS = (500.0, 1000.0, 1500.0)
OFFSET_GRID = np.arange(-3.0, 3.0 + 1e-9, 0.25)
OFFSET_SHRINK = 0.5
OFFSET_FIT_LEVEL = 1500
OFFSET_SWEEPS = 3


def row_folds(table: dict, held: dict[str, ladder.HeldOut], k: int) -> dict[str, np.ndarray]:
    """Each held-out row's fold (fold_buckets: dev buckets interleaved by k)."""
    order = np.argsort(table["row_ids"], kind="stable")
    ids, buckets = table["row_ids"][order], table["sha_bucket"][order]
    out = {}
    for ft, h in held.items():
        pos = np.searchsorted(ids, h.row_ids)
        if not (pos < ids.size).all() or not (ids[np.minimum(pos, ids.size - 1)] == h.row_ids).all():
            raise ValueError(f"{ft}: held-out rows are not in the score table")
        out[ft] = (buckets[pos] - data.TEST_BUCKET_MAX) % k
    return out


class _OffsetFit:
    """Pooled recall at a population rate for any offsets, scored from per-unit sorted path coordinates."""

    def __init__(self, held, units, rows, weights, scale, a_last, a_max, protect_min_malware=COLLAPSE_MIN_MALWARE):
        self.held, self.units, self.rows, self.a_last, self.a_max = held, units, rows, a_last, a_max
        self.n_malware = sum(int((held[ft].labels[rows[ft]] == 1).sum()) for fts in units.values() for ft in fts)
        self.protected = {ft for fts in units.values() for ft in fts
                          if int((held[ft].labels[rows[ft]] == 1).sum()) >= protect_min_malware}
        # Rate weight of each benign row: its filetype's population weight over that filetype's benign rows here.
        self.benign_weight = {}
        for fts in units.values():
            for ft in fts:
                benign = int((held[ft].labels[rows[ft]] == 0).sum())
                self.benign_weight[ft] = weights.get(ft, 0.0) * scale * ladder.PER / benign if benign else 0.0
        self.current = {u: self._sorted(u, 0.0) for u in units}

    def _sorted(self, unit, offset):
        neg_b, w_b, neg_m, per_ft = [], [], [], {}
        for ft in self.units[unit]:
            h, r = self.held[ft], self.rows[ft]
            t = ladder.path_coordinate(h.m0[r] + offset, h.m25[r] + offset, self.a_last, a_max=self.a_max)
            t = np.where(np.isnan(t), -np.inf, t)
            y = h.labels[r]
            neg_b.append(-t[y == 0])
            w_b.append(np.full(int((y == 0).sum()), self.benign_weight[ft]))
            neg_m.append(-t[y == 1])
            if ft in self.protected:
                per_ft[ft] = np.sort(-t[y == 1])
        nb, wb = np.concatenate(neg_b), np.concatenate(w_b)
        o = np.argsort(nb, kind="stable")
        return nb[o], np.r_[0.0, np.cumsum(wb[o])], np.sort(np.concatenate(neg_m)), per_ft

    @staticmethod
    def _cut(state, target: float) -> float:
        lo, hi = -64.0, 64.0  # the rate falls as the cut rises
        for _ in range(60):
            mid = (lo + hi) / 2
            rate = sum(s[1][np.searchsorted(s[0], -mid, side="right")] for s in state.values())
            lo, hi = (mid, hi) if rate > target else (lo, mid)
        return hi

    def recall(self, state) -> float:
        cut = self._cut(state, self.target)
        return sum(np.searchsorted(s[2], -cut, side="right") for s in state.values()) / max(self.n_malware, 1)

    def filetype_recalls(self, state, target: float) -> dict[str, float]:
        cut = self._cut(state, target)
        return {ft: np.searchsorted(nm, -cut, side="right") / nm.size
                for s in state.values() for ft, nm in s[3].items()}

    def fit(self, adjustable, target: float, grid=OFFSET_GRID, sweeps: int = OFFSET_SWEEPS, shrink: float = 1.0,
            max_loss: float | None = None, guard_levels=OFFSET_GUARD_LEVELS) -> dict[str, float]:
        """Coordinate ascent on raw offsets; with ``max_loss``, every kept move leaves the shrunk offsets
        within ``max_loss`` of the shared shift's recall for each protected filetype at ``guard_levels``."""
        self.target = target
        offsets = {u: 0.0 for u in self.units}
        best = self.recall(self.current)
        guarded = max_loss is not None and bool(self.protected)
        if guarded:
            floor = {lv: {ft: r - max_loss for ft, r in self.filetype_recalls(self.current, lv).items()}
                     for lv in guard_levels}
            shrunk = dict(self.current)

        def safe(state) -> bool:
            for lv, lows in floor.items():
                got = self.filetype_recalls(state, lv)
                if any(got[ft] < low - 1e-12 for ft, low in lows.items()):
                    return False
            return True

        for _ in range(sweeps):
            changed = False
            for u in adjustable:
                variants = {float(v): self._sorted(u, float(v)) for v in grid}
                keep, keep_shrunk = offsets[u], None
                for v, sorted_u in variants.items():
                    r = self.recall({**self.current, u: sorted_u})
                    if r <= best + 1e-12:
                        continue
                    if guarded:
                        candidate = self._sorted(u, shrink * v)
                        if not safe({**shrunk, u: candidate}):
                            continue
                        keep_shrunk = candidate
                    best, keep, changed = r, v, True
                offsets[u] = keep
                self.current[u] = variants[keep] if keep in variants else self._sorted(u, keep)
                if guarded and keep_shrunk is not None:
                    shrunk[u] = keep_shrunk
            if not changed:
                break
        return offsets


def offset_units(held: dict[str, ladder.HeldOut], bases: dict) -> dict[str, list[str]]:
    """Each base owner and the filetypes that use its base decisions."""
    units: dict[str, list[str]] = {}
    for ft in held:
        owner = ladder.curve_base_key(bases, ft)
        if owner is not None:
            units.setdefault(owner, []).append(ft)
    return units


def fit_offsets(held: dict[str, ladder.HeldOut], units: dict[str, list[str]], rows: dict[str, np.ndarray],
                weights: dict[str, float], *, scale: float, a_last: float = 0.0, level: float = OFFSET_FIT_LEVEL,
                shrink: float = OFFSET_SHRINK, grid=OFFSET_GRID, min_malware: int = OFFSET_MIN_MALWARE,
                max_loss: float | None = OFFSET_MAX_LOSS, guard_levels=OFFSET_GUARD_LEVELS) -> dict[str, float]:
    """Shrunk offsets per unit, fitted on ``rows``; units the rate does not weigh, or small ones, stay at 0.
    ``max_loss`` None turns the no-collapse guard off."""
    adjustable = sorted(u for u, fts in units.items() if weights.get(u, 0.0) > 0
                        and sum(int((held[ft].labels[rows[ft]] == 1).sum()) for ft in fts) >= min_malware)
    model = _OffsetFit(held, units, rows, weights, scale, a_last, ladder.A_MAX)
    raw = model.fit(adjustable, level, grid, shrink=shrink, max_loss=max_loss, guard_levels=guard_levels)
    return {u: shrink * v for u, v in raw.items()}


def _fit_without_fold(held, folds, units, weights, fold, kwargs) -> dict[str, float]:
    """Offsets fitted on every row outside ``fold`` (fold -1: every row)."""
    rows = {ft: folds[ft] != fold for fts in units.values() for ft in fts}
    return fit_offsets(held, units, rows, weights, **kwargs)


def fit_filetype_offsets(held: dict[str, ladder.HeldOut], folds: dict[str, np.ndarray], k: int, bases: dict,
                         weights: dict[str, float], *, scale: float, a_last: float = 0.0,
                         level: float = OFFSET_FIT_LEVEL, shrink: float = OFFSET_SHRINK, grid=OFFSET_GRID,
                         min_malware: int = OFFSET_MIN_MALWARE, max_loss: float | None = OFFSET_MAX_LOSS,
                         workers: int = 1) -> tuple[dict[str, ladder.HeldOut], dict[str, float], list[dict]]:
    """Cross-fitted margins with offsets, the offsets to ship (per base owner) and each fold's offsets.

    The k fold fits and the final fit are independent: ``workers`` > 1 runs them in processes.
    """
    units = offset_units(held, bases)
    kwargs = {"scale": scale, "a_last": a_last, "level": level, "shrink": shrink, "grid": grid,
              "min_malware": min_malware, "max_loss": max_loss}
    fits = [*range(k), -1]
    if workers > 1:
        import multiprocessing  # noqa: PLC0415
        from concurrent.futures import ProcessPoolExecutor  # noqa: PLC0415

        with ProcessPoolExecutor(min(workers, len(fits)), mp_context=multiprocessing.get_context("fork")) as pool:
            done = list(pool.map(_fit_without_fold, *zip(*[(held, folds, units, weights, f, kwargs) for f in fits])))
    else:
        done = [_fit_without_fold(held, folds, units, weights, f, kwargs) for f in fits]
    per_fold, final = done[:k], done[k]
    return apply_fold_offsets(held, folds, units, per_fold), {u: v for u, v in final.items() if v}, per_fold


def apply_fold_offsets(held, folds, units, per_fold):
    """Apply either the original offsets or the sparse per-fold report saved by the ladder."""
    owner_of = {ft: u for u, fts in units.items() for ft in fts}
    adjusted = {}
    for ft, h in held.items():
        u = owner_of.get(ft)
        o = np.zeros(h.labels.size) if u is None else np.array([fold_offsets.get(u, 0.) for fold_offsets in per_fold])[folds[ft]]
        adjusted[ft] = ladder.HeldOut(h.labels, h.m0 + o, h.m25 + o, h.row_ids)
    return adjusted


def set_bases(policies: dict) -> None:
    for entry in policies["routes"].values():
        levels = entry.get("levels") or []
        entry["ladder_base"] = {"l0": ladder.decision_only(ladder.entry_decision(levels, 0)),
                                "sweep": ladder.decision_only(ladder.sweep_decision(levels, 25))}


def offset_bases(policies: dict, offsets: dict[str, float]) -> None:
    """Move each owner's base decisions down by its offset (its margins up by it)."""
    for entry in policies["routes"].values():
        ft = entry.get("filetype")
        if ft in offsets and entry.get("ladder_base"):
            entry["ladder_base"] = {name: ladder.shift_decision(d, -offsets[ft]) if d else d
                                    for name, d in entry["ladder_base"].items()}


def held_out_identity(root: Path, table_path: Path, folds: int) -> dict:
    """What cross-fitted margins depend on: the pre-ladder policies and config, the score table, the folds."""
    stat = table_path.stat()
    return {"policies": _sha256(root / "route_policies.base.json"), "config": _sha256(root / "config.base.json"),
            "score_table": str(table_path.resolve()), "score_table_size": stat.st_size,
            "score_table_mtime": int(stat.st_mtime), "folds": folds}


def save_held_out(path: Path, held: dict[str, ladder.HeldOut], identity: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arrays = {f"{name}/{ft}": getattr(h, name) for ft, h in held.items() for name in HELD_OUT_FIELDS
              if getattr(h, name) is not None}
    tmp = path.with_name(path.name + ".tmp.npz")
    np.savez(tmp, identity=np.array(json.dumps(identity, sort_keys=True)), **arrays)
    tmp.replace(path)


def load_held_out(path: Path) -> tuple[dict[str, ladder.HeldOut], dict | None]:
    """Cached margins and the identity they were saved with (None for caches written before identities)."""
    with np.load(path) as npz:
        identity = json.loads(str(npz["identity"])) if "identity" in npz.files else None
        fts = sorted({key.split("/", 1)[1] for key in npz.files if "/" in key})
        held = {ft: ladder.HeldOut(*(npz[f"{name}/{ft}"] if f"{name}/{ft}" in npz.files else None
                                     for name in HELD_OUT_FIELDS)) for ft in fts}
    return held, identity


def rung_decision(rung: ladder.Rung, d0: dict, d25: dict) -> dict:
    return ladder.shift_decision(d0 if rung.phase == 1 else d25, rung.delta)


def parse_blend(value: str) -> tuple[str, float]:
    name, _, raw = value.partition("=")
    try:
        target = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected FILETYPE=RECALL") from exc
    if not name or not .1 < target < .95:
        raise argparse.ArgumentTypeError("expected a filetype and a recall between 0.1 and 0.95")
    return name, target


def fit_recall_blends(table: dict, policies: dict, held: dict[str, ladder.HeldOut],
                      weights: dict[str, float], targets: dict[str, float], folds: int,
                      max_rate: float, *, costs_at_90: dict[str, dict] | None = None) -> dict[str, dict]:
    """Align the dev scores to the cached out-of-fold rows, preserving the ordinary policy as fallback."""
    routes = list(table["route_names"])
    buckets = table["sha_bucket"]
    dev = np.flatnonzero((buckets >= data.TEST_BUCKET_MAX) & (buckets < data.DEV_BUCKET_MAX))
    dev_types = table["file_types"][dev]
    fitted = {}
    for ft, target in targets.items():
        entry = policies["routes"].get(f"filetypes/{ft}", {})
        names = entry.get("models", [])
        if ft not in held or len(names) != 3 or len(set(names)) != 3 or not all(name in routes for name in names):
            continue
        h = held[ft]
        idx = dev[dev_types == ft]
        if h.row_ids is None or len(idx) != len(h.row_ids):
            raise ValueError(f"{ft}: expected the complete dev roster for recall blending")
        idx = idx[np.argsort(table["row_ids"][idx])]
        pos = np.searchsorted(table["row_ids"][idx], h.row_ids)
        if (np.any(pos >= len(idx)) or len(np.unique(pos)) != len(idx)
                or not np.array_equal(table["row_ids"][idx[pos]], h.row_ids)):
            raise ValueError(f"{ft}: held-out row IDs differ from dev")
        idx = idx[pos]
        if not np.array_equal(table["labels"][idx], h.labels):
            raise ValueError(f"{ft}: held-out labels differ from dev")
        scores = {name: policy.table_logits(table)[routes.index(name), idx] for name in names}
        if costs_at_90 is not None and weights.get(ft, 0.) > 0.:
            fp = recall_blend.minimum_fp(scores, h.labels, .90)
            if fp is not None:
                costs_at_90[ft] = {"fp": fp, "benign": h.benign,
                                   "per_100M": fp * weights[ft] * ladder.PER / h.benign}
        result = recall_blend.cross_fit(scores, h, (buckets[idx] - data.TEST_BUCKET_MAX) % folds,
                                       folds, weights.get(ft, 0.), target=target, max_rate=max_rate)
        if result is not None:
            held[ft], base = result
            if base:
                fitted[ft] = base
    return fitted


def apply(policies: dict, config: dict, rungs: list[ladder.Rung], upper: dict[str, float] | None = None,
          offsets: dict[str, float] | None = None, blends: dict | None = None) -> None:
    """Write each rung into every filetype's grid and into the config's per-route fallback thresholds.

    ``upper`` is each route's largest reachable log-odds: a fallback cut shifted past it can never fire and
    is written as null, as calibration writes such a cut.
    """
    upper = upper or {}
    by_level = {r.level: r for r in rungs}
    for entry in policies["routes"].values():
        levels = entry.get("levels") or []
        d0, d25 = ladder.entry_decision(levels, 0), ladder.sweep_decision(levels, 25)
        offset = (offsets or {}).get(entry.get("filetype"), 0.0)
        if offset:
            d0, d25 = ladder.shift_decision(d0, -offset), ladder.shift_decision(d25, -offset)
        base = (blends or {}).get(entry.get("filetype"))
        if base:
            entry["ladder_base"] = base
            d0, d25 = base["l0"], base["sweep"]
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
    set_bases(policies)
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
    parser.add_argument("--save-held-out", type=Path, default=None,
                        help="also write the cross-fitted margins (with row ids and the bundle identity) here, "
                             "for scripts/triage_default_leverage.py; never read back by the ladder")
    parser.add_argument("--default-level", type=int, default=None,
                        help="override the recall-goal default with a reviewed grid level")
    parser.add_argument("--recall-goal", type=float, default=RECALL_GOAL)
    parser.add_argument("--recall-floor", type=float, default=RECALL_FLOOR)
    parser.add_argument("--trade-per-point", type=float, default=TRADE_PER_POINT,
                        help="fraction of false positives each recall point given up must remove")
    parser.add_argument("--collapse-points", type=float, default=COLLAPSE_POINTS,
                        help="recall (fraction) a stricter default step may cost any one filetype")
    parser.add_argument("--collapse-min-malware", type=int, default=COLLAPSE_MIN_MALWARE,
                        help="dev malware a filetype needs for the collapse guard to protect it")
    parser.add_argument("--filetype-offsets", action=argparse.BooleanOptionalAction, default=True,
                        help="one shrunk log-odds offset per filetype base, cross-fitted (default on; see "
                             "OFFSET_SHRINK); --no-filetype-offsets keeps the shared shift alone")
    parser.add_argument("--offset-fit-level", type=float, default=OFFSET_FIT_LEVEL)
    parser.add_argument("--offset-shrink", type=float, default=OFFSET_SHRINK)
    parser.add_argument("--offset-min-malware", type=int, default=OFFSET_MIN_MALWARE)
    parser.add_argument("--recall-blend", action="append", default=[], metavar="FILETYPE=RECALL", type=parse_blend,
                        help="cross-fit a recall-targeted blend for this filetype (repeatable)")
    parser.add_argument("--recall-comparison-dir", type=Path,
                        help="write a separate blend candidate here and keep the ordinary release policy")
    parser.add_argument("--blend-max-rate", type=float, default=220.,
                        help="maximum fit contribution per blended filetype per 100M")
    parser.add_argument("--offset-max-loss", type=float, default=OFFSET_MAX_LOSS,
                        help="recall (fraction) the offsets may cost any filetype with enough malware against the "
                             "shared shift at L500/L1000/L1500; negative turns the guard off")
    parser.add_argument("--held-out", type=Path, default=None,
                        help="cache of the cross-fitted margins: read when present, else written "
                             "(for reruns on the same bundle; never shared across bundles)")
    args = parser.parse_args()
    if not np.isfinite(args.blend_max_rate) or args.blend_max_rate < 0:
        parser.error("--blend-max-rate must be finite and nonnegative")
    targets = dict(args.recall_blend)
    if len(targets) != len(args.recall_blend):
        parser.error("duplicate --recall-blend filetype")
    root = args.azoth_root
    if args.recall_comparison_dir and args.recall_comparison_dir.resolve() == root.resolve():
        parser.error("the recall comparison must be outside the release bundle")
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
    identity = held_out_identity(root, args.score_table or root / "score_table.npz", args.folds)
    if args.held_out and args.held_out.exists():
        held, saved = load_held_out(args.held_out)
        if saved and "recall_blends" in saved:
            parser.error("--held-out expects the raw fold margins, before offsets and recall blends")
        print(f"held-out margins from {args.held_out}")
    else:
        held = cross_fit(table, config, args)
        if args.held_out:
            save_held_out(args.held_out, held, identity)
    scale = (args.folds - 1) / args.folds
    offsets, offset_report = {}, None
    if args.filetype_offsets:
        set_bases(policies)
        weights, _ = ladder.weights_for(held, mix)
        started = time.monotonic()
        held, offsets, per_fold = fit_filetype_offsets(
            held, row_folds(table, held, args.folds), args.folds, ladder.curve_bases(policies), weights,
            scale=scale, level=args.offset_fit_level, shrink=args.offset_shrink, min_malware=args.offset_min_malware,
            max_loss=args.offset_max_loss if args.offset_max_loss >= 0 else None, workers=args.parallelism)
        offset_report = {"fit_level": args.offset_fit_level, "shrink": args.offset_shrink,
                         "min_malware": args.offset_min_malware, "max_loss": args.offset_max_loss,
                         "guard_levels": list(OFFSET_GUARD_LEVELS),
                         "grid": [float(OFFSET_GRID[0]), float(OFFSET_GRID[-1]), 0.25], "offsets": offsets,
                         "per_fold": [{u: v for u, v in f.items() if v} for f in per_fold]}
        print(f"filetype offsets: {len(offsets)} filetypes moved, {time.monotonic() - started:.0f}s: "
              + ", ".join(f"{ft} {v:+.3f}" for ft, v in sorted(offsets.items(), key=lambda x: -abs(x[1]))[:12]))
    # Comparison is dev-only. Fit both choices against the same fold decisions.
    # A comparison never changes the primary policy or the cache consumed by triage.
    if targets and args.recall_comparison_dir:
        comparison = args.recall_comparison_dir
        comparison.mkdir(parents=True, exist_ok=True)
        print(f"recall comparison in {comparison}")
        write_ladder(args, comparison, json.loads((root / "route_policies.base.json").read_text()),
                     json.loads((root / "config.base.json").read_text()), table, held.copy(), mix,
                     offset_report, targets)
        targets = {}
        print(f"release ladder in {root}")
    write_ladder(args, root, policies, config, table, held, mix, offset_report, targets, identity)
    return 0


def write_ladder(args, root, policies, config, table, held, mix, offset_report, targets, identity=None):
    """Freeze a ladder. Only the release ladder owns the downstream margin cache."""
    grid = [int(item["level"]) for item in config["levels"]]
    scale = (args.folds - 1) / args.folds
    offsets = (offset_report or {}).get("offsets", {})
    blends, blend_report = {}, None
    if targets:
        weights, _ = ladder.weights_for(held, mix)
        costs_at_90 = {}
        blends = fit_recall_blends(table, policies, held, weights, targets, args.folds, args.blend_max_rate,
                                   costs_at_90=costs_at_90)
        print(f"recall blends fitted on dev: {sorted(blends)}")
        blend_report = {"targets": targets, "fitted": sorted(blends), "max_rate": args.blend_max_rate,
                        "margin_scale": recall_blend.MARGIN_SCALE, "sweep_shift": recall_blend.SWEEP_SHIFT}
    if identity is not None and args.save_held_out:
        if blend_report:
            identity = {**identity, "recall_blends": blend_report, "filetype_offsets": offset_report}
        save_held_out(args.save_held_out, held, identity)
    rungs, curve = ladder.choose_ladder(held, mix, grid, scale=scale,
                                       a_last=recall_blend.ENTRY_FLOOR if blends else 0.)
    curve_block = level_curve(policies, config, curve)
    offset_bases(policies, offsets)
    by_filetype = filetype_recalls(held, rungs, curve.a_last)
    choice = choose_default(rungs, args.recall_goal, args.recall_floor, args.trade_per_point,
                            args.default_level, by_filetype, args.collapse_points, args.collapse_min_malware)
    default = choice["level"]
    recall_at_default = {
        ft: {"recall": by_filetype[default][ft][0], "malware": by_filetype[default][ft][1]}
        for ft in targets if ft in by_filetype[default]
    }
    if recall_at_default:
        print(f"cross-fitted dev recall at L{default}: " + ", ".join(
            f"{ft} {m['recall']:.1%}" for ft, m in recall_at_default.items()))

    upper = {}
    for route in {r for item in config["levels"] for r in (item.get(SEVERITY) or {}).get("thresholds") or {}}:
        try:
            bounds = model_bounds.logit_bounds(args.azoth_root / route)
        except (ValueError, OSError):
            bounds = None
        if bounds is not None:
            upper[route] = float(bounds[1])
    apply(policies, config, rungs, upper, offsets, blends)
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
        "filetype_offsets": offset_report,
    }
    if blend_report:
        report.update(recall_blends=blend_report, recall_at_default=recall_at_default)
        # Report separately from the policy and cache identity. No operating point uses this estimate.
        missing = sorted(targets.keys() - costs_at_90.keys())
        total = None if missing else sum(row["per_100M"] for row in costs_at_90.values())
        report["dev_grid_minimum_at_90"] = {"by_filetype": costs_at_90, "missing": missing,
                                           "total_per_100M": total}
        if total is not None:
            print(f"Optimistic dev estimate for 90% recall on the requested types alone "
                  f"is {total:.1f} false positives per 100M before cross-fitting")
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
              f"-{100 * s['fp_cut']:.0f}% ({per}) {'take' if s['pays'] else 'stop'}"
              + (f" (collapses {', '.join(c['filetype'] for c in s['collapses'])})" if s.get("collapses") else ""))
    print(f"{'level':>7} {'phase':>5} {'shift':>7} {'fit/100M':>9} {'raw/100M':>9} {'events':>6} {'recall':>7}  basis")
    for r in rungs:
        print(f"L{r.level:<6} {r.phase:>5} {r.delta:>+7.2f} {r.rate:>9.1f} {r.raw_rate:>9.1f} {r.events:>6} "
              f"{100 * r.recall:>6.1f}%  {r.basis}")


if __name__ == "__main__":
    raise SystemExit(main())
