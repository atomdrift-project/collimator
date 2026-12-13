"""Honest severity levels: a smooth population-rate curve along one ladder path (LEVEL_PLAN.md).

A level ``L > 0`` targets ``L`` false positives per 100 million benign files across the file population.
Policy search fits two policy families per filetype on dev: the L0 entry and the L0..L25 sweep of
``route_policies.json``. The ladder is one path through them, strict to loose:

  phase 1: the L0 entry with every cut shifted by ``a`` in log-odds, ``a`` falling to ``a_last``;
  phase 2: that decision OR the sweep shifted by ``b``, ``b`` falling from ``A_MAX`` to ``B_MIN``.

``path_coordinate`` lays both phases on one axis ``t``: a file's ``t`` is the largest shift at
which it is still flagged, so a level is one cut on ``t``. ``fit_curve`` estimates the population rate along
``t`` from dev rows held out of the policy fit (cross-fitting by sha bucket), weighted by each filetype's
share of the population: a smooth monotone fit where at least ``TAIL_EVENTS`` held-out events support it,
and a generalized Pareto tail (shape floored at 0, never lighter than exponential) at the strict end. The
curve is strictly decreasing, so every real level maps to its own point; a bundle stores it as knots.

Pure functions only: the pipeline step is ``scripts/azoth_level_ladder.py``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

PER = 100_000_000  # a level is a count of false positives per this many benign files (user, 2026-12-07)
A_MAX = 8.0
B_MIN = -9.0
MIN_BENIGN = 1_000  # filetypes with fewer held-out benign files are not weighted (reported as uncovered)
L0_TARGET_RATE = 0.5  # false positives per PER at the zero wire marker
PRESET_LEVELS: tuple[int, ...] = tuple(range(10))
PRESET_DEFAULT_LEVEL = 5
# The FPRs every release documents and evaluates on test, beside its presets' own: round numbers (the ones
# users pick), the same in every release so bundles compare row for row (LEVELS.md, the publish gate). Sparse
# where test sees almost no false positives, dense from 1,000 to 7,500 where recall climbs fastest. 0 and 1 are
# the special ends, 25 the legacy fallback, 32,767 the wire maximum.
REFERENCE_FPRS: tuple[int, ...] = (
    0, 1, 10, 25, 50, 100,
    150, 200, 250, 300, 400, 500, 750,
    1000, 1500, 2000, 2500, 3000, 4000, 5000, 6000, 7500,
    10000, 15000, 20000, 25000, 32767,
)


def logit(p) -> np.ndarray:
    from collimator.logodds import logit as _logit  # noqa: PLC0415

    return _logit(p)


def expit(z: float) -> float:
    return float(np.exp(-np.logaddexp(0.0, -z)))


def shift(threshold: float | None, delta: float) -> float | None:
    """A log-odds cut moved by ``delta``; a cut that never fires (None) stays."""
    return None if threshold is None else float(threshold) + delta


def shift_decision(decision: Mapping, delta: float) -> dict:
    """A copy of a policy decision with every cut shifted: thresholds, blend threshold, conjunctions."""
    out = copy.deepcopy(dict(decision))
    if out.get("thresholds"):
        out["thresholds"] = {route: shift(t, delta) for route, t in out["thresholds"].items()}
    if out.get("blend"):
        out["blend"]["threshold"] = shift(out["blend"]["threshold"], delta)
    if out.get("conjunctions"):
        out["conjunctions"] = [{route: shift(t, delta) for route, t in group.items()}
                               for group in out["conjunctions"]]
    return out


def logit_margin(scores: Mapping[str, np.ndarray], decision: Mapping, size: int) -> np.ndarray:
    """``policy.margin``: the decision shifted by ``delta`` in log-odds fires iff the margin is >= delta."""
    from collimator.policy import margin  # noqa: PLC0415 - policy imports scipy

    return margin(dict(scores), dict(decision), size)


def entry_decision(levels: Iterable[Mapping], level: int, severity: str = "hostile") -> dict:
    """The decision a level's own entry holds (not the sweep), {} when the grid lacks the level."""
    for item in levels:
        if int(item["level"]) == level:
            entry = item.get(severity) or {}
            return dict(entry.get("best", entry) or {})
    return {}



def sweep_decision(levels: Iterable[Mapping], level: int = 25, severity: str = "hostile") -> dict:
    """One decision equal to Scan's sweep of the entries at or below ``level``: the phase-2 family.

    OR-threshold entries merge exactly (lowest cut per route). A learned blend cannot be flattened into OR
    thresholds, so a grid whose sweep holds one is represented by its other entries; conjunctions are kept
    as a list (their union is the concatenation).
    """
    plain, conjunctions = [], []
    for item in levels:
        if int(item["level"]) > level:
            continue
        entry = item.get(severity) or {}
        decision = entry.get("best", entry) or {}
        if decision.get("blend"):
            continue
        conjunctions += [dict(group) for group in decision.get("conjunctions") or []]
        plain.append({"thresholds": decision.get("thresholds") or {}})
    from collimator.policy import union_threshold_rules  # noqa: PLC0415 - policy imports scipy

    merged = union_threshold_rules(*plain) if plain else {"thresholds": {}}
    if conjunctions:
        merged["conjunctions"] = conjunctions
    merged["policy"] = f"ladder_sweep_L0_L{level}"
    return merged

@dataclass
class HeldOut:
    """Held-out dev rows of one filetype: labels and both families' logit margins."""

    labels: np.ndarray
    m0: np.ndarray  # margin against the L0 entry
    m25: np.ndarray  # margin against the L0..L25 sweep (sweep_decision)
    row_ids: np.ndarray | None = None  # score-table row ids, for triage (scripts/triage_default_leverage.py)

    @property
    def benign(self) -> int:
        return int((self.labels == 0).sum())

    @property
    def malware(self) -> int:
        return int((self.labels == 1).sum())


def weights_for(held: Mapping[str, HeldOut], mix: Mapping[str, float]) -> tuple[dict[str, float], float]:
    """Population weight of each filetype measurable on dev, and the population share they cover."""
    total = sum(mix.values())
    usable = {ft: float(mix[ft]) for ft, h in held.items() if ft in mix and h.benign >= MIN_BENIGN}
    covered = sum(usable.values())
    if not covered:
        raise ValueError("no filetype is both in the population mix and measurable on dev")
    return {ft: n / covered for ft, n in usable.items()}, covered / total if total else 0.0


@dataclass
class Rung:
    level: int
    phase: int
    delta: float  # the family's shift: a in phase 1, b in phase 2
    rate: float  # fitted FPs per PER at this level's point
    events: int  # held-out benign hits at the point, in weighted filetypes
    recall: float
    basis: str  # "measured" (the smooth fit over >= TAIL_EVENTS events) or "tail" (the Pareto tail fit)
    t: float = 0.0  # the point on the path coordinate
    raw_rate: float = float("nan")  # the unsmoothed held-out estimate at the point

    @property
    def target_rate(self) -> float:
        return L0_TARGET_RATE if self.level == 0 else float(self.level)


# --- Continuous levels: one path coordinate, one smooth curve (LEVEL_PLAN.md, continuous levels) -------------

TAIL_EVENTS = 40  # the Pareto tail takes over above the point with this many held-out benign events
KNOTS_PER_DECADE = 50  # curve knots: every 0.02 in log10(level)
MIN_LEVEL = 1.0  # the serialized knots start at L1; L0 has its own cut
WIRE_MAX_LEVEL = 32767.0  # Postgres smallint / wire max FPR marker; knots stop here
CURVE_SCHEMA = "azoth.level_curve.v1"  # config.json level_curve; Scan's model/curve.rs reads this schema
# Feature spec version a curve bundle ships with: Scan refuses specs newer than it knows, so older Scans never
# load a bundle they cannot decide on. Stamped at runtime staging (the spec itself is a cache key).
CURVE_SPEC_VERSION = 28
SPEC_STAMP_FILE = "spec_stamp.json"
_SPEC_VERSION_TOKEN = re.compile(rb'^(\s*"version"\s*:\s*)(\d+)', re.MULTILINE)


def stamp_spec_version(raw: bytes, version: int) -> bytes:
    """The spec's bytes with only its top-level ``version`` digits replaced.

    Byte-level, so the calibrated spec is recoverable exactly (``unstamp_spec_version``) and its recorded
    sha256 still verifies. Refuses unless the result parses to the same spec with the new version.
    """
    stamped = _SPEC_VERSION_TOKEN.sub(lambda m: m.group(1) + str(version).encode(), raw, count=1)
    before, after = json.loads(raw), json.loads(stamped)
    if after != {**before, "version": version}:
        raise ValueError("feature_spec.json: cannot change only its top-level version")
    return stamped


def unstamp_spec_version(raw: bytes, stamp: Mapping) -> bytes:
    """The calibrated spec's bytes from a stamped one; ValueError unless they hash to the stamp's record."""
    original = stamp_spec_version(raw, int(stamp["from"]))
    if hashlib.sha256(original).hexdigest() != stamp.get("calibrated_spec_revision"):
        raise ValueError(f"feature_spec.json differs from its calibrated spec beyond the {SPEC_STAMP_FILE} version")
    return original


def calibrated_spec_revision(route_dir: Path) -> str:
    """sha256 of the spec a route was calibrated with: its spec, or the spec before a curve-bundle stamp."""
    raw = (route_dir / "feature_spec.json").read_bytes()
    stamp_path = route_dir / SPEC_STAMP_FILE
    if stamp_path.is_file():
        raw = unstamp_spec_version(raw, json.loads(stamp_path.read_text()))
    return hashlib.sha256(raw).hexdigest()
DECISION_KEYS = ("thresholds", "conjunctions", "blend")


def decision_only(decision: Mapping) -> dict:
    """The fields a decision is evaluated with, without the policy search's metrics."""
    return {key: copy.deepcopy(decision[key]) for key in DECISION_KEYS if decision.get(key)}


def level_of(t, l0_t: float, knots) -> np.ndarray:
    """Each path coordinate's level: the bundle contract Scan implements (``LevelCurve::level_of``).

    ``knots`` are ``(level, t)`` pairs, levels ascending and ``t`` strictly descending. A file flagged at
    L is one with ``t >= t(L)``, so its level is the smallest L that flags it: 0 at or past ``l0_t``, 1 at
    or past the first knot, ``log10 L`` linear in ``t`` between knots, and NaN (flagged at no level) past
    the last knot.
    """
    t = np.asarray(t, dtype=np.float64)
    levels = np.log10(np.asarray([k[0] for k in knots], dtype=np.float64))
    knot_t = np.asarray([k[1] for k in knots], dtype=np.float64)
    out = 10.0 ** np.interp(-t, -knot_t, levels)
    out = np.where(t < knot_t[-1], np.nan, out)
    out = np.where(np.isnan(t), np.nan, out)
    return np.where(t >= l0_t, 0.0, out)


def t_of(level: float, l0_t: float, knots) -> float:
    """The path coordinate a level flags from, interpolated on the same knots (inverse of ``level_of``)."""
    if level <= 0:
        return float(l0_t)
    levels = np.log10(np.asarray([k[0] for k in knots], dtype=np.float64))
    knot_t = np.asarray([k[1] for k in knots], dtype=np.float64)
    return float(np.interp(math.log10(max(level, MIN_LEVEL)), levels, knot_t))


def wire_levels(real_levels: np.ndarray) -> np.ndarray:
    """Scan's ceil marker within 0..WIRE_MAX_LEVEL, with NaN meaning never fires."""
    ceiled = np.ceil(real_levels)
    return np.where(ceiled > WIRE_MAX_LEVEL, np.nan, np.maximum(ceiled, 0.0))


def bundle_max_fpr(config: Mapping) -> int:
    """Largest calibrated FPR marker supported by ``config`` (at most ``WIRE_MAX_LEVEL``)."""
    cap = int(WIRE_MAX_LEVEL)
    knots = (config.get("level_curve") or {}).get("knots") or ()
    if knots:
        hi = float(knots[-1][0])
        if math.isfinite(hi) and hi >= 0:
            return min(cap, int(math.floor(hi + 1e-9)))
    levels = [int(item["level"]) for item in (config.get("levels") or ()) if "level" in item]
    if levels:
        return min(cap, max(0, max(levels)))
    return cap


def resolve_preset_fpr(level: int, default_fpr: int, max_fpr: int = int(WIRE_MAX_LEVEL)) -> int:
    """Resolve a gzip-style preset ``level`` (0..9) to an exact FPR budget per 100M benign files.

    Matches LEVEL_PLAN_CLI.md (2x halving/doubling around L5 = default_fpr):
      - L5 selects ``default_fpr``; each step up doubles (``default_fpr << (level - 5)``),
        each step down halves with half-up integer rounding
        ``(default_fpr + (1 << (4 - level))) >> (5 - level)``, floored at 1 whenever
        ``default_fpr > 0`` so rounding never selects FPR 0, and capped at ``max_fpr``.
      - When ``default_fpr == 0``, all presets resolve to 0.
    """
    if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 9:
        raise ValueError(f"preset level must be an integer 0..9, got {level!r}")
    if isinstance(default_fpr, bool) or not isinstance(default_fpr, int) or default_fpr < 0:
        raise ValueError(f"default_fpr must be a non-negative integer, got {default_fpr!r}")
    if isinstance(max_fpr, bool) or not isinstance(max_fpr, int) or max_fpr < 0:
        raise ValueError(f"max_fpr must be a non-negative integer, got {max_fpr!r}")
    if default_fpr == 0:
        return 0
    if level >= 5:
        return min(max_fpr, default_fpr << (level - 5))
    shift = 5 - level
    return min(max_fpr, max(1, (default_fpr + (1 << (shift - 1))) >> shift))


# Scan's policy lookup tries exact and compression-stripped keys before
# consulting filefacts for the archive container of these specialty types.
# Keep the non-identity mappings in sync with filefacts/src/fileid/file_type.rs.
_CONTAINERS = {
    **dict.fromkeys("jar go_module crx xpi whl apk_android composer conda egg nupkg ipa vsix odf".split(), "zip"),
    **dict.fromkeys("gem apk_alpine npm crate hex pub cran cpan hackage pkg_freebsd pkg_arch python_sdist oci_image xbps gentoo_binpkg".split(), "tar"),
    "deb": "ar",
    "iso": "iso9660",
    "pkg_macos": "xar",
    **dict.fromkeys("tar.gz tar.bz2 tar.xz tar.zst".split(), "tar"),
}


def curve_bases(policies: dict) -> dict:
    """The bases Scan loads, excluding filetypes without a usable hostile grid."""
    bases = {}
    for key, route in policies.get("routes", {}).items():
        filetype = route.get("filetype") or key.removeprefix("filetypes/")
        decisions = [(entry.get("hostile") or {}).get("best") or {} for entry in route.get("levels", [])]
        if not any(d.get("blend") or d.get("conjunctions") or any(
            cut is not None for cut in (d.get("thresholds") or {}).values()
        ) for d in decisions):
            continue
        if route.get("ladder_base") is None:
            raise ValueError(f"{filetype}: usable grid has no ladder_base")
        bases[filetype] = route["ladder_base"]
    return bases


def curve_base_key(bases: dict, filetype: str) -> str | None:
    """The filetype whose base decisions ``filetype`` uses: itself, its normalized name or its container."""
    from collimator.data import normalize_archive_filetype

    normalized = normalize_archive_filetype(filetype)
    for key in (filetype, normalized, _CONTAINERS.get(filetype.strip())):
        if key in bases:
            return key
    return None


def curve_base_for(bases: dict, filetype: str) -> dict | None:
    key = curve_base_key(bases, filetype)
    return None if key is None else bases[key]


def curve_identity(config: dict, policies: dict) -> str:
    """Identify the served calibration, independent of report formatting or search candidates."""
    contract = {"curve": config["level_curve"], "bases": curve_bases(policies),
                "default_fpr": config["default_severity_level"]}
    return hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def row_levels(table: dict, config: dict, policies: dict, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Each row's path coordinate and real level (NaN: flagged at no level)."""
    from collimator import policy

    curve = config["level_curve"]
    bases = curve_bases(policies)
    routes = [str(r) for r in table["route_names"]]
    logits = policy.table_logits(table)
    t = np.full(len(rows), -np.inf)
    fts = table["file_types"][rows]
    for ft in np.unique(fts):
        pick = np.flatnonzero(fts == ft)
        idx = rows[pick]
        scores = {name: logits[j, idx] for j, name in enumerate(routes)}
        base = curve_base_for(bases, str(ft))
        if base is not None:
            l0, sweep = base["l0"], base["sweep"]
        else:
            cut = curve["fallback"]
            l0 = {"thresholds": {name: cut["l0"] for name in scores}} if cut["l0"] is not None else {}
            sweep = {"thresholds": {name: cut["sweep"] for name in scores}} if cut["sweep"] is not None else {}
        m0 = policy.margin(scores, l0, len(idx))
        m25 = policy.margin(scores, sweep, len(idx))
        t[pick] = path_coordinate(m0, m25, curve["a_last"], a_max=curve["a_max"])
    return t, level_of(t, curve["l0_t"], curve["knots"])


def path_coordinate(m0: np.ndarray, m25: np.ndarray, a_last: float, *, a_max: float = A_MAX) -> np.ndarray:
    """Each file's position on the ladder path: the largest shift at which it is still flagged.

    Phase 1 is the L0 family shifted by ``a``: a file is flagged while ``a <= m0``, so ``t = m0`` when
    ``m0 >= a_last``. Phase 2 is that decision OR the L0..L25 sweep shifted by ``b``, ``b`` falling from
    ``A_MAX``; it is laid out below phase 1 as ``t = a_last - (A_MAX - b)``, so a file flagged by the sweep
    from ``b = m25`` on sits at ``a_last - (A_MAX - min(m25, A_MAX))``. ``t`` is monotone along the path: a
    level is one cut on it, and Scan computes the same coordinate.
    """
    m0 = np.asarray(m0, dtype=np.float64)
    m25 = np.asarray(m25, dtype=np.float64)
    phase2 = a_last - (a_max - np.minimum(m25, a_max))
    return np.where(m0 >= a_last, m0, phase2)


def phase_delta(t: float, a_last: float) -> tuple[int, float]:
    """The (phase, family shift) of a path coordinate."""
    return (1, float(t)) if t >= a_last else (2, float(t - a_last + A_MAX))


@dataclass
class Tail:
    """The strict end: rate(t) = rate_u * survival of a generalized Pareto with shape >= 0, beyond ``u``."""

    u: float
    rate_u: float
    scale: float
    shape: float
    shape_unconstrained: float
    events: int

    def rate(self, t: np.ndarray) -> np.ndarray:
        e = np.maximum(np.asarray(t, dtype=np.float64) - self.u, 0.0)
        if self.shape < 1e-9:
            return self.rate_u * np.exp(-e / self.scale)
        return self.rate_u * (1.0 + self.shape * e / self.scale) ** (-1.0 / self.shape)

    def t_at(self, rate: float) -> float:
        ratio = self.rate_u / rate
        if self.shape < 1e-9:
            return self.u + self.scale * math.log(ratio)
        return self.u + self.scale / self.shape * (ratio ** self.shape - 1.0)


def _fit_tail(excess: np.ndarray, weights: np.ndarray) -> tuple[float, float, float]:
    """Weighted maximum likelihood of a generalized Pareto: (scale, shape >= 0, unconstrained shape)."""
    from scipy import optimize  # noqa: PLC0415

    excess = np.maximum(excess, 0.0)
    w = weights / weights.sum()

    def nll(params, floor):
        shape, log_scale = params
        shape = max(shape, floor)
        scale = math.exp(log_scale)
        if abs(shape) < 1e-9:  # the exponential limit; a negative shape keeps its own (bounded) likelihood
            return -float(np.sum(w * (-log_scale - excess / scale)))
        z = 1.0 + shape * excess / scale
        if np.any(z <= 0):
            return 1e18
        return -float(np.sum(w * (-log_scale - (1.0 / shape + 1.0) * np.log(z))))

    start = [0.1, math.log(max(float(np.sum(w * excess)), 1e-6))]
    free = optimize.minimize(nll, start, args=(-0.9,), method="Nelder-Mead",
                             options={"xatol": 1e-6, "fatol": 1e-10, "maxiter": 4000})
    floored = optimize.minimize(nll, [max(free.x[0], 0.0), free.x[1]], args=(0.0,), method="Nelder-Mead",
                                options={"xatol": 1e-6, "fatol": 1e-10, "maxiter": 4000})
    return math.exp(floored.x[1]), max(float(floored.x[0]), 0.0), float(free.x[0])


@dataclass
class Curve:
    """Fitted population rate along the path coordinate, and the knots a bundle stores."""

    a_last: float
    tail: Tail
    measured_t: np.ndarray  # descending t of the smoothed measured section
    measured_rate: np.ndarray  # matching ascending rates
    benign_t: np.ndarray  # held-out benign t, descending, weighted filetypes
    benign_rate: np.ndarray  # cumulative weighted rate at each benign_t
    malware_t: np.ndarray  # held-out malware t, ascending, all filetypes
    coverage: float = 0.0
    weights: dict = field(default_factory=dict)
    # Benign files no finite cut excludes (a score of exactly 1, an infinite log-odds): they add this rate
    # at every level and are left out of the fit. Float32 probability tables produce them; logits do not.
    saturated_rate: float = 0.0
    saturated_events: int = 0

    def rate(self, t: float) -> float:
        """Fitted rate (per PER) of the path point ``t``: the tail beyond ``u``, the smooth fit below."""
        if t >= self.tail.u:
            return float(self.tail.rate(t))
        if t <= self.measured_t[-1]:
            return float(self.measured_rate[-1])
        return float(np.exp(np.interp(-t, -self.measured_t, np.log(self.measured_rate))))

    def t_at(self, level: float) -> float:
        """The path point whose fitted rate is ``level`` per PER (clamped to the measured loose end)."""
        if level <= self.tail.rate_u:
            return self.tail.t_at(level)
        if level >= self.measured_rate[-1]:
            return float(self.measured_t[-1])
        return float(np.interp(math.log(level), np.log(self.measured_rate), self.measured_t))

    @property
    def l0_t(self) -> float:
        """The cut encoded by the zero marker, at half the L1 target rate."""
        return self.t_at(L0_TARGET_RATE)

    def raw(self, t: float) -> tuple[float, int]:
        """The unsmoothed held-out estimate at ``t``: (rate, events)."""
        k = int(np.searchsorted(-self.benign_t, -t, side="right"))
        return (float(self.benign_rate[k - 1]) if k else 0.0), k

    def recall(self, t: float) -> float:
        n = len(self.malware_t)
        return float(n - np.searchsorted(self.malware_t, t, side="left")) / n if n else float("nan")

    @property
    def max_level(self) -> float:
        return float(self.measured_rate[-1])

    def knots(self) -> list[tuple[float, float]]:
        """(level, t) from L1 to the loosest measured level (at most WIRE_MAX_LEVEL), every
        1/KNOTS_PER_DECADE decade.

        Interpolating t linearly in log10(level) between knots is monotone, so any real level maps to one
        point and neighbouring levels never coincide.
        """
        lo, hi = math.log10(MIN_LEVEL), math.log10(min(self.max_level, WIRE_MAX_LEVEL))
        count = max(2, math.ceil((hi - lo) * KNOTS_PER_DECADE) + 1)
        levels = 10.0 ** np.linspace(lo, hi, count)
        return [(float(level), self.t_at(float(level))) for level in levels]


def _smooth_measured(t_desc: np.ndarray, rate_asc: np.ndarray, start: int) -> tuple[np.ndarray, np.ndarray]:
    """A continuous, strictly decreasing rate curve through the held-out staircase from ``start`` on.

    Each step of the staircase (a run of benign files at one t) is represented by its midpoint in log-rate,
    which turns the staircase into a piecewise-linear curve in (t, log rate) without the flat runs that made
    neighbouring levels coincide.
    """
    t_u, first = np.unique(-t_desc[start:], return_index=True)
    t_u = -t_u
    # The rate just past each distinct t (the cumulative rate including every file at that t).
    last = np.r_[first[1:], len(t_desc) - start] - 1
    after = rate_asc[start:][last]
    before = np.r_[rate_asc[start - 1] if start else after[0] / 2, after[:-1]]
    mid = np.sqrt(before * after)
    return t_u, mid


def fit_curve(held: Mapping[str, HeldOut], mix: Mapping[str, float], *, scale: float,
              a_last: float = 0.0) -> Curve:
    """The smooth rate curve along the path coordinate (population-weighted, cross-fitted held-out rows)."""
    weights, coverage = weights_for(held, mix)
    ben_t, ben_w, mal_t = [], [], []
    for ft, h in held.items():
        t = path_coordinate(h.m0, h.m25, a_last)
        finite = ~np.isnan(t) & ~np.isneginf(t)  # +inf stays: flagged at every shift
        mal_t.append(t[(h.labels == 1) & finite])
        if ft in weights:
            b = t[(h.labels == 0) & finite]
            ben_t.append(b)
            ben_w.append(np.full(b.size, weights[ft] * scale / h.benign * PER))
    bt, bw = np.concatenate(ben_t), np.concatenate(ben_w)
    saturated = np.isposinf(bt)
    saturated_rate, saturated_events = float(bw[saturated].sum()), int(saturated.sum())
    bt, bw = bt[~saturated], bw[~saturated]
    order = np.argsort(-bt, kind="stable")
    bt, bw = bt[order], bw[order]
    rate = np.cumsum(bw)
    if bt.size <= TAIL_EVENTS:
        raise ValueError(f"only {bt.size} held-out benign events; the curve needs more than {TAIL_EVENTS}")
    u = float(bt[TAIL_EVENTS])
    above = bt > u
    shape_scale, shape, free = _fit_tail(bt[above] - u, bw[above])
    rate_u = float(rate[TAIL_EVENTS - 1]) if TAIL_EVENTS else float(rate[0])
    tail = Tail(u=u, rate_u=rate_u, scale=shape_scale, shape=shape, shape_unconstrained=free,
                events=int(above.sum()))
    m_t, m_rate = _smooth_measured(bt, rate, TAIL_EVENTS)
    # Join: the measured curve starts at the tail threshold with the tail's own rate there.
    keep = m_t < u
    m_t, m_rate = np.r_[u, m_t[keep]], np.r_[rate_u, np.maximum(m_rate[keep], rate_u * (1 + 1e-9))]
    m_rate = np.maximum.accumulate(m_rate)
    strictly = np.r_[True, np.diff(m_rate) > 0]
    m_t, m_rate = m_t[strictly], m_rate[strictly]
    return Curve(a_last=a_last, tail=tail, measured_t=m_t, measured_rate=m_rate, benign_t=bt,
                 benign_rate=rate, malware_t=np.sort(np.concatenate(mal_t)), coverage=coverage,
                 weights=weights, saturated_rate=saturated_rate, saturated_events=saturated_events)


def choose_ladder(held: Mapping[str, HeldOut], mix: Mapping[str, float], grid: Iterable[int], *,
                  scale: float, a_last: float = 0.0) -> tuple[list[Rung], Curve]:
    """One rung per grid level, read off the smooth curve. Returns the rungs (strict to loose) and the curve.

    Levels looser than the loosest measured point share it. L0 targets half the L1 rate.
    """
    curve = fit_curve(held, mix, scale=scale, a_last=a_last)
    knots = curve.knots()
    rungs = []
    for level in sorted(int(x) for x in grid):
        if level == 0:
            continue
        # Read off the knots, as Scan does, so each rung describes the shipped decision exactly.
        t = t_of(float(level), 0.0, knots)
        phase, delta = phase_delta(t, a_last)
        raw_rate, events = curve.raw(t)
        rungs.append(Rung(level, phase, delta, curve.rate(t), events, curve.recall(t),
                          "tail" if t > curve.tail.u else "measured", t, raw_rate))
    if 0 in {int(x) for x in grid}:
        t0 = curve.l0_t
        phase, delta = phase_delta(t0, a_last)
        raw_rate, events = curve.raw(t0)
        rungs.insert(0, Rung(0, phase, delta, curve.rate(t0), events, curve.recall(t0),
                            "tail" if t0 > curve.tail.u else "measured", t0, raw_rate))
    return rungs, curve
