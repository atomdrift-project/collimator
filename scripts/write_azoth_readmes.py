#!/usr/bin/env python3
"""Write concise README files for an Azoth model bundle."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

# scripts/ isn't on sys.path; reach src/ for `collimator.bundle`.
_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
# scripts/ also isn't a package; pull the CP helper from the calibrate script.
_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from collimator import bundle, data, ladder as ladder_mod, policy  # noqa: E402  — late import after sys.path patch
from collimator.thresholds import (  # noqa: E402
    DEFAULT_SEVERITY_LEVEL,
    _CHART_LEVELS_PER_100M,
)
from azoth_calibrate_ensemble import _clopper_pearson_fp_per_million_upper  # noqa: E402

# Full deploy grid of pool-adjusted operating points. Curves are sampled at
# every level so the SVG shows the same x-axis the deploy pipeline tunes.
RECALL_CURVE_LEVELS: tuple[int, ...] = tuple(_CHART_LEVELS_PER_100M)
# Default operating point — rendered as a vertical dashed gridline so the
# reader sees where the deploy threshold sits. Derived from the canonical
# constant so the chart marker moves with the deploy default.
DEFAULT_RECALL_LEVEL = DEFAULT_SEVERITY_LEVEL

# Pretty-printed labels for the default operating point. Used in headers,
# prose, and chart annotations so a future DEFAULT_SEVERITY_LEVEL flip
# updates every README mention with no further edits.
#   _DEFAULT_LEVEL_LABEL  →  "FPR4"
#   _DEFAULT_LEVEL_PHRASE →  "FPR4 (one FP plus an estimated additional 3 FP/100M)"
_DEFAULT_LEVEL_LABEL = f"FPR{DEFAULT_SEVERITY_LEVEL}"
_DEFAULT_LEVEL_PHRASE = (
    f"{_DEFAULT_LEVEL_LABEL} (one FP plus an estimated additional "
    f"{DEFAULT_SEVERITY_LEVEL - 1:g} FP/100M)"
    if DEFAULT_SEVERITY_LEVEL > 0 else "FPR0 (zero observed calibration FPs)"
)
_LEVEL_CONTRACT_NOTE = (
    "False-positive-rate levels use the [shared pool-adjusted FP allowance]"
    "(https://github.com/atomdrift-project/collimator/blob/main/LEVELS.md): "
    "FPR0 allows zero observed calibration FPs; FPR1 allows one; FPR25 adds an "
    "estimated 24 FP/100M beyond the initial FP."
)
# Full span of severity levels litmus can report, derived from the deploy
# grid so the README prose tracks the grid instead of hardcoding an
# endpoint (the grid runs from the strictest FPR0 to the loosest tail level).
_LEVEL_RANGE_LABEL = f"FPR{RECALL_CURVE_LEVELS[0]}..FPR{RECALL_CURVE_LEVELS[-1]}"


def _chart_levels() -> tuple[int, ...]:
    return tuple(sorted({*RECALL_CURVE_LEVELS, DEFAULT_RECALL_LEVEL}))

# Stroke colors for SVG recall curves. Kept in one place so per-filetype and
# top-level charts stay visually consistent.
_CURVE_COLORS: dict[str, str] = {
    "general": "#888",
    "specialist": "#3a7",
    "ensemble": "#06c",
    "corpus-weighted ensemble": "#06c",
    "filetypes/elf": "#e07b00",
}


def _pct(value: Any) -> str:
    if value is None:
        return "-"
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "-"
    if math.isnan(numeric):
        return "-"
    return f"{numeric * 100:.2f}%"


def _num(value: Any, digits: int = 6) -> str:
    if value is None:
        return "-"
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "-"
    if math.isnan(numeric):
        return "-"
    if abs(numeric) >= 1000:
        return f"{numeric:.1f}"
    return f"{numeric:.{digits}f}"


def _int(value: Any) -> str:
    return "-" if value is None else f"{int(value):,}"


def _short_hash(value: Any) -> str:
    if not value:
        return "-"
    return str(value)[:12]


def _render_recall_svg(
    curves: dict[str, list[tuple[int, float]]],
    title: str = "",
    levels: "tuple[int, ...] | None" = None,
    colors: "dict[str, str] | None" = None,
    dashed: "set[str] | None" = None,
    markers: "dict[int, str] | None" = None,
) -> str:
    """Render a self-contained SVG plotting one or more per-level recall
    curves over the deploy grid (L0..L1000).

    ``levels`` overrides the x-axis grid (default: the full deploy grid), so
    the same renderer can zoom into a sub-range such as L0-L50. ``colors``
    overrides the per-series palette and ``dashed`` names series drawn as
    dashed reference lines — both default to the README styling. ``markers``
    adds extra labelled vertical rules (e.g. the route's honest resolution
    floor, so a reader can see where measurement stops and extrapolation
    starts) alongside the standing deploy marker.

    ``curves`` maps name → ``[(level, recall), ...]`` tuples. Points whose
    recall is NaN are skipped (line breaks across the gap). A curve whose
    data is *all* NaN is dropped entirely — rendering a blank line would
    just add legend noise.

    The x-axis is positional (equal spacing across grid levels) and NOT
    log scale; the grid is already dense in the strict region by
    construction. The y-axis spans 0%..100% with horizontal gridlines at
    25/50/75/100%. A vertical dashed gridline marks the default operating
    point so the reader sees where deploy sits.

    Returns a self-contained SVG string with internal `<style>` so it
    renders consistently when embedded via ``<img src="*.svg">``. Codeberg
    sanitizes inline SVG out of markdown, so callers write this to a
    sibling file and reference it with an ``<img>`` tag.
    """
    # Drop all-NaN curves up front so legend ordering matches what we draw.
    plotted: dict[str, list[tuple[int, float]]] = {}
    for name, points in curves.items():
        usable = [
            (lvl, r) for lvl, r in points
            if isinstance(r, (int, float)) and not math.isnan(float(r))
        ]
        if usable:
            plotted[name] = usable
    if not plotted:
        return ""

    # Wide aspect (4:1) so 19 x-labels breathe. Caller embeds via <img> with
    # responsive width — height is fixed at ~300px which preserves this ratio
    # at typical content widths.
    width = 1200
    height = 320
    margin_left = 70
    margin_right = 28
    margin_top = 24
    margin_bottom = 60
    plot_w = width - margin_left - margin_right
    plot_h = height - margin_top - margin_bottom

    levels = list(levels if levels is not None else _chart_levels())
    n_levels = len(levels)
    palette = {**_CURVE_COLORS, **(colors or {})}
    dashed = dashed or set()
    # Equal positional spacing: each level sits at index i / (n-1) of the
    # plot width. Avoid zero-division for a single-level grid.
    def x_of(level: int) -> float:
        if n_levels <= 1:
            return margin_left + plot_w / 2.0
        idx = levels.index(level)
        return margin_left + (idx / (n_levels - 1)) * plot_w

    def y_of(recall: float) -> float:
        clamped = max(0.0, min(1.0, float(recall)))
        return margin_top + (1.0 - clamped) * plot_h

    parts: list[str] = []
    # Open SVG with intrinsic dimensions; consumers can override via the
    # <img> tag's width attribute.
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'preserveAspectRatio="xMidYMid meet" '
        f'role="img" aria-label="{_svg_escape(title) or "Recall by false-positive-rate level"}">'
    )
    # Internal stylesheet — keeps the SVG self-contained when served as an
    # image (no external CSS dependency) and lets us tune the look in one
    # place. font-family uses the system UI stack so the chart matches the
    # host page's typography on every platform.
    parts.append(
        '<style>'
        'svg { background: #fdfdfd; }'
        '.frame { fill: #fff; stroke: #d8dde3; stroke-width: 1; }'
        '.grid { stroke: #eef0f3; stroke-width: 1; }'
        '.tick { stroke: #b8bfc7; stroke-width: 1; }'
        '.axis-label { fill: #5f6b78; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; font-size: 12px; }'
        '.x-label { fill: #5f6b78; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; font-size: 11px; }'
        '.axis-title { fill: #2d3540; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; font-size: 12px; font-weight: 500; }'
        '.title { fill: #1a232e; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; font-size: 14px; font-weight: 600; }'
        '.deploy-marker { stroke: #aab2bd; stroke-width: 1; stroke-dasharray: 5,4; }'
        '.deploy-label { fill: #6b7480; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; font-size: 11px; font-style: italic; }'
        '.curve { fill: none; stroke-width: 2.25; stroke-linejoin: round; stroke-linecap: round; }'
        '.marker { stroke: #fff; stroke-width: 1; }'
        '.legend-text { fill: #2d3540; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; font-size: 12px; font-weight: 500; }'
        '</style>'
    )
    # Title at the top.
    if title:
        parts.append(
            f'<text class="title" x="{margin_left}" y="16">{_svg_escape(title)}</text>'
        )
    # Plot frame.
    parts.append(
        f'<rect class="frame" x="{margin_left}" y="{margin_top}" '
        f'width="{plot_w}" height="{plot_h}"/>'
    )
    # Horizontal gridlines at 25/50/75/100% with y-axis labels.
    for frac, label in ((0.0, "0%"), (0.25, "25%"), (0.5, "50%"),
                        (0.75, "75%"), (1.0, "100%")):
        y = margin_top + (1.0 - frac) * plot_h
        parts.append(
            f'<line class="grid" x1="{margin_left}" y1="{y:.1f}" '
            f'x2="{margin_left + plot_w}" y2="{y:.1f}"/>'
        )
        parts.append(
            f'<text class="axis-label" x="{margin_left - 10}" y="{y + 4:.1f}" '
            f'text-anchor="end">{label}</text>'
        )
    # Vertical dashed gridline at the default operating point + label.
    if DEFAULT_RECALL_LEVEL in levels:
        x_def = x_of(DEFAULT_RECALL_LEVEL)
        parts.append(
            f'<line class="deploy-marker" x1="{x_def:.1f}" y1="{margin_top}" '
            f'x2="{x_def:.1f}" y2="{margin_top + plot_h}"/>'
        )
        parts.append(
            f'<text class="deploy-label" x="{x_def + 4:.1f}" y="{margin_top + 12}" '
            f'text-anchor="start">reported {_DEFAULT_LEVEL_LABEL}</text>'
        )
    for mark_level, mark_label in (markers or {}).items():
        if mark_level not in levels:
            continue
        x_mark = x_of(mark_level)
        parts.append(
            f'<line class="deploy-marker" x1="{x_mark:.1f}" y1="{margin_top}" '
            f'x2="{x_mark:.1f}" y2="{margin_top + plot_h}"/>'
        )
        parts.append(
            f'<text class="deploy-label" x="{x_mark - 4:.1f}" y="{margin_top + 12}" '
            f'text-anchor="end">{_svg_escape(mark_label)}</text>'
        )
    # X-axis labels (every level). Tick marks below the axis baseline.
    for lvl in levels:
        x = x_of(lvl)
        parts.append(
            f'<line class="tick" x1="{x:.1f}" y1="{margin_top + plot_h}" '
            f'x2="{x:.1f}" y2="{margin_top + plot_h + 4}"/>'
        )
        parts.append(
            f'<text class="x-label" x="{x:.1f}" y="{margin_top + plot_h + 18}" '
            f'text-anchor="middle">{lvl}</text>'
        )
    # X-axis title.
    parts.append(
        f'<text class="axis-title" x="{margin_left + plot_w / 2:.1f}" '
        f'y="{height - 16}" text-anchor="middle">'
        f'False-positive-rate level (pool-adjusted)</text>'
    )
    # Curves.
    for name, points in plotted.items():
        color = palette.get(name, "#444")
        dash = ' stroke-dasharray="6,4"' if name in dashed else ""
        # Path: connect consecutive samples; NaNs already filtered.
        if len(points) > 1:
            d_parts: list[str] = []
            for i, (lvl, r) in enumerate(points):
                cmd = "M" if i == 0 else "L"
                d_parts.append(f"{cmd}{x_of(lvl):.1f},{y_of(r):.1f}")
            parts.append(
                f'<path class="curve" d="{" ".join(d_parts)}" stroke="{color}"{dash}/>'
            )
        # Markers — slightly larger with a thin white outline so they pop
        # against the line and against each other when curves cross.
        for lvl, r in points:
            parts.append(
                f'<circle class="marker" cx="{x_of(lvl):.1f}" cy="{y_of(r):.1f}" '
                f'r="3.5" fill="{color}"/>'
            )
    # Legend — horizontal strip across the top-right.
    legend_y = margin_top - 16 if title else margin_top + 12
    legend_x = margin_left + plot_w
    # Pre-compute text widths so the legend lays out right-to-left from the
    # plot's right edge without overlap. Approx 7px per char at 12px font is
    # a coarse but reliable estimate for our short labels.
    legend_items = list(plotted.keys())
    for name in reversed(legend_items):
        label = _svg_escape(name)
        color = palette.get(name, "#444")
        approx_w = 7 * len(name) + 28  # swatch line + circle + gap + text
        legend_x -= approx_w
        # Swatch: short line + filled circle to match the curve style.
        parts.append(
            f'<line x1="{legend_x:.1f}" y1="{legend_y + 4:.1f}" '
            f'x2="{legend_x + 18:.1f}" y2="{legend_y + 4:.1f}" '
            f'stroke="{color}" stroke-width="2.25" stroke-linecap="round"/>'
        )
        parts.append(
            f'<circle cx="{legend_x + 9:.1f}" cy="{legend_y + 4:.1f}" '
            f'r="3.5" fill="{color}" stroke="#fff" stroke-width="1"/>'
        )
        parts.append(
            f'<text class="legend-text" x="{legend_x + 24:.1f}" y="{legend_y + 8:.1f}">'
            f'{label}</text>'
        )
        legend_x -= 14  # gap between adjacent items
    parts.append("</svg>")
    return "".join(parts)


def _write_recall_chart(
    out_dir: Path,
    filename: str,
    curves: dict[str, list[tuple[int, float]]],
    title: str = "",
    alt_text: str = "",
    img_height: int = 300,
) -> str:
    """Render a recall curve to ``out_dir/filename`` and return a markdown
    snippet that embeds it via ``<img>``.

    Codeberg (and many other Gitea-based hosts) strip inline ``<svg>`` from
    rendered markdown for XSS reasons, so we emit a sibling ``.svg`` file
    and reference it. ``<img height="..." />`` is one of the few style hints
    the markdown sanitizer keeps intact.

    Returns "" when there's no chart to render (the renderer dropped every
    curve as all-NaN), so callers can use truthiness to decide whether to
    emit the surrounding section heading.
    """
    svg = _render_recall_svg(curves, title=title)
    if not svg:
        return ""
    out_path = out_dir / filename
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(svg, encoding="utf-8")
    alt = _svg_escape(alt_text or title or "Recall by false-positive-rate level")
    return f'<img src="{filename}" alt="{alt}" height="{img_height}" />'


def _svg_escape(text: str) -> str:
    """Minimal escape for text/attribute content inside SVG."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _extract_recall_curve(block: dict[str, Any] | None) -> list[tuple[int, float]]:
    """Pull a per-level (level, recall) list out of one route's metrics
    block. Missing levels yield NaN so the SVG renderer can decide whether
    to break the line. Returns one tuple per level in the deploy grid."""
    out: list[tuple[int, float]] = []
    src = block or {}
    for lvl in _chart_levels():
        raw = src.get(f"recall_at_{lvl}_per_100M")
        try:
            value = float(raw) if raw is not None else float("nan")
        except (TypeError, ValueError):
            value = float("nan")
        out.append((lvl, value))
    return out


def _corpus_weighted_ensemble_curve(
    metrics: dict[str, Any],
) -> list[tuple[int, float]]:
    """Per-level corpus-weighted average ensemble recall across all
    filetypes: for each level N,
        Σ_ft (ft.recall_at_N * ft.n_files) / Σ_ft ft.n_files
    where the denominator only counts filetypes that contributed a
    non-NaN recall at that level. That keeps slices whose strict-end
    GPD tail failed from poisoning the curve, while still weighting by
    corpus footprint so big filetypes (pe, elf) dominate the average.

    Excludes pure container wrappers (_HEADLINE_EXCLUDE) so the curve
    reflects classifier quality, not container-shape scoring."""
    out: list[tuple[int, float]] = []
    ft_dict = (metrics or {}).get("filetypes", {}) or {}
    for lvl in _chart_levels():
        numer = 0.0
        denom = 0.0
        for ft, entry in ft_dict.items():
            if ft in _HEADLINE_EXCLUDE:
                continue
            ens = (entry or {}).get("ensemble") or {}
            raw = ens.get(f"recall_at_{lvl}_per_100M")
            n_files = entry.get("n_files") or 0
            if raw is None or n_files <= 0:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isnan(value):
                continue
            numer += value * float(n_files)
            denom += float(n_files)
        out.append((lvl, numer / denom if denom > 0 else float("nan")))
    return out


# EMBER 2024 Table 5 reference values (Joyce et al., KDD'25).
# https://doi.org/10.1145/3711896.3737431
# Each entry is a single LightGBM classifier; we use them for apples-to-apples
# delta reporting in our model cards.  Their "All files" row maps to our
# `general` model's all-corpus score; their "<X> files → <X> files" row maps
# to our `filetypes/<X>` specialist evaluated on its own holdout.  Filetypes
# without a clean mapping (e.g. EMBER's APK has no direct route in our bundle)
# are omitted.
EMBER_2024 = {
    "all_files": {
        "general":    {"roc_auc": 0.9969, "pr_auc": 0.9971},
    },
    # PE: EMBER reports per-PE-subtype (Win32/Win64/.NET) plus an "All PE
    # files" aggregate.  Our `filetypes/pe` route covers all PE subtypes, so
    # we compare against the aggregate.
    "pe": {
        "general":    {"roc_auc": 0.9982, "pr_auc": 0.9983, "label": "All PE files (general)"},
        "specialist": {"roc_auc": 0.9982, "pr_auc": 0.9983, "label": "All PE files (specialist)"},
    },
    "elf": {
        "general":    {"roc_auc": 0.9887, "pr_auc": 0.9902, "label": "All files → ELF"},
        "specialist": {"roc_auc": 0.9933, "pr_auc": 0.9933, "label": "ELF specialist"},
    },
    "pdf": {
        "general":    {"roc_auc": 0.9878, "pr_auc": 0.9901, "label": "All files → PDF"},
        "specialist": {"roc_auc": 0.9912, "pr_auc": 0.9933, "label": "PDF specialist"},
    },
}


def _delta(ours: float | None, theirs: float | None) -> str:
    """Format `ours - theirs` with sign (+ / -) for direct comparison.

    6 decimals so saturated-curve deltas (e.g. +0.000018 PR AUC over
    EMBER) don't round to +0.0000 and read as "no improvement."
    """
    if ours is None or theirs is None:
        return "-"
    try:
        d = float(ours) - float(theirs)
    except (TypeError, ValueError):
        return "-"
    if math.isnan(d):
        return "-"
    sign = "+" if d >= 0 else ""
    return f"{sign}{d:.6f}"


def _ember_for(filetype: str, view: str) -> dict[str, float] | None:
    """Look up EMBER 2024 reference for a (filetype, view) pair.  view is one
    of {'general', 'specialist'}.  Returns None when no published value
    matches our route."""
    bucket = EMBER_2024.get(filetype)
    if not bucket:
        return None
    return bucket.get(view)


def _load_per_filetype_metrics(root: Path) -> dict[str, Any]:
    """Load the routed-ensemble metrics produced by compute_routed_metrics.py.
    Returns an empty dict (with empty 'filetypes') when the file is missing —
    the caller can still emit a README, just without the new tables."""
    path = root / "per_filetype_metrics.json"
    if not path.exists():
        return {"filetypes": {}, "filegroups": {}, "all_files": {}}
    with open(path) as f:
        return json.load(f)


def _warn_if_operating_level_unresolved(metrics: dict[str, Any]) -> None:
    """Flag stale per-filetype metrics that lack the displayed recall point."""
    field = _operating_recall_field()
    ft_dict = (metrics or {}).get("filetypes", {}) or {}
    resolved = any(
        isinstance((entry or {}).get("ensemble"), dict)
        and isinstance(entry["ensemble"].get(field), (int, float))
        and not (isinstance(entry["ensemble"].get(field), float)
                 and math.isnan(entry["ensemble"][field]))
        for entry in ft_dict.values()
    )
    if ft_dict and not resolved:
        print(
            f"WARNING: per_filetype_metrics.json carries no {field} for any "
            f"filetype — the 'Recall @ {_DEFAULT_LEVEL_LABEL}' column will be "
            "blank. Recompute the metrics (make azoth-validate) before "
            f"regenerating READMEs.",
            file=sys.stderr,
        )


def _load_deployed_eval(root: Path) -> dict[str, Any]:
    """Load route_policy_eval_oof.json — the deployed OR-rule / blend
    measured per filetype per level on the locked test partition. This
    is the source of truth for what litmus actually flags. Returns an
    empty shape when missing so the writer can still produce a README."""
    path = root / "route_policy_eval_oof.json"
    if not path.exists():
        return {"filetypes": {}}
    with open(path) as f:
        return json.load(f)


# Filetypes to surface in the headline tables.  Curated for supply-chain
# security and security-engineering readers — 15 routes balanced across:
#
#   native binaries (4):    pe, elf, macho, msi
#   documents (2):          pdf, rtf
#   scripts (5):            javascript, python, shell, powershell, batch
#   package ecosystems (2): package.json (npm manifest), jar (JVM archive)
#   other (2):              ruby (RubyGems), perl (CI/CD)
#
# Order is by deploy/attack frequency: binaries first, then documents,
# then scripts (with the ps1/bat/sh trio kept adjacent), then ecosystem
# manifests.  EMBER 2024 reference exists only for pe/elf/pdf — others
# show ROC/PR/F1 alone.
HEADLINE_FILETYPES = (
    "pe", "elf", "macho", "msi",                       # native binaries
    "pdf", "rtf",                                      # documents
    "javascript", "python", "shell", "powershell", "batch",  # scripts
    "package.json", "jar",                             # package ecosystems
    "ruby", "perl",                                    # other script ecosystems
)


# Pure-container archive types: scored only by the general model on the
# outer wrapper, since the actual malicious content is a nested member
# Filetypes excluded from the headline table.
#
# Pure-compression labels (`gz`, `bz2`, `xz`, `zst`, `lzma`) carry no
# multi-file container structure of their own and have no specialist;
# litmus decompresses them and re-routes the inner content. They never
# enter the headline.
#
# Compound archive labels (`tar.gz`, `tar.bz2`, …) are no longer in this
# set: they are collapsed onto their container at the data layer (see
# `collimator.data.normalize_archive_filetype`), so the headline shows a
# single `tar` row that combines every compressed variant.
#
# `data`/`unknown` are excluded because cleave couldn't identify them.
# `rar` is excluded for now: malware-only corpus (no benigns) makes the
# headline metric uninformative — revisit once we have a labeled benign
# RAR set.
_HEADLINE_EXCLUDE: frozenset[str] = frozenset({
    "data", "unknown",
    "gz", "bz2", "xz", "zst", "lzma",
    "rar",
})


def _headline_filetypes(
    metrics: dict[str, Any],
    config: dict[str, Any] | None = None,
    eval_data: dict[str, Any] | None = None,
    *,
    level: int = DEFAULT_SEVERITY_LEVEL,  # per-100M selection budget; derived from collimator.thresholds
    severity: str = "hostile",
) -> tuple[str, ...]:
    """Pick filetypes for the bundle README's headline table.

    Inclusion: at least 25 malware AND 25 benign in test, OR at least 100
    of each in the full labeled corpus (covers small-test-slice filetypes
    where the model still has plenty of training signal). Sort:
    recall at the default operating point descending — same metric the
    picker optimizes for, so the table opens with the filetypes the
    deployed system actually catches the most malware on at our FP
    budget. PR AUC tiebreaks for determinism.

    Filetypes in ``_HEADLINE_EXCLUDE`` (data, unknown, pure archive
    wrappers) are skipped — their score reflects outer-container shape,
    not classifier quality. ``eval_data`` is unused but kept in the
    signature for backward compatibility with callers that pass it.
    """
    del eval_data, level, severity  # see docstring — kept for back-compat only
    ft_dict = (metrics or {}).get("filetypes", {})
    models_by_route = {
        mo.get("route"): mo
        for mo in ((config or {}).get("models") or [])
    }

    def qualifies(ft: str, entry: dict[str, Any]) -> bool:
        if ft in _HEADLINE_EXCLUDE:
            return False
        t_mal = entry.get("n_malware", 0) or 0
        t_ben = entry.get("n_benign", 0) or 0
        if t_mal >= 25 and t_ben >= 25:
            return True
        mo = models_by_route.get(f"filetypes/{ft}") or {}
        if (mo.get("malware") or 0) >= 100 and (mo.get("benign") or 0) >= 100:
            return True
        return False

    def sort_key(item: tuple[str, dict[str, Any]]) -> tuple[float, float, str]:
        ft, entry = item
        ens = entry.get("ensemble") or {}
        r3 = ens.get(_operating_recall_field())
        pr = ens.get("pr_auc")
        if not isinstance(r3, (int, float)) or (isinstance(r3, float) and math.isnan(r3)):
            r3 = 0.0
        if not isinstance(pr, (int, float)):
            pr = 0.0
        # Sort by recall at the default operating point desc, PR AUC desc
        # tiebreak, then ft for determinism. Mirrors the picker's
        # selection key.
        return (-float(r3), -float(pr), ft)

    candidates = [
        (ft, entry) for ft, entry in ft_dict.items() if qualifies(ft, entry)
    ]
    candidates.sort(key=sort_key)
    return tuple(ft for ft, _ in candidates)


def _metric_cell(
    point: Any, low: Any, high: Any,
    *, include_ci: bool = True, as_percent: bool = False,
) -> str:
    """Render `point [low, high]` for a metric with bootstrap CI; collapses to
    bare point if CI fields aren't populated (small-corpus / single-class).
    Returns "—" for missing or NaN points.

    ``as_percent=True`` formats as a percentage (e.g., recall: 0.9355 →
    "93.55%"). Used for recall, F1 — proportions that are easier to scan
    than 4-decimal floats.

    AUCs use 6 decimals so saturated-curve values like 0.999981 don't
    round to 1.0000 and obscure how much headroom is left. Most routes
    sit at 0.99x where 6 decimals is just trailing zeros; the few that
    hit the four-nines tail are exactly where the extra precision matters.
    """
    if point is None:
        return "—"
    try:
        numeric = float(point)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(numeric):
        return "—"
    fmt = (lambda v: f"{float(v) * 100:.2f}%") if as_percent else (lambda v: _num(v, 6))
    base = fmt(numeric)
    if not include_ci or low is None or high is None:
        return base
    return f"{base} [{fmt(low)}, {fmt(high)}]"


def _ensemble_table(
    metrics: dict[str, Any],
    eval_data: dict[str, Any],
    filetypes: tuple[str, ...],
    *,
    link_routes: bool = False,
    root: Path | None = None,
) -> list[str]:
    """Headline table for the routed ensemble's model properties.

    Reports PR AUC, ROC AUC, F1, and Recall at the default operating
    point (DEFAULT_SEVERITY_LEVEL on the per-100M-benigns scale) from
    ``per_filetype_metrics.json["filetypes"][<ft>]["ensemble"]`` — the
    selected combiner's per-filetype slice numbers on the locked test
    partition. These are properties of the MODEL: how well its scores
    rank malware vs benign, independent of how litmus chooses to use
    them at scan time.

    Litmus's runtime policy (which severity level fires, which OR-rule
    or blend is deployed, etc.) is reported in `route_policies.md` and
    `slice_metrics.md`. It's a downstream consumer concern, not an
    azoth model property.

    ``eval_data`` is accepted for backward compatibility with callers
    that pre-load it; the headline doesn't read from it anymore.
    """
    lines = [
        f"| File type | Test mal / ben | PR AUC | ROC AUC | F1 | Recall @ {_DEFAULT_LEVEL_LABEL} | Δ vs EMBER 2024 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    # Population-weighted accumulators: Σ(metric * pop) and Σ(pop), per metric,
    # where pop is the filetype's tested population (mal + ben). Each metric
    # keeps its own denominator so a filetype missing one metric doesn't skew
    # the others. Surfaced as a bottom "Weighted avg" row so the table has a
    # single corpus-level effectiveness number, sized by what each route covers.
    wsum: dict[str, float] = {"pr": 0.0, "roc": 0.0, "f1": 0.0, "recall": 0.0}
    wpop: dict[str, float] = {"pr": 0.0, "roc": 0.0, "f1": 0.0, "recall": 0.0}
    total_pop = 0.0
    for ft in filetypes:
        m_entry = metrics.get("filetypes", {}).get(ft) or {}
        if not m_entry:
            continue
        ens = m_entry.get("ensemble") or {}
        n_mal = m_entry.get("n_malware")
        n_ben = m_entry.get("n_benign")
        ember = _ember_for(ft, "specialist")
        ens_pr = ens.get("pr_auc")
        ens_roc = ens.get("roc_auc")
        ens_f1 = ens.get("f1")
        ens_recall = ens.get(_operating_recall_field())
        if ens_pr is None and ens_roc is None:
            pr_str = roc_str = f1_str = recall_str = "—"
            ember_str = "—"
        else:
            pr_str = _metric_cell(ens_pr, None, None, include_ci=False)
            roc_str = _metric_cell(ens_roc, None, None, include_ci=False)
            f1_str = _metric_cell(ens_f1, None, None, include_ci=False)
            recall_str = _metric_cell(
                ens_recall, None, None, include_ci=False, as_percent=True,
            )
            if ember:
                ember_str = (
                    f"PR {_delta(ens_pr, ember.get('pr_auc'))} / "
                    f"ROC {_delta(ens_roc, ember.get('roc_auc'))}"
                )
            else:
                ember_str = "—"
        pop = float((n_mal or 0) + (n_ben or 0))
        total_pop += pop
        for key, val in (("pr", ens_pr), ("roc", ens_roc), ("f1", ens_f1), ("recall", ens_recall)):
            try:
                fv = float(val)
            except (TypeError, ValueError):
                continue
            if math.isnan(fv) or pop <= 0:
                continue
            wsum[key] += fv * pop
            wpop[key] += pop
        balance = f"{_int(n_mal)} / {_int(n_ben)}"
        # Only link to a per-route page that actually exists. A filetype can
        # appear here on eval support alone (>=25 mal/ben) without — or after
        # losing — a dedicated specialist (e.g. dropped by the deploy weakness
        # gate); linking it would dangle at filetypes/<ft>/README.md.
        has_route_readme = (
            link_routes and root is not None
            and (root / f"filetypes/{ft}" / "README.md").is_file()
        )
        ft_cell = f"[`{ft}`](filetypes/{ft}/README.md)" if has_route_readme else f"`{ft}`"
        lines.append(
            f"| {ft_cell} | {balance} | {pr_str} | {roc_str} | {f1_str} | {recall_str} | {ember_str} |"
        )

    def _w(key: str, *, as_percent: bool = False) -> str:
        if wpop[key] <= 0:
            return "—"
        avg = wsum[key] / wpop[key]
        return f"{avg * 100:.1f}%" if as_percent else f"{avg:.4f}"

    lines.append(
        f"| **Weighted avg** (by test pop) | **{_int(int(total_pop))}** | "
        f"**{_w('pr')}** | **{_w('roc')}** | **{_w('f1')}** | "
        f"**{_w('recall', as_percent=True)}** | — |"
    )
    return lines


def _three_way_table(metrics: dict[str, Any], filetypes: tuple[str, ...]) -> list[str]:
    """Three-way table: general (all-corpus), specialist (route-only), ensemble.
    Used in ENSEMBLE_MODEL.md to make the routing benefit explicit."""
    lines = [
        "| File type | Files | General ROC | Specialist ROC | Ensemble ROC | "
        "Strategy | Routing policy |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for ft in filetypes:
        entry = metrics.get("filetypes", {}).get(ft)
        if not entry:
            continue
        g = entry.get("general", {})
        s = entry.get("specialist", {})
        e = entry.get("ensemble", {})
        strategy = entry.get("ensemble_strategy", "—")
        lines.append(
            f"| `{ft}` | {_int(entry.get('n_files'))} | "
            f"{_num(g.get('roc_auc'), 6)} | "
            f"{_num(s.get('roc_auc'), 6)} | "
            f"{_num(e.get('roc_auc'), 6)} | "
            f"`{strategy}` | "
            f"`{entry.get('ensemble_policy', '—')}` |"
        )
    return lines


def _generalist_table(metrics: dict[str, Any], filetypes: tuple[str, ...]) -> list[str]:
    """General-only per-filetype table for GENERALIST_MODEL.md, with EMBER's
    'All files → X' deltas where applicable."""
    lines = [
        "| File type | Files | ROC AUC | PR AUC | F1 | EMBER ROC (All files → X) | Δ ROC | EMBER PR | Δ PR |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    # First row: aggregate "all files"
    all_g = metrics.get("all_files", {}).get("general") or {}
    all_n = metrics.get("all_files", {}).get("n_files", 0)
    ember = _ember_for("all_files", "general")
    ember_roc = f"{ember['roc_auc']:.4f}" if ember else "—"
    ember_pr = f"{ember['pr_auc']:.4f}" if ember else "—"
    d_roc = _delta(all_g.get("roc_auc"), ember.get("roc_auc") if ember else None)
    d_pr = _delta(all_g.get("pr_auc"), ember.get("pr_auc") if ember else None)
    lines.append(
        f"| **all files** | {all_n} | "
        f"{_num(all_g.get('roc_auc'), 6)} | "
        f"{_num(all_g.get('pr_auc'), 6)} | "
        f"{_num(all_g.get('f1'), 4)} | "
        f"{ember_roc} | {d_roc} | {ember_pr} | {d_pr} |"
    )
    for ft in filetypes:
        entry = metrics.get("filetypes", {}).get(ft)
        if not entry:
            continue
        g = entry.get("general", {})
        ember = _ember_for(ft, "general")
        ember_roc = f"{ember['roc_auc']:.4f}" if ember else "—"
        ember_pr = f"{ember['pr_auc']:.4f}" if ember else "—"
        d_roc = _delta(g.get("roc_auc"), ember.get("roc_auc") if ember else None)
        d_pr = _delta(g.get("pr_auc"), ember.get("pr_auc") if ember else None)
        lines.append(
            f"| `{ft}` | {_int(entry.get('n_files'))} | "
            f"{_num(g.get('roc_auc'), 6)} | "
            f"{_num(g.get('pr_auc'), 6)} | "
            f"{_num(g.get('f1'), 4)} | "
            f"{ember_roc} | {d_roc} | {ember_pr} | {d_pr} |"
        )
    return lines


def _route_summary(config: dict[str, Any]) -> str:
    counts = {"general": 0, "filegroup": 0, "filetype": 0}
    for model in config.get("models", []):
        kind = model.get("kind")
        if kind in counts:
            counts[kind] += 1
    return (
        f"{counts['general']} general, "
        f"{counts['filegroup']} filegroup, "
        f"{counts['filetype']} filetype"
    )


def _level_table(levels: list[dict[str, Any]]) -> str:
    lines = [
        "| L | Nominal level | Recall | FP/100M | Threshold |",
        "| ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in sorted(levels, key=lambda item: int(item["level"])):
        hostile = row["hostile"]
        targets = row.get("targets") or {}
        legacy_per_million = (
            hostile.get("target_per_million")
            or targets.get("hostile_per_million")
        )
        hostile_target = (
            hostile.get("target_fp_per_100M")
            or (legacy_per_million * 100.0 if legacy_per_million is not None else None)
        )
        h_threshold = hostile.get("threshold")
        if h_threshold is None and isinstance(hostile.get("thresholds"), dict):
            h_threshold = "routed"
        lines.append(
            "| "
            f"{row['level']} | "
            f"{_num(hostile_target, 1)} | "
            f"{_pct(hostile.get('recall'))} | "
            f"{_num(hostile.get('fp_per_100M'), 2)} | "
            f"{_num(h_threshold) if h_threshold != 'routed' else 'routed'} |"
        )
    return "\n".join(lines)


def _policy_levels(root: Path, route_name: str) -> list[str]:
    path = root / "route_policies.json"
    if not path.exists():
        return []
    with open(path) as f:
        policies = json.load(f)
    route = policies.get("routes", {}).get(route_name)
    if not route:
        return []
    lines = [
        "| L | Severity | Policy | Recall | FP | FP/100M | Thresholds |",
        "| ---: | --- | --- | ---: | ---: | ---: | --- |",
    ]
    for level_no in (50, 300, 500, 1000):
        level = next((item for item in route.get("levels", []) if int(item["level"]) == level_no), None)
        if not level:
            continue
        for severity in ("hostile",):
            best = level[severity]["best"]
            lines.append(
                "| "
                f"{level_no} | {severity} | {best['policy']} | "
                f"{_pct(best.get('recall'))} | {_int(best.get('fp'))} | "
                f"{_num(best.get('fp_per_100M'), 2)} | "
                f"`{json.dumps(best.get('thresholds', {}), sort_keys=True)}` |"
            )
    return lines


def _global_policy_table(root: Path) -> str:
    # Prefer test_metrics.json (honest evaluation on the locked test
    # partition) over global_policy_metrics.json (which after the dev/test
    # methodology is dev-derived). Fall back to dev metrics if test
    # evaluation hasn't been run on this bundle yet.
    test_path = root / "test_metrics.json"
    dev_path = root / "global_policy_metrics.json"
    if test_path.exists():
        path = test_path
    elif dev_path.exists():
        path = dev_path
    else:
        return ""
    with open(path) as f:
        data = json.load(f)
    total = data.get("rows") or 0
    # CP 95% upper bound on the test-observed FP rate per (level, severity).
    # This is the honest deployment-FP/M claim: "given x test FPs in N test
    # benigns, the true rate is ≤ this with 95% confidence." For
    # below-resolution rows, this column will exceed the L target — making
    # the volume floor visible in the table without footnote-only treatment.
    n_test_benign = int(data.get("benign") or 0)
    any_below = any(
        bool(lvl.get("hostile", {}).get("below_resolution"))
        for lvl in data["levels"]
    )

    def _cp_upper(fp: int | None) -> float | None:
        if fp is None or n_test_benign <= 0:
            return None
        return _clopper_pearson_fp_per_million_upper(int(fp), n_test_benign, alpha=0.05) * 100.0

    lines = [
        "| L | Nominal level | Recall | FP/100M | 95% CI upper (FP/100M) |",
        "| ---: | ---: | ---: | ---: | ---: |",
    ]
    for level_no in sorted(int(item["level"]) for item in data["levels"]):
        level = next(item for item in data["levels"] if int(item["level"]) == level_no)
        h = level["hostile"]
        h_target_value = h.get("target_fp_per_100M")
        if h_target_value is None:
            legacy = h.get("target_per_million")
            h_target_value = legacy * 100.0 if legacy is not None else None
        h_target = _num(h_target_value, 1)
        if h.get("below_resolution"):
            h_target = h_target + "†"
        h_cp = _cp_upper(h.get("fp"))
        lines.append(
            "| "
            f"{level_no} | {h_target} | "
            f"{_pct(h.get('recall'))} | {_num(h.get('fp_per_100M'), 2)} | {_num(h_cp, 2)} |"
        )
    out = "\n".join(lines)
    out += (
        f"\n\n*95% CI upper* is the Clopper-Pearson upper bound on the deployment "
        f"FP rate given the observed FP count in {n_test_benign:,} test-partition "
        f"benigns. Under independent, representative sampling, this is a one-sided "
        f"95% confidence bound, not a guaranteed live-traffic rate."
    )
    if any_below:
        out += (
            "\n\n† Limited calibration resolution: adjacent levels may share an "
            "integer FP allowance or measured operating point. Interpolation or "
            "extrapolation estimates finer rate differences; neither guarantees "
            "the future FP rate. The 95% CI column reports sampling uncertainty, "
            "assuming independent, representative benign observations."
        )
    return out


def _model_algo(config: dict[str, Any] | None) -> str:
    if not config:
        return "LightGBM binary classifier (`azoth`)."
    return (
        "LightGBM binary classifier: "
        f"estimators={config.get('n_estimators', '?')}, "
        f"num_leaves={config.get('num_leaves', '?')}, "
        f"max_depth={config.get('max_depth', '?')}, "
        f"min_child_samples={config.get('min_child_samples', '?')}, "
        f"learning_rate={config.get('learning_rate', '?')}, "
        f"subsample={config.get('subsample', '?')}, "
        f"colsample={config.get('colsample_bytree', '?')}, "
        f"reg_alpha={config.get('reg_alpha', '?')}, "
        f"reg_lambda={config.get('reg_lambda', '?')}, "
        f"early_stop={config.get('early_stopping_rounds', '?')}, "
        f"device={config.get('device', 'cpu')}."
    )


def _feature_summary() -> str:
    items = sorted([
        "aggregate finding counts",
        "ATT&CK/MBC n-grams",
        "cleave trait taxonomy",
        "element tokens",
        "extended file metrics",
        "format-group hints",
        "hopper score",
        "hostile density/escalation",
        "packaged capability mode=paths",
        "path/criticality bigrams/trigrams",
        "repetition penalties",
        "severity distribution",
        "soft presence",
        "structural coverage",
    ], key=str.casefold)
    return "\n".join(f"  - {item}" for item in items)


def _general_evaluation(root: Path) -> dict[str, Any]:
    eval_path = root / "general" / "evaluation.json"
    if not eval_path.exists():
        return {}
    with open(eval_path) as f:
        return json.load(f)


def _general_train_config(root: Path) -> dict[str, Any] | None:
    experiment = _general_evaluation(root).get("experiment") or {}
    config = experiment.get("train_config")
    if isinstance(config, dict):
        return config
    # Fallback: parse the LightGBM dump for its embedded config block.
    # For multi-seed bundles, any seed's config is identical (same
    # hyperparameters); pick the deterministic primary.
    try:
        return _lightgbm_model_config(bundle.primary_model_file(root / "general"))
    except FileNotFoundError:
        return None


def _lightgbm_model_config(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    key_map = {
        "num_iterations": "n_estimators",
        "num_leaves": "num_leaves",
        "max_depth": "max_depth",
        "min_data_in_leaf": "min_child_samples",
        "learning_rate": "learning_rate",
        "bagging_fraction": "subsample",
        "feature_fraction": "colsample_bytree",
        "lambda_l1": "reg_alpha",
        "lambda_l2": "reg_lambda",
    }
    out: dict[str, Any] = {"device": "cpu"}
    with open(path, errors="ignore") as f:
        for line in f:
            if not line.startswith("[") or ": " not in line:
                continue
            raw_key, raw_value = line.strip()[1:-1].split(": ", 1)
            key = key_map.get(raw_key)
            if key is None:
                continue
            try:
                numeric = float(raw_value)
            except ValueError:
                continue
            out[key] = int(numeric) if numeric.is_integer() else numeric
    return out or None


def _feature_count(path: Path, fallback: Any = None) -> Any:
    if path.exists():
        with open(path) as f:
            spec = json.load(f)
        return spec.get("total_features") or len(spec.get("feature_names", []))
    return fallback


def _write(path: Path, text: str) -> None:
    path.write_text(text.rstrip() + "\n")


def _write_general(root: Path) -> None:
    # The full-train / thresholds-refresh flow emits general/threshold_tuning.json;
    # the OOF publish-train flow does not — its calibrator writes the same
    # corpus + severity data straight into config.json. Prefer the tuning file
    # when present, else fall back to config.json (the deployed source of truth).
    tuning_path = root / "general" / "threshold_tuning.json"
    if tuning_path.is_file():
        with open(tuning_path) as f:
            tuning = json.load(f)
        corpus = tuning.get("corpus", {})
        levels = tuning["severity_levels"]
    else:
        with open(root / "config.json") as f:
            config = json.load(f)
        corpus = {
            "samples": config.get("rows"),
            "malware": config.get("malware"),
            "benign": config.get("benign"),
        }
        levels = config["levels"]
    evaluation = _general_evaluation(root)
    train_config = _general_train_config(root)
    lines = [
        "# Azoth General",
        "",
        "General malware detector used for every routed decision.",
        "",
        _LEVEL_CONTRACT_NOTE,
        "",
        f"- Inputs: shared `feature_spec.json` "
        f"({_int(_feature_count(root / 'general' / 'feature_spec.json', evaluation.get('n_features')))} features) "
        "extracted from cleave reports.",
        "- Feature families:",
        _feature_summary(),
        f"- Technique: {_model_algo(train_config)}",
        f"- Calibration corpus: {_int(corpus.get('samples'))} rows "
        f"({_int(corpus.get('malware'))} malware, {_int(corpus.get('benign'))} benign).",
        "",
        _level_table(levels),
    ]
    _write(root / "general" / "README.md", "\n".join(lines))


def _write_route(root: Path, path: Path) -> None:
    """Per-route README. ≤50-line budget: one metrics table + a compact
    training profile + a single line on routing policy. Detailed L0..L20
    operating points and full ensemble explanations live in the bundle's
    top-level cards, not here."""
    with open(path / "benchmark.json") as f:
        data = json.load(f)
    metrics = data.get("metrics") or {}
    # Retained components preserve their original benchmark verbatim (its
    # digest is part of the artifact identity). General-model benchmarks lack
    # specialist identity fields, and copied specialists can retain an old name.
    # The bundle slot identifies the route being documented in both cases.
    name = path.name
    kind = {"filegroups": "filegroup", "filetypes": "filetype"}[path.parent.name]
    file_types = ", ".join(f"`{item}`" for item in data.get("file_types", [])) or "all file types"

    per_ft = _load_per_filetype_metrics(root)
    pf_entry = per_ft.get("filetypes", {}).get(name) if kind == "filetype" else None
    spec_metrics = (pf_entry or {}).get("specialist") or {}
    ember = _ember_for(name, "specialist") if kind == "filetype" else None
    allowed_routes = (pf_entry or {}).get("ensemble_allowed_routes") or []

    lines = [
        f"# `{kind}/{name}`",
        "",
        f"LightGBM specialist for {file_types}. Member of the Azoth routed "
        f"ensemble; bundle root: [../..](../..).",
        "",
        _LEVEL_CONTRACT_NOTE,
        "",
    ]

    if metrics.get("roc_auc") is not None and float(metrics["roc_auc"]) <= 0.501:
        lines.extend([
            "> Benchmark AUC degenerate on this split. Routed full-corpus calibration governs deployment.",
            "",
        ])

    if pf_entry:
        n_eval = pf_entry.get("n_files", 0)
        n_mal = pf_entry.get("n_malware")
        n_ben = pf_entry.get("n_benign")
        ens_metrics = pf_entry.get("ensemble") or {}
        ember_str = (
            f"PR {_delta(spec_metrics.get('pr_auc'), ember.get('pr_auc'))} / "
            f"ROC {_delta(spec_metrics.get('roc_auc'), ember.get('roc_auc'))}"
            if ember
            else "—"
        )
        # Lead with the routed ensemble's model properties — PR AUC, ROC
        # AUC, F1, recall at the default operating point — on this
        # filetype's slice of the locked test partition. These describe
        # what the model's scores rank; how litmus thresholds them at
        # each severity level is documented in route_policies.md.
        lines.extend([
            "## Ensemble Performance",
            "",
            f"Routed ensemble (general + filegroup + filetype where applicable) "
            f"on the `{name}` slice of the locked test partition: "
            f"{_int(n_mal)} malware / {_int(n_ben)} benign ({_int(n_eval)} rows).",
            "",
            f"| PR AUC | ROC AUC | F1 | Recall @ {_DEFAULT_LEVEL_LABEL} | Brier |",
            "|---:|---:|---:|---:|---:|",
            (
                f"| {_metric_cell(ens_metrics.get('pr_auc'), None, None, include_ci=False)} | "
                f"{_metric_cell(ens_metrics.get('roc_auc'), None, None, include_ci=False)} | "
                f"{_metric_cell(ens_metrics.get('f1'), None, None, include_ci=False)} | "
                f"{_metric_cell(ens_metrics.get(_operating_recall_field()), None, None, include_ci=False, as_percent=True)} | "
                f"{_num(ens_metrics.get('brier'), 4)} |"
            ),
            "",
        ])
        # Then the specialist alone, for diagnosing the route's
        # standalone contribution.
        lines.extend([
            f"## Specialist Performance",
            "",
            f"`filetypes/{name}` specialist scored alone on the same held-out slice, "
            "using its saved thresholds.",
            "",
            f"| PR AUC | ROC AUC | F1 | Recall @ {_DEFAULT_LEVEL_LABEL} | Brier | Δ vs EMBER 2024 |",
            "|---:|---:|---:|---:|---:|---:|",
            (
                f"| {_metric_cell(spec_metrics.get('pr_auc'), None, None, include_ci=False)} | "
                f"{_metric_cell(spec_metrics.get('roc_auc'), None, None, include_ci=False)} | "
                f"{_metric_cell(spec_metrics.get('f1'), None, None, include_ci=False)} | "
                f"{_metric_cell(spec_metrics.get(_operating_recall_field()), None, None, include_ci=False, as_percent=True)} | "
                f"{_num(spec_metrics.get('brier'), 4)} | {ember_str} |"
            ),
            "",
        ])
        # Per-level recall curve: general/specialist/ensemble on the same
        # axes so the reader can see where routing helps as the FP budget
        # tightens. Skipped silently when no route has usable per-level
        # data (degenerate slice).
        curves = {
            "general": _extract_recall_curve(pf_entry.get("general")),
            "specialist": _extract_recall_curve(spec_metrics),
            "ensemble": _extract_recall_curve(ens_metrics),
        }
        img_tag = _write_recall_chart(
            path,
            "recall_curve.svg",
            curves,
            title=f"{name}: recall by false-positive-rate level",
            alt_text=f"{name}: recall by false-positive-rate level (pool-adjusted)",
        )
        if img_tag:
            lines.extend([
                "## Recall by false-positive-rate level (pool-adjusted)",
                "",
                img_tag,
                "",
                "Each curve plots recall at the route's pool-adjusted false-positive-rate level. "
                "FPR0 allows zero observed calibration FPs; FPR*L*, for positive *L*, allows "
                "`1 + (L - 1) * N / 100_000_000` for N benigns. See the "
                "[shared level definition](https://github.com/atomdrift-project/collimator/blob/main/LEVELS.md). "
                "The vertical dashed line marks the "
                f"{_DEFAULT_LEVEL_LABEL} reported operating point.",
                "",
            ])
    else:
        lines.extend([
            f"## Performance",
            "",
            f"Training-time benchmark only (no test-partition rows for `{name}`). "
            f"ROC {_num(metrics.get('roc_auc'), 6)}, "
            f"PR {_num(metrics.get('avg_precision'), 6)}, "
            f"F1 {_num(metrics.get('max_f1'), 4)} on "
            f"{_int(data.get('benchmark_rows'))} rows "
            f"({_int(data.get('benchmark_malware'))} mal / "
            f"{_int(data.get('benchmark_benign'))} ben).",
            "",
        ])

    routes_str = ", ".join(f"`{r}`" for r in allowed_routes) if allowed_routes else "none"
    lines.extend([
        "## Routing",
        "",
        f"Files matching `{name}` are scored by {routes_str}. The ensemble's "
        "decisions apply the saved routing policy, including every level at or "
        "below the requested level. Ranking metrics use the signed distance "
        "from that policy's decision boundary. See "
        f"[`route_policies.md`](../../route_policies.md).",
        "",
        "## Training",
        "",
    ])
    cfg = data.get("train_config") or {}
    n_features = data.get("n_features", "?")
    spec_policy = data.get("feature_spec_policy", "?")
    lines.extend([
        "| Parameter | Value |",
        "|---|---:|",
        f"| Algorithm | LightGBM binary classifier |",
        f"| Train rows | {_int(data.get('train_rows'))} "
        f"({_int(data.get('train_malware'))} mal / {_int(data.get('train_benign'))} ben) |",
        f"| Feature spec | {n_features} features (`{spec_policy}`) |",
        f"| n_estimators | {cfg.get('n_estimators', '?')} |",
        f"| num_leaves | {cfg.get('num_leaves', '?')} |",
        f"| max_depth | {cfg.get('max_depth', '?')} |",
        f"| min_child_samples | {cfg.get('min_child_samples', '?')} |",
        f"| learning_rate | {cfg.get('learning_rate', '?')} |",
        f"| subsample / colsample | {cfg.get('subsample', '?')} / {cfg.get('colsample_bytree', '?')} |",
        f"| reg_alpha / reg_lambda | {cfg.get('reg_alpha', '?')} / {cfg.get('reg_lambda', '?')} |",
        f"| early_stopping_rounds | {cfg.get('early_stopping_rounds', '?')} |",
        f"| device | {cfg.get('device', 'cpu')} |",
    ])
    _write(path / "README.md", "\n".join(line for line in lines if line is not None) + "\n")


def _bundle_recall_curve_section(metrics: dict[str, Any], root: Path | None = None) -> list[str]:
    """Top-level recall curve: three lines.

    - Corpus-weighted ensemble curve: per-level expected recall when a
      random file is drawn from the labeled corpus (weighted by n_files).
    - General curve at each level: general's recall on the full evaluated
      dataset (no weighting — general is scored across slices).
    - filetypes/elf: a single strong route, drawn for comparison so the
      corpus-weighted line can be read against a route that actually resolves
      across levels (the weighted line is dominated by big, flat routes).

    Returns the markdown lines (heading + SVG + caption + trailing blank);
    returns an empty list when neither curve has usable data so the README
    is not littered with an empty chart.
    """
    all_general = ((metrics or {}).get("all_files") or {}).get("general") or {}
    elf_ens = ((metrics or {}).get("filetypes", {}).get("elf") or {}).get("ensemble") or {}
    curves = {
        "corpus-weighted ensemble": _corpus_weighted_ensemble_curve(metrics),
        "general": _extract_recall_curve(all_general),
        "filetypes/elf": _extract_recall_curve(elf_ens),
    }
    if root is None:
        # Defensive fallback: render inline if no root was passed (legacy
        # callers). Codeberg will strip the inline SVG, but the README will
        # at least be valid markdown.
        svg = _render_recall_svg(curves, title="Corpus recall by FPR")
        if not svg:
            return []
        img_tag = svg
    else:
        img_tag = _write_recall_chart(
            root,
            "recall_curve.svg",
            curves,
            title="Corpus recall by FPR",
            alt_text="Corpus-weighted recall by FPR",
        )
        if not img_tag:
            return []
    return [
        "## Recall by FPR",
        "",
        img_tag,
        "",
        "Corpus-weighted ensemble recall alongside the `general` single-model "
        "baseline and `filetypes/elf`. The dashed line marks "
        f"**{_DEFAULT_LEVEL_LABEL}**.",
        "",
    ]



_DEPLOYED_DEFAULT_PHRASE = _DEFAULT_LEVEL_PHRASE  # what Scan runs at; differs from the legacy metric's level under the ladder

# A subset of the ladder report, with the bundle default always shown separately.
LADDER_README_LEVELS = (0, 1, 10, 25, 50, 100, 250, 500, 1000, 2500, 10000)

# The FPRs LEVELS.md measures on test, beside the presets' own (shared with the eval and the publish gate).
LEVELS_REFERENCE_FPRS = ladder_mod.REFERENCE_FPRS

# A row resting on fewer test false positives than this is marked: its rate is mostly interval.
FEW_EVENTS = 10


def _ladder(root: Path) -> dict[str, Any] | None:
    path = root / "level_ladder.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _operating_recall_field() -> str:
    return f"recall_at_{DEFAULT_RECALL_LEVEL}_per_100M"


def _fpr_phrase(level: int, per: int) -> str:
    target = f"{level:,}" if level else "0.5"
    return f"FPR{level} (targeting {target} false positives per {per:,} benign files)"


def _use_ladder_labels(ladder: dict[str, Any], metrics: dict[str, Any]) -> None:
    """Distinguish the reported operating point from the served default, if needed."""
    global _DEFAULT_LEVEL_LABEL, _DEFAULT_LEVEL_PHRASE, _DEPLOYED_DEFAULT_PHRASE, DEFAULT_RECALL_LEVEL
    default, per = int(ladder["default_level"]), int(ladder["per"])
    _DEPLOYED_DEFAULT_PHRASE = _fpr_phrase(default, per)
    if metrics.get("decision_rule") == "served_curve":
        DEFAULT_RECALL_LEVEL = int(metrics["operating_level"])
        _DEFAULT_LEVEL_LABEL = f"FPR{DEFAULT_RECALL_LEVEL}"
        _DEFAULT_LEVEL_PHRASE = _fpr_phrase(DEFAULT_RECALL_LEVEL, per)
    else:
        DEFAULT_RECALL_LEVEL = DEFAULT_SEVERITY_LEVEL
        _DEFAULT_LEVEL_LABEL = f"legacy FPR{DEFAULT_SEVERITY_LEVEL}"
        _DEFAULT_LEVEL_PHRASE = f"{_DEFAULT_LEVEL_LABEL} (pre-curve metric)"


def _poisson_interval(k: int) -> tuple[float, float]:
    from scipy.stats import chi2  # noqa: PLC0415
    lo = 0.0 if k == 0 else float(chi2.ppf(0.025, 2 * k) / 2)
    return lo, float(chi2.ppf(0.975, 2 * k + 2) / 2)


def _raw_cell(rung: dict[str, Any]) -> str:
    raw = rung.get("raw_rate")
    if raw is None:  # a pre-curve ladder report
        return f"({int(rung.get('events') or 0):,})"
    return f"{float(raw):,.1f} ({int(rung.get('events') or 0):,})"


def _tail_events(ladder: dict[str, Any]) -> str:
    events = (ladder.get("tail") or {}).get("events")
    return f"{int(events):,}" if events else "strictest"


def _ladder_section(
    root: Path,
    ladder: dict[str, Any],
    eval_data: dict[str, Any],
    *,
    heading: str = "## Calibration diagnostics",
) -> list[str]:
    per = int(ladder.get("per") or 100_000_000)
    rungs = {int(r["level"]): r for r in ladder.get("rungs") or []}
    filetypes = eval_data.get("filetypes") or {}
    benign = int(eval_data.get("benign") or sum(int(e.get("benign") or 0) for e in filetypes.values()))
    malware = int(eval_data.get("malware") or sum(int(e.get("malware") or 0) for e in filetypes.values()))
    default = int(ladder["default_level"])
    coverage = float(ladder.get("population_coverage") or 0)
    lines = [
        heading,
        "",
        f"The recommended operating point is **{_fpr_phrase(default, per)}**. The FPR cuts are continuous: "
        "each file gets one real level from a smooth curve fitted on dev held "
        "out from the policy fit, so any level between the rows below is meaningful and neighbouring levels "
        "differ. The curve is weighted by each file type's share of the population "
        f"({coverage:.1%} of it is measurable on dev; the rest is not "
        "covered by the estimate). The table gives the target, the fitted dev rate at the level's cut beside "
        "the raw held-out count it smooths, and what the locked test partition measures for the frozen "
        "decision. Rates are per file, from the model's "
        "decision alone (rule-based escalation in Scan is not included); an archive is flagged when any member "
        "is, so packages with many files are flagged more often than one file.",
        "",
        f"| False-positive-rate level | Target per {per // 1_000_000}M | Dev fit | Dev raw "
        "(events) | Basis | Test per "
        f"{per // 1_000_000}M, covered types | Test coverage | Uncovered rate to reach target | Test FP | Test per {per // 1_000_000}M, corpus mix "
        "(95% interval) | Test recall |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    weights = ladder.get("weights") or {}
    for level in sorted({*LADDER_README_LEVELS, default}):
        rung = rungs.get(level)
        rows = [r for r in ((e.get("deployed_or_by_level") or {}).get(f"L{level}_hostile")
                            for e in filetypes.values()) if r]
        if (rung is None or not rows or not benign or
            (eval_data.get("decision_rule") == "served_curve" and len(rows) != len(filetypes))):
            continue
        fp = sum(int(r.get("fp") or 0) for r in rows)
        tp = sum(int(r.get("tp") or 0) for r in rows)
        lo, hi = _poisson_interval(fp)
        target_rate = rung.get("target_per_100M", rung.get("target_per_10M", level))
        target = f"{target_rate:,g}" if target_rate else "zero known"
        contribution = covered = 0.0
        for ft, weight in weights.items():
            e = filetypes.get(ft) or {}
            r = (e.get("deployed_or_by_level") or {}).get(f"L{level}_hostile")
            if r and e.get("benign"):
                share = coverage * float(weight)  # weights were normalized to the dev-covered types
                covered += share
                contribution += per * share * int(r.get("fp") or 0) / int(e["benign"])
        weighted_cell = f"{contribution / covered:,.2f}" if covered else "n/a"
        headroom = "—"
        if 0 < covered < 1 - 1e-12:
            headroom = ("already over" if contribution > target_rate else
                        f"{(target_rate - contribution) / (1 - covered):,.2f}")
        lines.append(
            f"| FPR{level} | {target} | {float(rung.get('rate') or 0):,.1f} | {_raw_cell(rung)} | "
            f"{rung.get('basis')} | {weighted_cell} | {covered:.1%} | {headroom} | {fp:,} | "
            f"{per * fp / benign:,.0f} ({per * lo / benign:,.0f}-{per * hi / benign:,.0f}) | "
            f"{_pct(tp / malware if malware else None)} |")
    lines += [
        "",
        "The weighted test rate is conditional on the population share measurable on dev and represented "
        "by benign rows at that FPR on test. The uncovered rate column shows how high that remaining "
        f"share's rate (per {per:,} benign files) could be before the whole-population target is used up. "
        "It is a sensitivity calculation, not a claim about the missing types. The corpus-mix rate is the "
        "plain count over the test partition, whose file-type mix differs from the population's.",
        "",
        "Basis: *measured* is the smoothed held-out dev curve; *tail* is the strict end, a generalized Pareto "
        f"fit to the {_tail_events(ladder)} strictest held-out events, never lighter than exponential, so it "
        "errs toward caution. The raw column is the unsmoothed held-out rate and its event count; where they "
        "differ, the raw count is the noisier of the two. Below about L10 the test partition sees too few "
        "false positives to confirm a rate. See [LEVEL_PLAN.md](https://github.com/atomdrift-project/collimator/blob/main/LEVEL_PLAN.md).",
        "",
    ]
    return lines


def _served_curve_eval_counts(
    root: Path,
    config: dict[str, Any],
    eval_data: dict[str, Any],
    fprs: list[int],
) -> tuple[dict[int, dict[str, Any]], dict[str, Any], int, int]:
    """Return locked-test (tp, fp, by_filetype) for requested FPR levels.

    Uses ``route_policy_eval_oof.json`` whenever an FPR is already present across
    all filetypes, and falls back to evaluating ``score_table.npz`` directly on
    the locked test partition for any missing FPRs (e.g. preset FPRs on a bundle
    whose eval report predates preset evaluation).
    """
    filetypes: dict[str, Any] = dict(eval_data.get("filetypes") or {})
    benign = int(eval_data.get("benign") or sum(int(e.get("benign") or 0) for e in filetypes.values()))
    malware = int(eval_data.get("malware") or sum(int(e.get("malware") or 0) for e in filetypes.values()))

    counts_by_fpr: dict[int, dict[str, Any]] = {}
    missing: list[int] = []
    for fpr in sorted(set(int(x) for x in fprs)):
        key = f"L{fpr}_hostile"
        if filetypes:
            entries = {
                ft: (e.get("deployed_or_by_level") or {}).get(key)
                for ft, e in filetypes.items()
            }
            if all(v is not None for v in entries.values()):
                counts_by_fpr[fpr] = {
                    "fp": sum(int(v.get("fp") or 0) for v in entries.values()),
                    "tp": sum(int(v.get("tp") or 0) for v in entries.values()),
                    "by_filetype": {
                        ft: {"fp": int(v.get("fp") or 0), "tp": int(v.get("tp") or 0)}
                        for ft, v in entries.items()
                    },
                }
                continue
        missing.append(fpr)

    score_table_path = root / "score_table.npz"
    route_policies_path = root / "route_policies.json"
    if (
        missing
        and config.get("level_curve")
        and score_table_path.is_file()
        and route_policies_path.is_file()
    ):
        import numpy as np  # noqa: PLC0415

        with np.load(score_table_path, allow_pickle=False) as table:
            if "sha_bucket" in table:
                buckets = np.asarray(table["sha_bucket"])
                test_mask = buckets < data.TEST_BUCKET_MAX
                test_rows = np.flatnonzero(test_mask)
                if len(test_rows) > 0:
                    route_names = [str(v) for v in table["route_names"]]
                    file_types_all = np.asarray([str(v) for v in table["file_types"]])
                    labels_all = np.asarray(table["labels"])
                    logits = policy.table_logits(table)
                    with open(route_policies_path) as f:
                        route_policies = json.load(f)
                    _, real_levels = ladder_mod.row_levels(
                        {
                            "route_names": route_names,
                            "file_types": file_types_all,
                            policy.SCORE_KEY: logits,
                        },
                        config,
                        route_policies,
                        test_rows,
                    )
                    wire = ladder_mod.wire_levels(real_levels)
                    test_labels = labels_all[test_rows]
                    test_fts = file_types_all[test_rows]
                    is_mal = test_labels == 1
                    is_ben = test_labels == 0
                    if not filetypes:
                        benign = int(np.count_nonzero(is_ben))
                        malware = int(np.count_nonzero(is_mal))
                        for ft in np.unique(test_fts):
                            m = test_fts == ft
                            filetypes[str(ft)] = {
                                "benign": int(np.count_nonzero(m & is_ben)),
                                "malware": int(np.count_nonzero(m & is_mal)),
                            }
                    ft_masks = {str(ft): (test_fts == ft) for ft in np.unique(test_fts)}
                    for fpr in missing:
                        hit = wire <= fpr
                        hit_mal = hit & is_mal
                        hit_ben = hit & is_ben
                        by_ft = {
                            ft: {
                                "tp": int(np.count_nonzero(hit_mal & m)),
                                "fp": int(np.count_nonzero(hit_ben & m)),
                            }
                            for ft, m in ft_masks.items()
                        }
                        counts_by_fpr[fpr] = {
                            "tp": int(np.count_nonzero(hit_mal)),
                            "fp": int(np.count_nonzero(hit_ben)),
                            "by_filetype": by_ft,
                        }

    return counts_by_fpr, filetypes, benign, malware


def _summarize_fpr_row(
    counts: dict[str, Any] | None,
    *,
    benign: int,
    malware: int,
    filetypes: dict[str, Any],
    weights: dict[str, float],
    coverage: float,
    per: int,
) -> tuple[str, str, str, str, float]:
    """Return (recall, weighted_fp_per_100M, corpus_fp_per_100M_ci, fp_count, covered_share)."""
    if counts is None or not benign:
        return "n/a", "n/a", "n/a", "n/a", 0.0
    fp = int(counts["fp"])
    tp = int(counts["tp"])
    lo, hi = _poisson_interval(fp)
    by_ft = counts.get("by_filetype") or {}
    contribution = covered = 0.0
    for ft, weight in weights.items():
        ft_entry = filetypes.get(ft) or {}
        ft_ben = int(ft_entry.get("benign") or 0)
        r = by_ft.get(ft)
        if r is not None and ft_ben > 0:
            share = coverage * float(weight)
            covered += share
            contribution += per * share * int(r.get("fp") or 0) / ft_ben
    weighted_cell = f"{contribution / covered:,.2f}" if covered else "n/a"
    corpus_cell = f"{per * fp / benign:,.0f} ({per * lo / benign:,.0f}-{per * hi / benign:,.0f})"
    recall_cell = _pct(tp / malware if malware else None)
    return recall_cell, weighted_cell, corpus_cell, f"{fp:,}", covered


def _write_levels_doc(root: Path) -> bool:
    """Write LEVELS.md: the S0-S9 sensitivity levels and the false-positive-rate level reference.

    Returns True when LEVELS.md is written (served-curve bundles), False for
    legacy pre-curve bundles.
    """
    config_path = root / "config.json"
    if not config_path.is_file():
        return False
    with open(config_path) as f:
        config = json.load(f)
    ladder = _ladder(root)
    if not ladder and not config.get("level_curve"):
        return False

    eval_data = _load_deployed_eval(root)
    per = int((ladder or {}).get("per") or (config.get("level_curve") or {}).get("per") or ladder_mod.PER)
    per_m = per // 1_000_000
    raw_default = (ladder or {}).get("default_level")
    if raw_default is None:
        raw_default = config.get("default_severity_level", 0)
    default_fpr = int(raw_default)
    max_fpr = int(ladder_mod.WIRE_MAX_LEVEL)
    coverage = float((ladder or {}).get("population_coverage") or 0.0)
    weights = (ladder or {}).get("weights") or {}

    presets = [
        (preset, ladder_mod.resolve_preset_fpr(preset, default_fpr))
        for preset in ladder_mod.PRESET_LEVELS
    ]
    preset_at: dict[int, list[int]] = {}
    for preset, eff in presets:
        preset_at.setdefault(eff, []).append(preset)
    ref_fprs = sorted(fpr for fpr in {*LEVELS_REFERENCE_FPRS, *preset_at, default_fpr} if fpr <= max_fpr)
    needed_fprs = sorted({eff for _, eff in presets} | set(ref_fprs))

    counts_by_fpr, filetypes, benign, malware = _served_curve_eval_counts(
        root, config, eval_data, needed_fprs,
    )
    n_eval = benign + malware
    test_covered_shares: list[float] = []

    preset_rows: list[str] = []
    for preset, eff_fpr in presets:
        recall_cell, weighted_cell, corpus_cell, fp_cell, covered = _summarize_fpr_row(
            counts_by_fpr.get(eff_fpr),
            benign=benign,
            malware=malware,
            filetypes=filetypes,
            weights=weights,
            coverage=coverage,
            per=per,
        )
        if covered > 0:
            test_covered_shares.append(covered)
        is_default = preset == ladder_mod.PRESET_DEFAULT_LEVEL
        level_cell = f"**S{preset} (default)**" if is_default else f"S{preset}"
        cli_cell = (
            f"`-{preset}` / `level={preset}` (or omit)"
            if is_default else f"`-{preset}` / `level={preset}`"
        )
        eff_cell = "`0` (0.5 target)" if eff_fpr == 0 else f"`{eff_fpr:,}`"
        preset_rows.append(
            f"| {level_cell} | {cli_cell} | {eff_cell} | {recall_cell} | "
            f"{weighted_cell} | {corpus_cell} | {fp_cell} |"
        )

    ref_rows: list[str] = []
    for fpr in ref_fprs:
        if counts_by_fpr.get(fpr) is None and fpr not in preset_at and fpr != default_fpr:
            continue  # a reference budget this bundle could not measure; presets show n/a instead
        recall_cell, weighted_cell, corpus_cell, fp_cell, covered = _summarize_fpr_row(
            counts_by_fpr.get(fpr),
            benign=benign,
            malware=malware,
            filetypes=filetypes,
            weights=weights,
            coverage=coverage,
            per=per,
        )
        if covered > 0:
            test_covered_shares.append(covered)
        fpr_label = f"**{fpr:,}**" if fpr == default_fpr else f"{fpr:,}"
        target_cell = "0.5" if fpr == 0 else f"{fpr:,}"
        levels_here = preset_at.get(fpr, [])
        preset_cell = " = ".join(f"**S{p}**" if p == ladder_mod.PRESET_DEFAULT_LEVEL else f"S{p}"
                                 for p in levels_here) or ""
        counts = counts_by_fpr.get(fpr)
        if counts is not None and int(counts["fp"]) < FEW_EVENTS:
            fp_cell += " (few events)"
        ref_rows.append(
            f"| {fpr_label} | {preset_cell} | `--fpr {fpr}` / `fpr={fpr}` | {target_cell} | {recall_cell} | "
            f"{weighted_cell} | {corpus_cell} | {fp_cell} |"
        )

    test_cov = max(test_covered_shares) if test_covered_shares else 0.0
    default_target_text = "0.5" if default_fpr == 0 else f"{default_fpr:,}"

    lines = [
        "# Sensitivity and false-positive-rate levels",
        "",
        "Azoth exposes two ways to pick an operating point:",
        "",
        "- **Sensitivity level (`S0`–`S9`):** gzip-style levels (`scan -0`..`-9`, API "
        "`level=0..9`) "
        f"relative to this bundle's recommended default, **S5** (`FPR{default_fpr}`, targeting "
        f"{default_target_text} false positives per {per:,} benign files). Each level up doubles "
        "the "
        "false-positive-rate level and each level down halves it (`default_fpr * 2^(level - 5)`, "
        "floored "
        f"at 1 when positive, capped at `{int(ladder_mod.WIRE_MAX_LEVEL):,}`); use `--fpr 0` for "
        "the "
        "fitted 0.5 per 100M cut.",
        "- **False-positive-rate level "
        f"(`FPR0`–`FPR{int(ladder_mod.WIRE_MAX_LEVEL)}`; `--fpr N` / `fpr=N`):** "
        f"`N` false positives per **{per_m}M benign files**, calibrated continuously up to "
        f"`FPR{max_fpr}` on this bundle.",
        "",
        "## Sensitivity levels (S0–S9)",
        "",
        f"Locked test partition: {_int(n_eval)} rows ({_int(malware)} malware, {_int(benign)} benign). "
        "Higher sensitivity levels flag more files, malware and benign alike.",
        "",
        f"| Sensitivity level | CLI / API | False-positive-rate level (per {per_m}M) | Test recall "
        "| "
        f"Test FP / {per_m}M (covered pop) | Test FP / {per_m}M (corpus mix, 95% CI) | Test FP |",
        "|---|---|---|---|---|---|---|",
        *preset_rows,
        "",
        "## Recall by false-positive-rate level (`--fpr N`)",
        "",
        "The underlying calibration curve is continuous: any integer `--fpr` between `0` and "
        f"`{int(ladder_mod.WIRE_MAX_LEVEL):,}` is accepted (above `FPR{max_fpr}` no additional "
        "model firings occur). Each row is measured on the locked test partition at exactly that "
        "false-positive-rate level: a fixed set of round levels, the same in every release, plus "
        "wherever "
        "this bundle's sensitivity levels land (named in the Sensitivity level column). Rows with "
        f"fewer than {FEW_EVENTS} test false positives are marked "
        "*few events*: their rate is mostly interval.",
        "",
        f"| False-positive-rate level | Sensitivity level | CLI / API | Target / {per_m}M | Test "
        "recall | "
        f"Test FP / {per_m}M (covered pop) | Test FP / {per_m}M (corpus mix, 95% CI) | Test FP |",
        "|---|---|---|---|---|---|---|---|",
        *ref_rows,
        "",
        "## Notes",
        "",
        "- **Model decision only:** rates measure the Azoth model's decision per file and do not include "
        "rule-based trait escalation in Scan. An archive is flagged when any member is flagged, so "
        "multi-file packages flag more often than single files.",
        f"- **Covered population vs. corpus mix:** the population-weighted test rate covers "
        f"{test_cov:.1%} of the benign population (dev coverage: {coverage:.1%}); the corpus-mix rate is "
        "the plain count on the locked test partition, whose file-type mix differs from the population.",
        "- **Calibration target, not a guarantee:** a false-positive-rate level is fit on "
        "held-out dev data. Rows marked "
        "*few events* rest on too few test false positives to confirm a rate directly.",
        "- See [README.md](README.md) for per-filetype performance and bundle layout.",
    ]
    if ladder and ladder.get("rungs"):
        lines += ["", *_ladder_section(root, ladder, eval_data, heading="## Calibration diagnostics")]
    _write(root / "LEVELS.md", "\n".join(lines) + "\n")
    return True


def _operating_points_summary(
    root: Path,
    config: dict[str, Any],
    ladder: dict[str, Any] | None,
    eval_data: dict[str, Any],
) -> list[str]:
    """Concise Operating points section for README.md (details live in LEVELS.md)."""
    per = int((ladder or {}).get("per") or (config.get("level_curve") or {}).get("per") or ladder_mod.PER)
    per_m = per // 1_000_000
    raw_default = (ladder or {}).get("default_level")
    if raw_default is None:
        raw_default = config.get("default_severity_level", 0)
    default_fpr = int(raw_default)

    choice = (ladder or {}).get("default_choice") or {}
    floor_v = choice.get("floor")
    goal_v = choice.get("goal")
    if floor_v is not None and goal_v is not None:
        band = f"{round(float(floor_v) * 100)}–{round(float(goal_v) * 100)}% recall"
        lead = (
            "Azoth serves multiple operating points, tuned for the lowest "
            f"false-positive rate that yields {band}."
        )
    elif goal_v is not None:
        lead = (
            "Azoth serves multiple operating points, tuned for the lowest "
            f"false-positive rate that yields {round(float(goal_v) * 100)}% recall."
        )
    else:
        lead = "Azoth serves multiple operating points along a continuous false-positive curve."

    counts_by_fpr, filetypes, benign, malware = _served_curve_eval_counts(
        root, config, eval_data, [default_fpr],
    )
    recall_cell, weighted_cell, _, _, _ = _summarize_fpr_row(
        counts_by_fpr.get(default_fpr),
        benign=benign,
        malware=malware,
        filetypes=filetypes,
        weights=(ladder or {}).get("weights") or {},
        coverage=float((ladder or {}).get("population_coverage") or 0.0),
        per=per,
    )
    obs_parts: list[str] = []
    if recall_cell != "n/a":
        obs_parts.append(f"**{recall_cell} recall**")
    if weighted_cell != "n/a":
        weighted_val = float(weighted_cell.replace(",", ""))
        weighted_str = f"{weighted_val:,.0f}" if weighted_val >= 10 else f"{weighted_val:,.2f}"
        obs_parts.append(f"{weighted_str}/{per_m}M observed across covered file types")
    obs = f" ({', '.join(obs_parts)} on locked test)" if obs_parts else ""
    if default_fpr > 0:
        rec = (f"We recommend **FPR{default_fpr}** (**S5**) as the default "
               f"false-positive-rate level{obs}.")
    else:
        rec = f"We recommend **FPR0** (**S5**, targeting 0.5/{per_m}M) as the default{obs}."

    return [
        "## Operating points",
        "",
        f"{lead} {rec}",
        "",
        "Select an operating point with a sensitivity level (`-0`..`-9` / `level=0..9`, default "
        "`-5`) "
        f"or a false-positive-rate level (`--fpr N` / `fpr=N`, per {per_m}M benign files). "
        "For the full `S0`–`S9` table, the false-positive-rate reference, and calibration "
        "diagnostics, "
        "see [LEVELS.md](LEVELS.md).",
        "",
    ]


def _write_bundle(root: Path) -> None:
    """Bundle README. Concise lead, operating points, layout, per-filetype table,
    recall curve, provenance, limits, sources."""
    with open(root / "config.json") as f:
        config = json.load(f)
    metrics = _load_per_filetype_metrics(root)
    eval_data = _load_deployed_eval(root)
    ladder = _ladder(root)
    is_curve = bool(ladder or config.get("level_curve"))
    if ladder:
        _use_ladder_labels(ladder, metrics)
    _warn_if_operating_level_unresolved(metrics)
    n_eval = eval_data.get("rows") or metrics.get("n_rows_evaluated", 0)
    fit_rows = _int(config.get("fit_rows") or config.get("rows"))
    fit_part = config.get("fit_partition") or "dev"
    n_filetype = sum(
        1 for m in (config.get("models") or [])
        if str(m.get("route") or "").startswith("filetypes/")
    )
    n_filegroup = sum(
        1 for m in (config.get("models") or [])
        if str(m.get("route") or "").startswith("filegroups/")
    )
    format_list = (
        f"PE, ELF, JavaScript, PDF, and {n_filetype - 4} more"
        if n_filetype > 4 else f"{n_filetype} formats"
    )
    lines = [
        "# Azoth",
        "",
        "Static malware detection by routed LightGBM ensemble. A general model "
        f"scores every file; {n_filetype} per-filetype and {n_filegroup} filegroup "
        f"specialists score files in their domain ({format_list}). A file is "
        "flagged when its combined score crosses the active operating point.",
        "",
        "Evidence differs by format: a PE's section table, a PDF's stream "
        "dictionary, a shell script's token distribution. A generalist learns "
        "averages across formats; a specialist learns the format itself.",
        "",
        "Loaded at scan time by [Atomdrift Scan](https://github.com/atomdrift-project/scan). "
        f"Thresholds are fit on a {fit_rows}-row {fit_part} split (12.5% of the "
        f"labeled corpus); every number below comes from a disjoint {_int(n_eval)}-row "
        "locked test split.",
        "",
        *(
            _operating_points_summary(root, config, ladder, eval_data)
            if is_curve else [
                "## Operating points",
                "",
                "Output is `benign` or `hostile` at false-positive-rate level "
                f"{_LEVEL_RANGE_LABEL}; "
                f"default is {_DEPLOYED_DEFAULT_PHRASE}. Lower levels tighten the operating "
                "point; higher levels loosen it. See the "
                "[shared level definition](https://github.com/atomdrift-project/collimator/blob/main/LEVELS.md).",
                "",
            ]
        ),
        "## Bundle layout",
        "",
        "Input is a JSON report from `cleave`; output is `benign` or `hostile`. "
        "`config.json` holds the served curve and thresholds. Routes live under "
        f"`general/`, `filegroups/<name>/` ({n_filegroup}), and "
        f"`filetypes/<name>/` ({n_filetype}), each with ONNX tree ensembles "
        "(`models/seed_*.onnx`) and `feature_spec.json`. Scores are raw LightGBM "
        "probabilities.",
        "",
        "Docs: "
        + ("[LEVELS.md](LEVELS.md) · " if is_curve else "")
        + "[ENSEMBLE_MODEL.md](ENSEMBLE_MODEL.md) · "
        "[GENERALIST_MODEL.md](GENERALIST_MODEL.md). License: Apache 2.0.",
        "",
        "## Per-filetype performance",
        "",
        f"Frozen routing policies on locked test at **{_DEFAULT_LEVEL_LABEL}**"
        + (" (S5, the default)" if is_curve else "")
        + f". PR AUC and ROC AUC rank {'served curve coordinates' if is_curve else 'signed policy margins'}. "
        "Lists filetypes with ≥25 malware and ≥25 benign on test (or ≥100 each overall), "
        "excluding pure archive wrappers, `data`, and `unknown`. An ensemble can trail a "
        "specialist on test; results are reported verbatim.",
        "",
        *_ensemble_table(
            metrics, eval_data, _headline_filetypes(metrics, config, eval_data),
            link_routes=True, root=root,
        ),
        "",
        "EMBER 2024 deltas compare against Joyce et al., *KDD'25* (Table 5, All files → X).",
        "",
        *_bundle_recall_curve_section(metrics, root=root),
        "## Provenance",
        "",
        f"Calibration snapshot `{config.get('calibration_snapshot_id')}`, "
        f"score-table `{_short_hash(config.get('score_table_hash'))}`, "
        f"model-set `{_short_hash(config.get('model_set_hash'))}`. "
        f"{_route_summary(config)} routes.",
        "",
        "## Limits",
        "",
        *(
            [
                "- False-positive-rate levels are dev calibration targets, not guaranteed "
                "production rates, and reflect model decisions alone (excluding Scan's rule-based "
                "traits).",
            ]
            if is_curve else [
                "- The level is a pool-adjusted calibration target. Interpolation or extrapolation does not guarantee the future FP rate; more representative benign data improves rate estimation.",
            ]
        ),
        "- Splits are content-deduplicated by `canonical_sha256`, not family-aware; campaign generalization may be overstated.",
        "- Production file-type distributions may differ from the training corpus.",
        "",
        "## Sources",
        "",
        "[MalwareBazaar](https://bazaar.abuse.ch/), "
        "[VirusShare](https://virusshare.com/), "
        "[Backstabber's Knife Collection](https://dasfreak.github.io/Backstabbers-Knife-Collection/), "
        "[DataDog malicious-software-packages-dataset](https://github.com/DataDog/malicious-software-packages-dataset), "
        "[VX Underground](https://vx-underground.org/), "
        "[PyPI MalRegistry](https://github.com/lxyeternal/pypi_malregistry), "
        "[Linux Malware Samples](https://github.com/MalwareSamples/Linux-Malware-Samples), "
        "[Tim (Wadhwa-)Brown's Linux Malware Repo](https://github.com/timb-machine/linux-malware), "
        "[Javascript Malware Collection](https://github.com/HynekPetrak/javascript-malware-collection), "
        "[ObjectiveSee macOS Malware Collection](https://github.com/objective-see/Malware), "
        "[Practical Security Analytics PE Malware ML Dataset](https://practicalsecurityanalytics.com/pe-malware-machine-learning-dataset/), "
        "[Ultimate RAT Collection](https://github.com/Cryakl/Ultimate-RAT-Collection).",
    ]
    _write(root / "README.md", "\n".join(lines) + "\n")


def _write_ensemble_card(root: Path) -> None:
    """ENSEMBLE_MODEL.md — explains how routing works and what policy
    forms can fire. The bundle README has the per-filetype numbers."""
    curve = bool(_ladder(root))
    levels = [
        "## False-positive rates",
        "",
        "Scan compares the false-positive-rate level at which a file first fires on the served "
        "curve with "
        "the requested false-positive-rate level, which targets that many false positives per 100 "
        "million "
        "benign files. FPR0 targets 0.5 per 100 million.",
        "",
        f"Default: {_DEPLOYED_DEFAULT_PHRASE}. See [LEVELS.md](LEVELS.md) for sensitivity levels, "
        "the false-positive-rate reference, and calibration diagnostics.",
    ] if curve else [
        f"## False-positive-rate levels ({_LEVEL_RANGE_LABEL})",
        "",
        "For N benign files, FPR0 allows zero observed calibration FPs; FPR*L*, for positive *L*, "
        "has a continuous "
        "allowance `1 + (L - 1) * N / 100_000_000`, rounded down. Scan reads per-level thresholds "
        "from `route_policies.json` and assigns severity per file.",
        "",
        f"Default: {_DEPLOYED_DEFAULT_PHRASE}.",
    ]
    lines = [
        "# Azoth — Routed Ensemble",
        "",
        "## How a file is scored",
        "",
        "1. `cleave` identifies the file's format — `elf`, `pe`, `pdf`, "
        "`javascript`, and so on.",
        ("2. `route_policies.json` identifies the base decisions for that format and the routes they use."
         if curve else "2. `route_policies.json` identifies its routes and thresholds at each severity level."),
        "3. Each allowed route scores the file with its own model and "
        "feature spec.",
        ("4. Scan evaluates the base decisions (or general fallback) and maps the resulting coordinate "
         "to the first firing FPR using `config.json`." if curve else
         "4. Scan evaluates the saved route policy and assigns the first severity level that fires."),
        "",
        "A route is one of: the general model, a filegroup specialist "
        "(`filegroups/<name>`), or a filetype specialist "
        "(`filetypes/<name>`). Specialists are trained only on files of "
        "their domain; the general model is trained on everything.",
        "",
        "## Selection and reporting",
        "",
        "Policy search selects route combinations and thresholds on dev raw "
        "scores from the exact exported ensembles. The locked test partition "
        "is used only to report saved decisions, without fitting a new "
        "calibrator, threshold, or combiner. Models, feature specs and policies "
        "stay fixed during publication.",
        "",
        "## Routing policies",
        "",
        "Per filetype per level, `azoth_route_policy_search.py` picks "
        "one of these policy forms by recall at the shared FP allowance, with "
        "F1 and fp-count tiebreaks. The chosen policy and its "
        "calibrated thresholds are written to `route_policies.json` "
        "and read by Scan at scan time:",
        "",
        "- `joint_or_at_fp_N` — OR-rule across the allowed routes, "
        "with per-route thresholds sharing a total allowance of N observed "
        "false positives in the decision pool. The common case.",
        "- `learned_blend_at_fp_N` — a logit blend "
        "`σ(b + Σ wᵢ · logit(pᵢ))` over raw route probabilities, "
        "thresholded to hit the shared FP allowance. Wins when route scores "
        "are complementary in a way a simple OR misses.",
        "- `filetype_only` / `filetype_only_at_fp_N` — the specialist "
        "fires alone.",
        "- `general_only`, `group_only`, `or_general_primary`, "
        "`group_primary_with_escape` — the single-route or "
        "single-primary variants.",
        "- `calibrate_inherited` — the level inherits its threshold "
        "from a stricter level (no fresh calibration was warranted).",
        "- `no_policy` — no configuration meets the shared FP allowance at this "
        "level; the route does not fire at this severity.",
        "",
        *levels,
    ]
    _write(root / "ENSEMBLE_MODEL.md", "\n".join(lines))


def _write_generalist_card(root: Path) -> None:
    """GENERALIST_MODEL.md — single-model card for the general classifier.
    Reference numbers; the deployed product is the ensemble (see ENSEMBLE_MODEL.md)."""
    with open(root / "config.json") as f:
        config = json.load(f)
    metrics = _load_per_filetype_metrics(root)
    eval_data = _load_deployed_eval(root)
    train_config = _general_train_config(root)
    evaluation = _general_evaluation(root)
    eval_metrics = evaluation.get("metrics") or {}
    feature_spec_path = root / "general" / "feature_spec.json"
    n_features = _feature_count(feature_spec_path, evaluation.get("n_features"))
    headline = _headline_filetypes(metrics, config, eval_data)
    lines = [
        "# Azoth — Generalist Model",
        "",
        "One LightGBM classifier trained on the entire labeled corpus, "
        "every supported filetype mixed together. The point of "
        "having a generalist is that some files don't fit any "
        "specialist's domain, and a single model across all of them "
        "establishes a floor.",
        "",
        "The generalist alone is not what gets deployed. It is one "
        "route in the ensemble — see "
        "[ENSEMBLE_MODEL.md](ENSEMBLE_MODEL.md). The numbers here "
        "are reported for transparency, and to line up directly "
        "against the \"All files\" row in EMBER 2024 (Joyce et al., "
        "*KDD'25*, Table 5).",
        "",
        "## Per-filetype performance",
        "",
        "Generalist model scored on each filetype's slice of the "
        "locked test partition (12.5% holdout, SHA256-deterministic, "
        "disjoint from training and dev calibration). EMBER columns "
        "reference Joyce et al.'s \"All files → X\" rows where they "
        "exist.",
        "",
        *_generalist_table(metrics, headline),
        "",
        "## Training",
        "",
        f"- Algorithm: {_model_algo(train_config)}",
        f"- Feature spec: `general/feature_spec.json` "
        f"({_int(n_features)} features)",
        "- Split: 75% train / 12.5% dev / 12.5% test, "
        "SHA256-deterministic. The model is fit on train. Calibrators "
        "and FPR0..FPR20 thresholds are fit on dev. The numbers above "
        "come from test.",
        "",
        "## Training-time evaluation",
        "",
        "The training pipeline reports metrics on a hard-pool holdout — "
        "a curated subset of train, used for early stopping and "
        "hyperparameter selection. These numbers run hot because the "
        "pool is selected for difficulty during training, not after. "
        "The per-filetype table above is the better reference for "
        "production expectations.",
        "",
        f"- Accuracy: {_pct(eval_metrics.get('accuracy'))}",
        f"- F1: {_num(eval_metrics.get('f1'), 4)}",
        f"- ROC AUC: {_num(eval_metrics.get('roc_auc'), 6)}",
        f"- Average Precision: {_num(eval_metrics.get('avg_precision'), 6)}",
        f"- Brier: {_num(eval_metrics.get('brier'), 4)}",
    ]
    _write(root / "GENERALIST_MODEL.md", "\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--azoth-root", type=Path, default=Path("out/models/azoth"))
    args = parser.parse_args()
    root = args.azoth_root
    _write_bundle(root)
    _write_levels_doc(root)
    _write_ensemble_card(root)
    _write_generalist_card(root)
    _write_general(root)
    for parent in (root / "filegroups", root / "filetypes"):
        if not parent.exists():
            continue
        for child in sorted(item for item in parent.iterdir() if item.is_dir()):
            if (child / "benchmark.json").exists():
                _write_route(root, child)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
