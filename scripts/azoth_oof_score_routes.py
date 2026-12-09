"""Combine k=2 fold-trained specialist models into per-route OOF score tables.

The route-aware sibling of ``azoth_oof_score.py``. Where that script merges
two fold-trained ``general`` bundles into honest OOF general probabilities,
this script does the same for every ``filegroups/*`` and ``filetypes/*``
specialist that exists in both fold roots.

Background: ``azoth_specialist_suite.py`` honors ``EXP_OOF_FOLD_EXCLUDE``
(landed in PR 1) so a specialist trained with that env set to 0 never sees
fold-0 rows. The fold-A bundle (trained with ``EXP_OOF_FOLD_EXCLUDE=0``)
can therefore produce honest OOF predictions on fold-0 rows; the fold-B
bundle does the same for fold-1 rows. Test rows have ``oof_fold_of`` ==
None — they're held out from both fold models and are scored by the
production single-fold bundle, which never saw them at training time
either.

Output: ``<output-dir>/<route_path>/threshold_scores.npz`` per route. The
schema matches what ``azoth_oof_score.py`` writes (row_ids, sha256,
scores, labels, probs, canonical_shas, plus corpus_* metadata). The
downstream consumer in ``azoth_calibrate_ensemble.py --oof-route-scores-dir``
reads these files in lieu of running its own in-sample ``predict_logit``
pass.

Why this exists: the current score_table.npz carries in-sample specialist
probabilities (the specialist was trained on train+dev, then scored those
same rows). Every measurement we make against that table — the recall-
monotone floor, per-route Pareto curves, stacker fit data — inherits a
small bias toward "the specialist is always right." Honest OOF probs
eliminate the bias; future ensemble work can then be evaluated on a
solid foundation. See the long-run-quality discussion in the session
notes for why this is the foundation rather than another single fix.
"""

from __future__ import annotations

import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Iterable

import numpy as np

_SCRIPTS = Path(__file__).resolve().parent
_SRC = _SCRIPTS.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from collimator import bundle, data, features  # noqa: E402
from collimator.artifact_features import scoring_feature_env, temporary_feature_env  # noqa: E402
from collimator.model import load_model, predict_logit  # noqa: E402
from collimator.profiling import event, timed  # noqa: E402

LOG = logging.getLogger("azoth_oof_score_routes")


def _route_model_and_spec(route_dir: Path) -> tuple[Path, Path]:
    """Locate the primary model file and feature spec for a route bundle.

    Multi-seed bundles ship ``models/seed_*.txt``; legacy bundles ship a
    single ``model.txt``. The OOF merge averages with the production
    layout via the same logic ``azoth_calibrate_ensemble._score_route``
    uses (``bundle.Ensemble.load_bundle``), so a multi-seed fold bundle
    is fine here. We pick a representative model just to detect the
    layout — actual scoring uses the ensemble below.
    """
    spec = route_dir / "feature_spec.json"
    if not spec.is_file():
        raise FileNotFoundError(f"missing feature_spec.json under {route_dir}")
    if (route_dir / "model.txt").is_file():
        return route_dir / "model.txt", spec
    seeds = sorted((route_dir / "models").glob("seed_*.txt"))
    if not seeds:
        raise FileNotFoundError(f"no model.txt or models/seed_*.txt under {route_dir}")
    return seeds[0], spec


def _route_paths(root: Path) -> dict[str, Path]:
    """Map ``"filegroups/<name>"`` / ``"filetypes/<name>"`` to its bundle dir."""
    out: dict[str, Path] = {}
    for kind in ("filegroups", "filetypes"):
        parent = root / kind
        if not parent.is_dir():
            continue
        for child in parent.iterdir():
            if not child.is_dir():
                continue
            if not (child / "feature_spec.json").is_file():
                continue
            if not (child / "model.txt").is_file() and not (child / "models").is_dir():
                continue
            out[f"{kind}/{child.name}"] = child
    return out


def _load_route_file_types(summary_path: Path) -> dict[str, list[str]]:
    """Return ``{route_name: [file_types]}`` from a specialists.json summary.

    Mirrors ``azoth_calibrate_ensemble._load_routes`` — same ``results``
    array, same ``filegroup``/``filetype`` kind values, same
    ``filegroups/<name>`` / ``filetypes/<name>`` route-key convention.
    """
    with open(summary_path) as f:
        summary = json.load(f)
    out: dict[str, list[str]] = {}
    for entry in summary.get("results", []):
        if entry.get("error"):
            continue
        kind = entry.get("kind", "")
        name = entry.get("name", "")
        if not name or kind not in {"filegroup", "filetype"}:
            continue
        file_types = entry.get("file_types") or []
        route_name = (
            f"filegroups/{name}" if kind == "filegroup" else f"filetypes/{name}"
        )
        if kind == "filetype":
            file_types = data.expand_route_filetypes(tuple(file_types) + (name,))
        out[route_name] = [str(ft) for ft in file_types]
    return out


@timed("db.route_metadata")
def _fetch_route_rows(
    db_path: Path | str,
    file_types: list[str],
    max_id: int,
) -> list[tuple[int, str, str, int, int, str]]:
    """Return labeled rows for the given file_types in metadata-full shape.

    Tuple format matches ``data.stream_labeled_metadata_full``:
    ``(row_id, sha256, path, score, label, split_key)``. Path is an unused
    empty placeholder: extraction reads reports by ID and output omits paths;
    score is filled in from each report as it is extracted.
    """
    if not file_types:
        return []
    rows = data.stream_corpus(db_path, max_id=max_id, file_types=tuple(file_types), scores="none")
    return [
        (row.row_id, row.sha256, "", row.score, row.label, row.canonical_sha256)
        for row in rows
    ]


def _sha256_file(path: Path) -> str:
    import hashlib  # noqa: PLC0415
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _feature_settings(bundle_dir: Path, spec: features.FeatureSpec) -> tuple[tuple[str, str], ...]:
    """The feature settings ``bundle_dir``'s model was trained with, as sorted pairs."""
    return tuple(sorted(scoring_feature_env(bundle_dir, spec).items()))


def _extract_under(settings: dict[str, str], db_path, rows, spec, workers):
    """Extract ``rows`` in workers started under ``settings``.

    The shared worker pool was started under this process's settings, so this path
    starts its own: a model must see features extracted the way it was trained
    (``azoth_calibrate_ensemble._score_route`` does the same).
    """
    with temporary_feature_env(settings):
        yield from features.extract_labeled_metadata_from_db_batches_unordered(
            db_path, rows, spec, n_workers=workers)


def _score_route_shared_extract(
    db_path: Path | str,
    rows: list[tuple[int, str, str, int, int, str]],
    bundles_by_fold: dict[int | None, Path],
    *,
    workers: int,
    worker_pool: features.MetadataExtractionPool | None = None,
) -> list[dict[str, np.ndarray]] | None:
    """Extract features ONCE for the union of fold-0+fold-1+test rows,
    then predict each row's features with its fold-appropriate bundle.

    Returns ``None`` when the independently learned fold vocabularies differ;
    the caller then uses each bundle's own spec on its disjoint row partition.

    Memory: streams batches end-to-end. One ``predict_logit`` call per
    bundle per batch instead of one batched-extract-and-predict per
    bundle, which means the full union matrix is never materialized in
    memory.
    """
    # Identical feature layouts allow mixed-fold batches. Independently
    # learned vocabularies normally differ even with identical trainer flags.
    spec_path_ref: Path | None = None
    spec_hash_ref: str | None = None
    for bundle_dir in bundles_by_fold.values():
        sp_path = bundle_dir / "feature_spec.json"
        sp_hash = _sha256_file(sp_path)
        if spec_hash_ref is None:
            spec_hash_ref = sp_hash
            spec_path_ref = sp_path
        elif sp_hash != spec_hash_ref:
            LOG.debug(
                "shared-extract: bundles disagree on feature spec "
                "(%s vs %s); falling back to per-bundle extraction",
                spec_path_ref, sp_path,
            )
            return None

    if spec_path_ref is None:
        return None
    spec = features.FeatureSpec.load(spec_path_ref)
    settings = [_feature_settings(bd, spec) for bd in bundles_by_fold.values()]
    if any(other != settings[0] for other in settings[1:]):
        return None  # one extraction cannot serve models trained under different settings
    bundles = {
        fold: bundle.Ensemble.load_bundle(bd)
        for fold, bd in bundles_by_fold.items()
    }
    # Map each row_id to its destination fold so we can route batches.
    fold_by_row_id: dict[int, int | None] = {}
    for row in rows:
        canonical = row[5]
        f = data.oof_fold_of(canonical)
        if f in bundles_by_fold or (f is None and None in bundles_by_fold):
            fold_by_row_id[int(row[0])] = f

    rows_to_extract = [row for row in rows if int(row[0]) in fold_by_row_id]
    if not rows_to_extract:
        return []

    # Per-fold accumulators. Probabilities + the per-row metadata get
    # appended here as batches arrive; we assemble result dicts at the end.
    accumulators: dict[int | None, dict[str, list[Any]]] = {
        fold: {"logits": [], "labels": [], "samples": []}
        for fold in bundles
    }

    for batch_meta, x_matrix, y, _stats in _extract_under(
        dict(settings[0]), db_path, rows_to_extract, spec, workers,
    ):
        if not batch_meta:
            continue
        batch_folds = np.asarray(
            [fold_by_row_id.get(int(m[0])) for m in batch_meta],
            dtype=object,
        )
        for fold, clf in bundles.items():
            # Build a boolean mask in batch order. The matrix row at
            # position i in this batch corresponds to batch_meta[i]; the
            # extractor's worker-unordered streaming preserves that
            # alignment within each yielded batch.
            mask = np.asarray(
                [bf == fold for bf in batch_folds], dtype=bool,
            )
            if not mask.any():
                continue
            sub_x = x_matrix[mask]
            sub_probs = predict_logit(clf, sub_x).astype(np.float32)
            sub_y = y[mask]
            sub_samples = [m for i, m in enumerate(batch_meta) if mask[i]]
            accumulators[fold]["logits"].append(sub_probs)
            accumulators[fold]["labels"].append(sub_y)
            accumulators[fold]["samples"].extend(sub_samples)

    results: list[dict[str, np.ndarray]] = []
    for fold, acc in accumulators.items():
        if not acc["samples"]:
            continue
        sample_buffer = acc["samples"]
        canonical_idx = 6 if len(sample_buffer[0]) >= 7 else 5
        results.append({
            "row_ids": np.array([s[0] for s in sample_buffer], dtype=np.int64),
            "sha256": np.array([s[1] for s in sample_buffer]),
            "scores": np.array([s[3] for s in sample_buffer], dtype=np.int32),
            "labels": np.concatenate(acc["labels"]).astype(np.int8),
            "logits": np.concatenate(acc["logits"]).astype(np.float32),
            "canonical_shas": np.array(
                [s[canonical_idx] or s[1] for s in sample_buffer],
            ),
        })
        LOG.info(
            "shared-extract fold-%s: %d rows scored",
            "test" if fold is None else fold, len(sample_buffer),
        )
    return results


def _score_rows(
    db_path: Path | str,
    rows: list[tuple[int, str, str, int, int, str]],
    bundle_dir: Path,
    *,
    workers: int,
    worker_pool: features.MetadataExtractionPool | None = None,
) -> dict[str, np.ndarray]:
    """Run a bundle over the given rows; return arrays in row_id order.

    Uses ``bundle.Ensemble.load_bundle`` so multi-seed bundles average
    member predictions the same way ``azoth_calibrate_ensemble._score_route``
    does at deploy. Returns ``{row_ids, sha256, scores, labels,
    probs, canonical_shas}`` — the schema ``azoth_oof_score._combine`` and
    downstream consumers expect.
    """
    if not rows:
        empty_str = np.array([], dtype=object)
        return {
            "row_ids": np.array([], dtype=np.int64),
            "sha256": empty_str,
            "scores": np.array([], dtype=np.int32),
            "labels": np.array([], dtype=np.int8),
            "logits": np.array([], dtype=np.float32),
            "canonical_shas": empty_str,
        }
    started = time.monotonic()
    spec_path = bundle_dir / "feature_spec.json"
    spec = features.FeatureSpec.load(spec_path)
    clf = bundle.Ensemble.load_bundle(bundle_dir)
    load_sec = time.monotonic() - started
    totals = dict(fetch_sec=0., extract_sec=0., context_sec=0., matrix_sec=0., predict_sec=0.)
    first_batch_sec = None
    context_rebuilds = 0

    pred_batches: list[np.ndarray] = []
    label_batches: list[np.ndarray] = []
    sample_buffer: list[Any] = []
    for batch_meta, x_matrix, y, stats in _extract_under(
        dict(_feature_settings(bundle_dir, spec)), db_path, rows, spec, workers,
    ):
        if first_batch_sec is None:
            first_batch_sec = time.monotonic() - started
        for name in totals:
            totals[name] += stats.get(name, 0.)
        context_rebuilds += int(stats.get("context_rebuilt", 0))
        predict_started = time.monotonic()
        pred_batches.append(predict_logit(clf, x_matrix).astype(np.float32))
        totals["predict_sec"] += time.monotonic() - predict_started
        label_batches.append(y)
        sample_buffer.extend(batch_meta)
    event("scoring.bundle", "counts", bundle=str(bundle_dir), rows=len(sample_buffer),
          wall_seconds=time.monotonic() - started, load_sec=load_sec,
          first_batch_sec=first_batch_sec, context_rebuilds=context_rebuilds, **totals)
    LOG.info("%s: scored %d rows in %.2fs (load %.2fs, first batch %.2fs, predict %.2fs; "
             "worker sums: fetch %.2fs, extract %.2fs, context %.2fs)",
             bundle_dir, len(sample_buffer), time.monotonic() - started, load_sec,
             first_batch_sec or 0, totals["predict_sec"], totals["fetch_sec"],
             totals["extract_sec"], totals["context_sec"])
    if not sample_buffer:
        raise RuntimeError(
            f"{bundle_dir}: feature extraction returned no rows for {len(rows)} inputs",
        )
    # LabeledMetadata is a tuple type alias (features.py:107). 6-tuple form
    # used here: (row_id, sha256, path, score, label, canonical_sha256).
    # 7-tuple form from the size-aware streamer inserts json_bytes at idx 5
    # and pushes canonical_sha256 to idx 6 — detect via tuple length.
    canonical_idx = 6 if sample_buffer and len(sample_buffer[0]) >= 7 else 5
    return {
        "row_ids": np.array([s[0] for s in sample_buffer], dtype=np.int64),
        "sha256": np.array([s[1] for s in sample_buffer]),
        "scores": np.array([s[3] for s in sample_buffer], dtype=np.int32),
        "labels": np.concatenate(label_batches).astype(np.int8),
        "logits": np.concatenate(pred_batches).astype(np.float32),
        "canonical_shas": np.array(
            [s[canonical_idx] or s[1] for s in sample_buffer],
        ),
    }


def _split_by_fold(
    rows: list[tuple[int, str, str, int, int, str]],
) -> tuple[list, list, list]:
    """Partition rows by ``data.oof_fold_of(canonical) ∈ {0, 1, None}``."""
    fold_0: list = []
    fold_1: list = []
    test_rows: list = []
    for row in rows:
        canonical = row[5]
        fold = data.oof_fold_of(canonical)
        if fold == 0:
            fold_0.append(row)
        elif fold == 1:
            fold_1.append(row)
        elif fold is None:
            test_rows.append(row)
        else:
            # Defensive: data.oof_fold_of currently returns {0, 1, None}; if
            # the partition definition ever grows a third fold we'd want
            # _split_by_fold to know about it before silently dropping rows.
            raise ValueError(
                f"unexpected oof_fold_of value {fold!r} for canonical {canonical}",
            )
    return fold_0, fold_1, test_rows


def _combine(parts: Iterable[dict[str, np.ndarray]]) -> dict[str, np.ndarray]:
    """Concatenate per-fold score dicts and sort by row_id."""
    keys = ("row_ids", "sha256", "scores", "labels", "logits", "canonical_shas")
    parts = [p for p in parts if len(p["row_ids"])]
    if not parts:
        return {k: np.array([]) for k in keys}
    combined = {k: np.concatenate([p[k] for p in parts]) for k in keys}
    order = np.argsort(combined["row_ids"], kind="mergesort")
    return {k: combined[k][order] for k in keys}


def _write_route(
    out_path: Path,
    combined: dict[str, np.ndarray],
    *,
    max_id_requested: int,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n_total = int(len(combined["labels"]))
    n_mal = int(np.sum(combined["labels"] == 1)) if n_total else 0
    n_ben = int(np.sum(combined["labels"] == 0)) if n_total else 0
    max_row_id = int(np.max(combined["row_ids"])) if n_total else 0
    np.savez(
        out_path,
        row_ids=combined["row_ids"],
        sha256=combined["sha256"],
        scores=combined["scores"],
        labels=combined["labels"],
        logits=combined["logits"],
        canonical_shas=combined["canonical_shas"],
        corpus_samples=np.array(n_total, dtype=np.int64),
        corpus_malware=np.array(n_mal, dtype=np.int64),
        corpus_benign=np.array(n_ben, dtype=np.int64),
        corpus_max_row_id=np.array(max_row_id, dtype=np.int64),
        corpus_requested_max_id=np.array(int(max_id_requested), dtype=np.int64),
    )


def _decode_sharing_units(
    routes: list[str], route_file_types: dict[str, list[str]],
) -> list[tuple[tuple[str, ...], tuple[str, ...]]] | None:
    """Group file types by the exact set of routes that score them.

    Returns ``[(file_types, routes)]``: every row of those file types is scored by every
    one of those routes, so it can be fetched and parsed once for all of them. Types are
    compared by canonical name, which stands for every stored spelling. Returns ``None``
    when two canonical names would share a stored spelling (a row could then be counted
    twice for one route), so the caller scores route by route instead.
    """
    owners: dict[str, set[str]] = {}
    for route in routes:
        for file_type in route_file_types[route]:
            canonical = data.canonicalize_filetype(file_type)
            if canonical:
                owners.setdefault(canonical, set()).add(route)
    spellings: dict[str, str] = {}
    for canonical in owners:
        for spelling in data.expand_filetype_aliases((canonical,)):
            if spellings.setdefault(spelling, canonical) != canonical:
                return None
    units: dict[frozenset[str], list[str]] = {}
    for canonical, owning in owners.items():
        units.setdefault(frozenset(owning), []).append(canonical)
    ordered = sorted(units.items(), key=lambda item: (-len(item[0]), sorted(item[0])))
    return [(tuple(sorted(types)), tuple(sorted(owning))) for owning, types in ordered]


def _compact_part(sample_buffer: list[Any], labels: list[np.ndarray], probs: list[np.ndarray]) -> dict[str, np.ndarray]:
    """The schema ``_score_rows`` returns, for rows gathered from unordered batches."""
    canonical_idx = 6 if len(sample_buffer[0]) >= 7 else 5
    return {
        "row_ids": np.array([s[0] for s in sample_buffer], dtype=np.int64),
        "sha256": np.array([s[1] for s in sample_buffer]),
        "scores": np.array([s[3] for s in sample_buffer], dtype=np.int32),
        "labels": np.concatenate(labels).astype(np.int8),
        "logits": np.concatenate(probs).astype(np.float32),
        "canonical_shas": np.array([s[canonical_idx] or s[1] for s in sample_buffer]),
    }


def _save_part(path: Path, part: dict[str, np.ndarray]) -> None:
    """Store a partial score table with hashes as ASCII bytes (a quarter of the size)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    arrays = dict(part)
    for name in ("sha256", "canonical_shas"):
        try:
            arrays[name] = part[name].astype("S")
        except UnicodeEncodeError:
            pass
    np.savez(path, **arrays)


def _load_part(path: Path) -> dict[str, np.ndarray]:
    with np.load(path) as stored:
        part = {name: stored[name] for name in stored.files}
    for name in ("sha256", "canonical_shas"):
        if part[name].dtype.kind == "S":
            part[name] = part[name].astype(str)
    return part


def _iter_prefetched_unit_rows(
    units: list[tuple[tuple[str, ...], tuple[str, ...]]],
    db_path: Path | str,
    max_id: int,
    *,
    ahead: int = 2,
) -> Iterable[tuple[int, tuple[str, ...], tuple[str, ...], list[tuple[int, str, str, int, int, str]]]]:
    """Yield ``(index, file_types, unit_routes, rows)`` while prefetching upcoming corpus passes.

    Uses a single background thread (at most one extra DB connection and ``ahead``
    queued metadata lists) so slow corpus metadata scans overlap with worker scoring
    instead of idling the entire extraction pool between units.
    """
    if not units:
        return
    if ahead <= 0 or len(units) == 1:
        for index, (file_types, unit_routes) in enumerate(units):
            yield index, file_types, unit_routes, _fetch_route_rows(db_path, list(file_types), max_id)
        return
    depth = min(ahead + 1, len(units))
    with ThreadPoolExecutor(max_workers=1) as pool:
        queue: collections.deque = collections.deque()
        next_submit = 0
        while next_submit < depth:
            fts, routes = units[next_submit]
            queue.append((next_submit, fts, routes, pool.submit(_fetch_route_rows, db_path, list(fts), max_id)))
            next_submit += 1
        while queue:
            index, fts, routes, future = queue.popleft()
            rows = future.result()
            if next_submit < len(units):
                n_fts, n_routes = units[next_submit]
                queue.append((next_submit, n_fts, n_routes, pool.submit(_fetch_route_rows, db_path, list(n_fts), max_id)))
                next_submit += 1
            yield index, fts, routes, rows


def _score_units_with_shared_decode(
    args: argparse.Namespace,
    units: list[tuple[tuple[str, ...], tuple[str, ...]]],
    common: list[str],
    fold_roots: dict[int | None, dict[str, Path]],
    worker_pool: features.MetadataExtractionPool | None,
) -> None:
    """Score every route with each row fetched and parsed once for all routes that want it.

    A unit is a set of file types and the routes that all score them. Its rows are read
    once, extracted under each route's fold-specific spec, and predicted by that route's
    fold-specific bundle: the same bundle, spec and rows as scoring route by route, so the
    tables match; only the repeated fetch and parse of rows that several routes share goes
    away (2.4x over the current route set). A unit's partial scores are written to disk, and
    each route's table is assembled from its parts at the end, so memory stays at one
    unit's rows however many routes there are.
    """
    parts_dir = args.output_dir / ".parts"
    shutil.rmtree(parts_dir, ignore_errors=True)
    parts_by_route: dict[str, list[Path]] = {route: [] for route in common}
    started = time.monotonic()
    for index, file_types, unit_routes, rows in _iter_prefetched_unit_rows(units, args.db, args.max_id):
        if not rows:
            LOG.warning("unit %d: no rows match file_types=%s (routes %s)", index, file_types, unit_routes)
            continue
        fold_0, fold_1, test_rows = _split_by_fold(rows)
        LOG.info("unit %d/%d: %d rows (fold0=%d, fold1=%d, test=%d) of %d file types feed %d routes: %s",
                 index + 1, len(units), len(rows), len(fold_0), len(fold_1), len(test_rows),
                 len(file_types), len(unit_routes), ", ".join(unit_routes))
        groups: list[tuple[list, tuple]] = []
        ensembles: dict[tuple[str, int | None], Any] = {}
        for fold, subset in ((0, fold_0), (1, fold_1), (None, test_rows)):
            if not subset:
                continue
            jobs = []
            for route in unit_routes:
                bundle_dir = fold_roots[fold].get(route)
                if bundle_dir is None:
                    LOG.info("%s: %d test rows — no --prod-root for this route, skipping; "
                             "eval will see NaN test probs", route, len(subset))
                    continue
                spec_path = bundle_dir / "feature_spec.json"
                spec = features.FeatureSpec.load(spec_path)
                jobs.append(((route, fold), str(spec_path), spec.total_features,
                             _feature_settings(bundle_dir, spec)))
                ensembles[(route, fold)] = bundle.Ensemble.load_bundle(bundle_dir)
            if jobs:
                groups.append((subset, tuple(jobs)))
        buffers: dict[tuple[str, int | None], dict[str, list]] = {
            key: {"meta": [], "labels": [], "logits": []} for key in ensembles
        }
        totals = dict(fetch_sec=0., extract_sec=0., context_sec=0., predict_sec=0.)
        unit_started = time.monotonic()
        for key, batch_meta, x_matrix, y, stats in features.extract_labeled_metadata_multi_spec_unordered(
            args.db, groups, n_workers=args.workers, worker_pool=worker_pool,
        ):
            for name in ("fetch_sec", "extract_sec", "context_sec"):
                totals[name] += stats.get(name, 0.)
            predict_started = time.monotonic()
            probs = predict_logit(ensembles[key], x_matrix).astype(np.float32)
            totals["predict_sec"] += time.monotonic() - predict_started
            buffers[key]["meta"].extend(batch_meta)
            buffers[key]["labels"].append(y)
            buffers[key]["logits"].append(probs)
        for route in unit_routes:
            pieces = []
            for fold in (0, 1, None):
                buffer = buffers.get((route, fold))
                if buffer is None:
                    continue
                if not buffer["meta"]:
                    raise RuntimeError(f"{route} fold {fold}: feature extraction returned no rows for a unit of {len(rows)} rows")
                pieces.append(_compact_part(buffer["meta"], buffer["labels"], buffer["logits"]))
            if pieces:
                path = parts_dir / route / f"unit{index:03d}.npz"
                _save_part(path, _combine(pieces))
                parts_by_route[route].append(path)
        event("scoring.unit", "counts", unit=index, rows=len(rows), routes=len(unit_routes),
              wall_seconds=time.monotonic() - unit_started, **totals)
        LOG.info("unit %d/%d done in %.1fs (worker sums: fetch %.1fs, extract %.1fs, context %.1fs; predict %.1fs)",
                 index + 1, len(units), time.monotonic() - unit_started, totals["fetch_sec"],
                 totals["extract_sec"], totals["context_sec"], totals["predict_sec"])
        del buffers, ensembles, rows, fold_0, fold_1, test_rows, groups

    for route in common:
        paths = parts_by_route[route]
        if not paths:
            LOG.warning("%s: no rows scored", route)
            continue
        combined = _combine(_load_part(path) for path in paths)
        out_path = args.output_dir / route / "threshold_scores.npz"
        _write_route(out_path, combined, max_id_requested=args.max_id)
        n = int(len(combined["labels"]))
        n_mal = int(np.sum(combined["labels"] == 1)) if n else 0
        LOG.info("wrote %s: %d rows (%d malware, %d benign)", out_path, n, n_mal, n - n_mal)
        for path in paths:
            path.unlink()
    shutil.rmtree(parts_dir, ignore_errors=True)
    LOG.info("shared-decode scoring of %d routes took %.1fs", len(common), time.monotonic() - started)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Hopper DSN")
    parser.add_argument(
        "--fold-a-root",
        type=Path,
        required=True,
        help=(
            "Azoth tree trained with EXP_OOF_FOLD_EXCLUDE=0 (didn't see "
            "fold-0 rows; produces OOF predictions on them)."
        ),
    )
    parser.add_argument(
        "--fold-b-root",
        type=Path,
        required=True,
        help="Azoth tree trained with EXP_OOF_FOLD_EXCLUDE=1.",
    )
    parser.add_argument(
        "--prod-root",
        type=Path,
        default=None,
        help=(
            "Production single-fold azoth tree. When set, test-partition "
            "rows are scored with the production bundle and appended to "
            "each route's OOF threshold_scores.npz. Without this, test "
            "rows get no specialist score and the eval can't include "
            "their ensemble contribution. Set to the same tree the "
            "deploy pipeline uses."
        ),
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=Path("out/models/azoth/specialists.json"),
        help=(
            "Path to specialists.json — used to look up each route's "
            "file_types. Defaults to the production summary."
        ),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help=(
            "Directory under which per-route OOF score files are written: "
            "{output_dir}/filegroups/<name>/threshold_scores.npz and "
            "{output_dir}/filetypes/<name>/threshold_scores.npz."
        ),
    )
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--worker-pool", choices=("route", "persistent"), default="persistent",
                        help="Reuse extraction processes across routes and fold-specific specs.")
    parser.add_argument("--share-decode", action=argparse.BooleanOptionalAction,
                        default=os.getenv("AZOTH_OOF_SHARE_DECODE", "1") not in ("0", "false", "off", ""),
                        help="Fetch and parse each row once for every route that scores it "
                             "(AZOTH_OOF_SHARE_DECODE=0 scores route by route).")
    parser.add_argument("--max-id", type=int, default=0)
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        help=(
            "Only score these routes (repeatable). e.g. --only filetypes/pe "
            "--only filegroups/scripts. Default: every route present in "
            "both fold roots."
        ),
    )
    args = parser.parse_args()
    # Scoring workers are sized by the bulk of the pool, not the single largest worker:
    # a few archive-heavy batches otherwise hold the whole pool to a quarter of its
    # workers. The live memory admission still applies. Set to 1 for the old plan.
    os.environ.setdefault("COLLIMATOR_MEM_WORKER_QUANTILE", "0.9")
    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    fold_a_routes = _route_paths(args.fold_a_root)
    fold_b_routes = _route_paths(args.fold_b_root)
    prod_routes = _route_paths(args.prod_root) if args.prod_root else {}

    # Score the intersection — a route present in only one fold can't
    # contribute honest OOF in the missing-fold rows, so skip it loudly.
    common = sorted(set(fold_a_routes) & set(fold_b_routes))
    if args.only:
        wanted = set(args.only)
        common = [r for r in common if r in wanted]
        missing_requested = wanted - set(common)
        if missing_requested:
            LOG.warning(
                "requested routes missing from one of the fold roots: %s",
                sorted(missing_requested),
            )
    if not common:
        raise SystemExit(
            "no routes in common between fold-a-root and fold-b-root "
            f"({args.fold_a_root} ∩ {args.fold_b_root})",
        )

    route_file_types = _load_route_file_types(args.summary)
    # A route the prod run refused to emit (seed-health gate exhausted, or no
    # malware samples) is absent from the prod summary even when both folds
    # trained it. That refusal is the designed fallthrough — litmus routes
    # those files to the filegroup/general ensemble — so skip it loudly
    # rather than failing the whole pipeline.
    missing_summary = [r for r in common if r not in route_file_types]
    if missing_summary:
        LOG.warning(
            "routes absent from %s (prod refused to emit them); skipping: %s",
            args.summary,
            missing_summary,
        )
        common = [r for r in common if r in route_file_types]
    if not common:
        raise SystemExit(
            f"no routes left to score: every fold route is absent from {args.summary}",
        )

    LOG.info("scoring %d routes", len(common))
    pool_context = (features.MetadataExtractionPool(args.workers)
                    if args.worker_pool == "persistent" else nullcontext(None))
    units = _decode_sharing_units(common, route_file_types) if args.share_decode else None
    if args.share_decode and units is None:
        LOG.warning("file type spellings overlap between canonical names; scoring route by route")
    if units is not None:
        LOG.info("shared decode: %d routes in %d file-type units", len(common), len(units))
        with pool_context as worker_pool:
            _score_units_with_shared_decode(
                args, units, common,
                {0: fold_a_routes, 1: fold_b_routes, None: prod_routes}, worker_pool,
            )
        print(f"wrote {len(common)} route OOF score files under {args.output_dir}")
        return 0
    with pool_context as worker_pool:
        for route_name in common:
            file_types = route_file_types[route_name]
            rows = _fetch_route_rows(args.db, file_types, args.max_id)
            if not rows:
                LOG.warning("%s: no rows match file_types=%s", route_name, file_types)
                continue
            fold_0, fold_1, test_rows = _split_by_fold(rows)
            LOG.info(
                "%s: %d rows (fold0=%d, fold1=%d, test=%d) over %s",
                route_name, len(rows), len(fold_0), len(fold_1), len(test_rows), file_types,
            )

            # Matching specs can share mixed-fold batches. Otherwise keep
            # each fold's independently learned layout. Both paths extract
            # each row once per route; the fold partitions are disjoint.
            bundles_by_fold: dict[int | None, Path] = {}
            if fold_0:
                bundles_by_fold[0] = fold_a_routes[route_name]
            if fold_1:
                bundles_by_fold[1] = fold_b_routes[route_name]
            if test_rows and route_name in prod_routes:
                bundles_by_fold[None] = prod_routes[route_name]

            parts: list[dict[str, np.ndarray]] | None = None
            if len(bundles_by_fold) >= 2:
                LOG.info(
                    "%s: shared-extract path over %d folds (fold0=%d, fold1=%d, test=%d)",
                    route_name, len(bundles_by_fold),
                    len(fold_0), len(fold_1), len(test_rows),
                )
                parts = _score_route_shared_extract(
                    args.db,
                    fold_0 + fold_1 + test_rows,
                    bundles_by_fold,
                    workers=args.workers, worker_pool=worker_pool,
                )
            if parts is None:
                # Fallback: spec mismatch detected, or only one fold to score.
                parts = []
                if fold_0:
                    LOG.info("%s: scoring fold-0 rows with fold-A bundle", route_name)
                    parts.append(_score_rows(
                        args.db, fold_0, fold_a_routes[route_name], workers=args.workers, worker_pool=worker_pool,
                    ))
                if fold_1:
                    LOG.info("%s: scoring fold-1 rows with fold-B bundle", route_name)
                    parts.append(_score_rows(
                        args.db, fold_1, fold_b_routes[route_name], workers=args.workers, worker_pool=worker_pool,
                    ))
                if test_rows:
                    if route_name in prod_routes:
                        LOG.info("%s: scoring test rows with production bundle", route_name)
                        parts.append(_score_rows(
                            args.db, test_rows, prod_routes[route_name], workers=args.workers, worker_pool=worker_pool,
                        ))
                    else:
                        LOG.info(
                            "%s: %d test rows — no --prod-root for this route, skipping; "
                            "eval will see NaN test probs",
                            route_name, len(test_rows),
                        )
            elif test_rows and route_name not in prod_routes:
                LOG.info(
                    "%s: %d test rows — no --prod-root for this route, skipping; "
                    "eval will see NaN test probs",
                    route_name, len(test_rows),
                )
            combined = _combine(parts)

            out_path = args.output_dir / route_name / "threshold_scores.npz"
            _write_route(out_path, combined, max_id_requested=args.max_id)
            n = int(len(combined["labels"]))
            n_mal = int(np.sum(combined["labels"] == 1)) if n else 0
            n_ben = int(np.sum(combined["labels"] == 0)) if n else 0
            LOG.info(
                "wrote %s: %d rows (%d malware, %d benign)",
                out_path, n, n_mal, n_ben,
            )

    print(f"wrote {len(common)} route OOF score files under {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
