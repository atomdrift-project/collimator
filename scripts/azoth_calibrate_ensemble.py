#!/usr/bin/env python3
"""Calibrate routed azoth ensemble thresholds against the full corpus."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import logging
import math
import os
import platform
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np
import scipy.sparse as sp

from collimator import (
    artifact_features,
    bundle,
    cache_identity,
    data,
    export,
    features,
    policy,
    thresholds,
    versions,
)
from collimator.profiling import initialize_worker, timed
from collimator.corpus_snapshot import DATABASE_ENV, SNAPSHOT_ENV

sys.path.insert(0, str(Path(__file__).resolve().parent))
from azoth_specialist_suite import DEPLOYMENT_GROUPS, _temporary_feature_env  # noqa: E402

LOG = logging.getLogger("azoth_calibrate_ensemble")
_POPCOUNT8 = np.asarray([int(i).bit_count() for i in range(256)], dtype=np.uint8)


class _RowIndex:
    """Compact, shareable ID lookup; positions preserve the original score order."""

    def __init__(self, ids, positions):
        self.ids, self.positions = ids, positions

    def lookup(self, ids):
        ids = np.asarray(ids, dtype=np.int64)
        result = np.full(len(ids), -1, dtype=np.int64)
        if len(self.ids):
            slots = np.searchsorted(self.ids, ids)
            valid = slots < len(self.ids)
            valid[valid] &= self.ids[slots[valid]] == ids[valid]
            result[valid] = self.positions[slots[valid]]
        return result


@contextmanager
def _shared_row_index(row_ids, directory):
    """Pass two filenames to spawn workers, never a corpus-sized Python dict."""
    Path(directory).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="calibration-index-", dir=directory) as tmp:
        order = np.argsort(row_ids, kind="stable")
        sorted_ids = row_ids[order]
        if np.any(sorted_ids[1:] == sorted_ids[:-1]):
            raise ValueError("general score cache contains duplicate row IDs")
        paths = (str(Path(tmp) / "ids.npy"), str(Path(tmp) / "positions.npy"))
        np.save(paths[0], sorted_ids)
        np.save(paths[1], order.astype(np.int64, copy=False))
        del order, sorted_ids
        yield paths


def _open_row_index(paths):
    return _RowIndex(*(np.load(path, mmap_mode="r") for path in paths))


def _row_positions(row_index, ids):
    if isinstance(row_index, _RowIndex):
        return row_index.lookup(ids)
    return np.fromiter((row_index.get(int(rid), -1) for rid in ids), dtype=np.int64)


def _predict_matrix(clf, matrix, spec):
    # Route scores are log-odds (LEVEL_PLAN.md, Stage 2): the raw margin, combined across seeds in log space.
    if not spec.standardized:
        return clf.predict_logit(matrix).astype(np.float32)
    # standardize() densifies: bound it using exactly the ONNX prediction
    # chunk size so neither allocations nor floating reduction boundaries grow.
    from collimator.model import OnnxModel

    size = OnnxModel.dense_chunk_rows(matrix.shape[1])
    logits = np.empty(matrix.shape[0], dtype=np.float32)
    for start in range(0, len(logits), size):
        stop = min(start + size, len(logits))
        logits[start:stop] = clf.predict_logit(features.standardize(matrix[start:stop], spec))
    return logits


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _route_artifact_paths(output_dir: Path) -> list[Path]:
    """All artifact files that fingerprint a route's training output.

    For multi-seed bundles this is every ``models/seed_*.{txt,json}`` plus
    ``feature_spec.json``; for legacy single-model bundles it's
    ``model.{txt,json}`` plus ``feature_spec.json``. Returned in deterministic
    order so the hash is stable across runs.
    """
    spec = output_dir / "feature_spec.json"
    paths: list[Path] = []
    try:
        paths.extend(bundle.model_files(output_dir))
    except ValueError:
        # Ambiguous layouts get fingerprinted as legacy so a re-run will
        # propagate the broken state into the cache key and force re-derivation.
        for legacy in (output_dir / "model.txt", output_dir / "model.json"):
            if legacy.is_file():
                paths.append(legacy)
    if spec.is_file():
        paths.append(spec)
    return paths


def _hash_model_set(general_scores: Path, routes: list[dict[str, Any]]) -> str:
    h = hashlib.sha256()
    h.update(str(general_scores).encode())
    h.update(_file_sha256(general_scores).encode())
    for route in sorted(routes, key=lambda item: item["name"]):
        h.update(str(route["name"]).encode())
        output_dir = Path(route.get("output_dir", ""))
        for path in _route_artifact_paths(output_dir):
            h.update(path.name.encode())
            h.update(_file_sha256(path).encode())
    return h.hexdigest()


def _hash_route_artifacts(output_dir: Path) -> str:
    h = hashlib.sha256()
    for path in _route_artifact_paths(output_dir):
        h.update(path.name.encode())
        h.update(_file_sha256(path).encode())
    return h.hexdigest()


def _hash_ints(values: np.ndarray) -> str:
    contiguous = np.ascontiguousarray(values, dtype=np.int64)
    return hashlib.sha256(contiguous.view(np.uint8)).hexdigest()


def _shared_score_context(db_path, row_ids, labels, score_partitions):
    snapshot = os.environ.get(SNAPSHOT_ENV)
    if not data._is_pg(db_path) or not snapshot or os.environ.get(DATABASE_ENV) != str(db_path):
        raise ValueError("Shared route scores require one live exported PostgreSQL snapshot for this database")
    # Opening this connection also verifies that the exporter is still alive.
    # General's probabilities are independent of the specialist inputs.
    identity = {
        "schema": 1,
        "snapshot": snapshot,
        "database_revision": cache_identity.database_revision(db_path),
        "schema_name": data.HOPPER_SCHEMA,
        "host": platform.node(),
        "feature_revision": cache_identity.code_revision("features"),
        "inference_revision": cache_identity.code_revision("training"),
        "calibration": versions.CALIBRATION,
        "onnxruntime": version("onnxruntime"),
        "pipeline": cache_identity.pipeline_version(),
        "row_index": _hash_ints(row_ids),
        "labels": hashlib.sha256(np.asarray(labels, dtype=np.int8).tobytes()).hexdigest(),
        "partitions": score_partitions,
    }
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _materialize_score_cache(source: Path, destination: Path) -> None:
    """Install the verified NPZ in another bundle or the shared directory."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _route_cache_slug(route_name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", route_name).strip("_") or "route"


def _route_feature_cache_paths(
    cache_dir: Path,
    *,
    route_name: str,
    max_id: int,
    spec_hash: str,
    rows_hash: str,
) -> tuple[Path, Path]:
    stem = f"{_route_cache_slug(route_name)}-{max_id}-{spec_hash[:16]}-{rows_hash[:16]}"
    return cache_dir / f"{stem}.matrix.npz", cache_dir / f"{stem}.meta.json"


# A saved matrix at least this big is mapped from its file instead of loaded.
_MAP_CACHED_MATRIX_BYTES = int(float(os.getenv("COLLIMATOR_MAP_CACHED_MATRIX_GB", "8")) * 2**30)


def _load_route_feature_cache(
    cache_dir: Path | None,
    *,
    route_name: str,
    max_id: int,
    spec_hash: str,
    rows_hash: str,
    expected_rows: int,
    expected_features: int,
) -> tuple[sp.csr_matrix | None, float]:
    if cache_dir is None:
        return None, 0.0
    started = time.perf_counter()
    matrix_path, meta_path = _route_feature_cache_paths(
        cache_dir,
        route_name=route_name,
        max_id=max_id,
        spec_hash=spec_hash,
        rows_hash=rows_hash,
    )
    if not matrix_path.exists() or not meta_path.exists():
        return None, 0.0
    try:
        with open(meta_path) as f:
            meta = json.load(f)
        if (
            meta.get("route") != route_name
            or int(meta.get("max_id", -1)) != max_id
            or meta.get("feature_spec_hash") != spec_hash
            or meta.get("rows_hash") != rows_hash
            or int(meta.get("rows", -1)) != expected_rows
            or int(meta.get("features", -1)) != expected_features
        ):
            return None, time.perf_counter() - started
        if matrix_path.stat().st_size >= _MAP_CACHED_MATRIX_BYTES:
            # Too large to hold twice: read in place, so a fit can spill from it.
            from collimator.matrix_store import map_npz

            matrix = map_npz(matrix_path)
        else:
            matrix = sp.load_npz(matrix_path).tocsr()
        if matrix.shape != (expected_rows, expected_features):
            return None, time.perf_counter() - started
        LOG.info(
            "%s: loaded route feature matrix cache %s (%d rows, %d features, nnz=%d)",
            route_name,
            matrix_path,
            matrix.shape[0],
            matrix.shape[1],
            matrix.nnz,
        )
        return matrix, time.perf_counter() - started
    except Exception:
        LOG.warning("%s: failed to load route feature matrix cache", route_name, exc_info=True)
        return None, time.perf_counter() - started


def _save_route_feature_cache(
    cache_dir: Path | None,
    *,
    route_name: str,
    max_id: int,
    spec_hash: str,
    rows_hash: str,
    matrix: sp.csr_matrix,
) -> float:
    if cache_dir is None:
        return 0.0
    started = time.perf_counter()
    cache_dir.mkdir(parents=True, exist_ok=True)
    matrix_path, meta_path = _route_feature_cache_paths(
        cache_dir,
        route_name=route_name,
        max_id=max_id,
        spec_hash=spec_hash,
        rows_hash=rows_hash,
    )
    # Process-unique temp names. The cache dir is shared across concurrent
    # calibrate runs (autocollie-loop runs route experiments in parallel, and
    # every experiment's calibrate scores *all* routes — so the largest route,
    # PE, is written by several processes at once). A deterministic temp name
    # let the first writer's os.replace() consume the shared temp out from under
    # the others, crashing them with FileNotFoundError. The pid suffix keeps each
    # writer's temp private; os.replace stays atomic so the final file is sound.
    pid = os.getpid()
    tmp_matrix = matrix_path.with_name(matrix_path.name.removesuffix(".npz") + f".tmp.{pid}.npz")
    tmp_meta = meta_path.with_suffix(meta_path.suffix + f".tmp.{pid}")
    sp.save_npz(tmp_matrix, matrix, compressed=False)
    meta = {
        "route": route_name,
        "max_id": max_id,
        "feature_spec_hash": spec_hash,
        "rows_hash": rows_hash,
        "rows": int(matrix.shape[0]),
        "features": int(matrix.shape[1]),
        "nnz": int(matrix.nnz),
        "created_at": datetime.now(UTC).isoformat(),
    }
    with open(tmp_meta, "w") as f:
        json.dump(meta, f, indent=2, sort_keys=True)
        f.write("\n")
    tmp_matrix.replace(matrix_path)
    tmp_meta.replace(meta_path)
    LOG.info("%s: saved route feature matrix cache %s", route_name, matrix_path)
    return time.perf_counter() - started


def _route_artifacts_newer_than(path: Path, output_dir: Path) -> bool:
    try:
        cache_mtime = path.stat().st_mtime
    except FileNotFoundError:
        return True
    artifacts = _route_artifact_paths(output_dir)
    if not artifacts:
        # No model on disk at all; treat as fresher to force re-derivation
        # rather than silently trusting a stale cache.
        return True
    for artifact in artifacts:
        try:
            if artifact.stat().st_mtime > cache_mtime:
                return True
        except FileNotFoundError:
            return True
    return False


def _fetch_file_types(db_path: Path | str, row_ids: np.ndarray) -> dict[int, str]:
    """Return {row_id: canonical_file_type}. Each stored `file_type` is mapped
    to its canonical filefacts label via [data.route_filetype] — compression
    suffixes collapse onto the container (`tar.gz` → `tar`) AND historical
    spellings fold onto the filefacts form (`python-bytecode` →
    `python_bytecode`, `xlsx` → `ooxml`) — before it ever lands in the score
    table. Every downstream consumer (route discovery, specialist training,
    per-filetype metrics, scan route lookup) inherits the canonical form, so
    old and new spellings of one type train a single specialist named the way
    scan receives it from filefacts at runtime.

    One scan (data.fetch_file_types), not ~2,000 id-list lookups: the
    lookups took an hour of stage 7.
    """
    return {
        row_id: data.route_filetype(file_type)
        for row_id, file_type in data.fetch_file_types(db_path, row_ids.tolist()).items()
    }


def _fetch_rows(
    db_path: Path | str,
    *,
    file_types: list[str],
    max_id: int,
    partitions: tuple[str, ...] | None = None,
) -> list[tuple[int, int]]:
    """(row_id, label) of the usable labeled rows of a route, by id."""
    rows = data.stream_corpus(db_path, max_id=max_id, file_types=tuple(file_types), scores="none",
                              partitions=partitions)
    return [(row.row_id, row.label) for row in rows]


def _load_oof_route_scores(
    oof_path: Path,
    *,
    row_index: dict[int, int],
    route_label: str,
) -> tuple[np.ndarray, np.ndarray]:
    """Load a per-route OOF threshold_scores.npz produced by
    ``azoth_oof_score_routes.py`` and project it into score-table layout.

    Returns ``(indices, logits)``: ``indices`` are positions in the
    score-table row order; ``logits`` are the matching OOF-predicted
    probabilities. Rows present in the OOF file but missing from the
    score-table row index are dropped with a warning (they fell out of
    the corpus snapshot since OOF was computed).
    """
    cache = np.load(oof_path)
    row_ids = cache["row_ids"].astype(np.int64)
    logits = cache["logits"].astype(np.float32)
    indices: list[int] = []
    kept_logits: list[float] = []
    dropped = 0
    for row_id, prob in zip(row_ids.tolist(), logits.tolist(), strict=True):
        idx = row_index.get(int(row_id))
        if idx is None:
            dropped += 1
            continue
        indices.append(idx)
        kept_logits.append(prob)
    if dropped:
        LOG.warning(
            "%s: dropped %d OOF rows missing from current row index "
            "(corpus snapshot drift?)",
            route_label,
            dropped,
        )
    return (
        np.asarray(indices, dtype=np.int64),
        np.asarray(kept_logits, dtype=np.float32),
    )


def _score_route(
    db_path: Path | str,
    route: dict[str, Any],
    **options: Any,
) -> dict[str, Any]:
    """Replay the specialist's training feature settings, including in workers."""
    benchmark = Path(route["output_dir"]) / "benchmark.json"
    metadata = json.loads(benchmark.read_text()) if benchmark.exists() else route
    feature_env = metadata.get("feature_env", {})
    if not isinstance(feature_env, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in feature_env.items()
    ):
        raise ValueError(f"{benchmark}: invalid feature_env")
    if options.get("shared_score_cache_dir") is not None:
        # Corpus passes keyed by cutoff alone can predate the shared snapshot.
        # A saved model's training environment must never override that view.
        feature_env = {**feature_env, data.CORPUS_PASS_CACHE_ENV: "",
                       SNAPSHOT_ENV: os.environ[SNAPSHOT_ENV], DATABASE_ENV: os.environ[DATABASE_ENV]}
    with _temporary_feature_env(feature_env):
        return _score_route_impl(db_path, route, **options)


def _capture_row_fingerprints(db_path, rows):
    """Capture PostgreSQL report versions without fetching the report payloads.

    The selected label is part of the digest, exactly as in extraction. A zero
    digest denotes a missing report and is never eligible for paired reuse.
    """
    pg = data._is_pg(db_path)
    if not pg and not str(db_path).endswith(data.MIRROR_SUFFIX):
        return None
    # A mirror never changes, and has no xmin: its report digest is the version.
    query = ('SELECT s.id, s.xmin::text, v.digest FROM samples s '
             'JOIN verdicts v ON v.sample_id = s.id AND v.scanner_id = %s '
             'WHERE s.id = ANY(%s) AND v.detail IS NOT NULL') if pg else (
        "SELECT s.id, '', v.digest FROM samples s "
        'JOIN verdicts v ON v.sample_id = s.id AND v.scanner_id = ? '
        'WHERE s.id IN (SELECT value FROM json_each(?)) AND v.detail IS NOT NULL')
    result = np.zeros(len(rows), dtype='V32')
    with data._connect(db_path, repeatable_read=True) as conn:
        for start in range(0, len(rows), 2000):
            selected = rows[start:start + 2000]
            positions = {int(rid): (start + i, int(label))
                         for i, (rid, label) in enumerate(selected)}
            # A report is a verdict row of the scanner (the samples row no longer carries one); the
            # verdict's digest is part of the version so a re-run report changes the fingerprint.
            versions = conn.execute(query, (data.ATOMSCAN, list(positions) if pg else json.dumps(list(positions))))
            for rid, version, digest in versions:
                position, label = positions[int(rid)]
                result[position] = np.void(cache_identity.evaluation_row_digest(
                    [int(rid), version, bytes(digest).hex() if digest is not None else None,
                     {0: 'good', 1: 'bad'}[label]]))
    return result


def _score_audit_fields(db_path, rows, before, output_dir):
    if before is None:
        return {}
    after = _capture_row_fingerprints(db_path, rows)
    stable = (before == after) & (before != np.void(bytes(32)))
    changed = int((~stable).sum())
    if changed:
        LOG.warning('%s: %d scoring rows changed version or disappeared; '
                    'excluded from future matched-score reuse', output_dir, changed)
    return {
        'audit_row_ids': np.asarray([rid for rid, _ in rows], dtype=np.int64),
        'audit_labels': np.asarray([label for _, label in rows], dtype=np.int8),
        'audit_fingerprints': before,
        'audit_stable_rows': stable,
        'audit_model_revision': np.asarray(cache_identity.model_revision(output_dir)),
        'audit_spec_revision': np.asarray(_file_sha256(output_dir / 'feature_spec.json')),
        'audit_feature_revision': np.asarray(cache_identity.code_revision('features')),
        'audit_feature_config': np.asarray(json.dumps(
            asdict(features.feature_config_from_env()), sort_keys=True, default=sorted)),
    }


# Rows the live database deleted between taking a route's row list and fetching their
# reports. Extraction skips them; a few per route is routine on a long run, a large
# share means the wrong database or a mass deletion.
_MAX_ROWS_DELETED_DURING_EXTRACTION = 0.001


def _align_to_extracted_rows(route_name, rows, indices, before, kept_chunks, matrix_labels):
    """Drop the rows extraction skipped, so scores line up with the matrix.

    ``kept_chunks`` holds the ids the extractor actually produced, in order. The
    matrix rows must be exactly that ordered subset of ``rows`` or the scores would
    be attributed to the wrong samples, so anything else still refuses.
    """
    kept = np.concatenate(kept_chunks) if kept_chunks else np.zeros(0, dtype=np.int64)
    ids = np.fromiter((rid for rid, _label in rows), dtype=np.int64, count=len(rows))
    mask = np.isin(ids, kept)
    labels = np.asarray([label for _rid, label in rows], dtype=np.float32)
    if (len(kept) != len(matrix_labels) or int(mask.sum()) != len(kept)
            or not np.array_equal(ids[mask], kept)
            or not np.array_equal(labels[mask], np.asarray(matrix_labels))):
        raise ValueError(f"{route_name}: extracted rows are not an ordered subset of the "
                         "requested rows; refusing misaligned scores")
    lost = len(rows) - len(kept)
    if lost > _MAX_ROWS_DELETED_DURING_EXTRACTION * len(rows):
        raise ValueError(f"{route_name}: {lost} of {len(rows)} rows vanished during extraction")
    LOG.warning("%s: %d of %d rows were deleted from the database during extraction; "
                "scoring the %d that remain", route_name, lost, len(rows), len(kept))
    return ([row for row, keep in zip(rows, mask, strict=True) if keep], indices[mask],
            None if before is None else before[mask])


def _score_route_impl(
    db_path: Path | str,
    route: dict[str, Any],
    *,
    row_index: dict[int, int] | _RowIndex,
    max_id: int,
    workers: int,
    refresh: bool,
    refresh_routes: set[str],
    feature_cache_dir: Path | None,
    oof_route_scores_dir: Path | None = None,
    cache_context: str | None = None,
    score_partitions: tuple[str, ...] | None = None,
    shared_score_cache_dir: Path | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    output_dir = Path(route["output_dir"])
    cache_path = output_dir / "calibration_scores.npz"

    if oof_route_scores_dir is not None:
        raise ValueError("OOF scores belong to different models; calibrate production models on dev")
    # Indices refer to this exact row order. Include code and corpus identity
    # so relabels, report updates, and feature changes invalidate both caches.
    score_identity = cache_context or hashlib.sha256((
        cache_identity.pinned_corpus_identity(db_path) + cache_identity.pipeline_version()
        + _hash_ints(row_index.ids if isinstance(row_index, _RowIndex)
                     else np.fromiter(row_index, dtype=np.int64))
        + _hash_ints(row_index.positions if isinstance(row_index, _RowIndex)
                     else np.fromiter(row_index.values(), dtype=np.int64))
    ).encode()).hexdigest()
    # Feature toggles change values even when the column layout is unchanged.
    # Include the effective configuration in both score and matrix identities.
    score_identity = hashlib.sha256((score_identity + json.dumps(
        asdict(features.feature_config_from_env()), sort_keys=True, default=sorted,
    )).encode()).hexdigest()
    if shared_score_cache_dir is not None:
        if not cache_context:
            raise ValueError("Shared route scores require a snapshot-bound cache context")
        scope = json.dumps((route["route"], sorted(route["file_types"]),
                            os.getenv("COLLIMATOR_ONNX_THREADS", "8"),
                            os.getenv("COLLIMATOR_ONNX_PROJECT_INPUT", "1")))
        score_identity = hashlib.sha256((score_identity + scope).encode()).hexdigest()
    artifact_hash = _hash_route_artifacts(output_dir)
    route_hash = hashlib.sha256((artifact_hash + score_identity).encode()).hexdigest()
    shared_path = (shared_score_cache_dir / f"{route_hash}-{max_id}.npz"
                   if shared_score_cache_dir is not None else None)
    force_refresh = refresh or route["route"] in refresh_routes or route["name"] in refresh_routes
    if not force_refresh:
        for source in (cache_path, shared_path):
            if source is None or not source.is_file():
                continue
            with np.load(source, allow_pickle=False) as cache:
                if ("route_hash" not in cache.files or str(cache["route_hash"]) != route_hash
                        or "max_id" not in cache.files or int(cache["max_id"]) != max_id):
                    LOG.info("%s: score identity changed in %s", route["route"], source)
                    continue
                result = {"name": route["route"], "kind": route["kind"],
                          "file_types": route["file_types"], "output_dir": str(output_dir),
                          "indices": cache["indices"].astype(np.int64), "logits": cache["logits"].astype(np.float32)}
            if source == shared_path and source != cache_path:
                _materialize_score_cache(source, cache_path)
            LOG.info("%s: using verified cached scores from %s", route["route"], source)
            return result

    t0 = time.perf_counter()
    rows_all = _fetch_rows(db_path, file_types=route["file_types"], max_id=max_id, partitions=score_partitions)
    fetch_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    positions = _row_positions(row_index, [rid for rid, _ in rows_all])
    rows = [row for row, pos in zip(rows_all, positions, strict=True) if pos >= 0]
    indices = positions[positions >= 0]
    filter_s = time.perf_counter() - t0
    skipped = len(rows_all) - len(rows)
    del rows_all, positions
    if skipped:
        LOG.warning(
            "%s: skipped %d rows absent from general score cache",
            route["route"],
            skipped,
        )
    t0 = time.perf_counter()
    spec_path = output_dir / "feature_spec.json"
    spec_hash = hashlib.sha256((_file_sha256(spec_path) + score_identity).encode()).hexdigest()
    spec = features.FeatureSpec.load(spec_path)
    # ``Ensemble`` averages across all members of a multi-seed bundle; for the
    # legacy single-model layout it's a length-1 ensemble whose ``predict_proba``
    # is byte-equivalent to the pre-item-A path.
    clf = bundle.Ensemble.load_bundle(output_dir)
    load_s = time.perf_counter() - t0
    row_ids = np.asarray([row_id for row_id, _label in rows], dtype=np.int64)
    rows_hash = _hash_ints(row_ids)
    before_fingerprints = None
    t0 = time.perf_counter()
    # NPZ matrix caches inflate into anonymous memory. Keep them for small
    # routes; large routes use reclaimable mmap CSR arrays instead.
    matrix_cache_dir = feature_cache_dir if len(rows) <= 50000 else None
    x_matrix, feature_cache_read_s = _load_route_feature_cache(
        matrix_cache_dir,
        route_name=route["route"],
        max_id=max_id,
        spec_hash=spec_hash,
        rows_hash=rows_hash,
        expected_rows=len(rows),
        expected_features=spec.total_features,
    )
    feature_cache_write_s = 0.0
    if x_matrix is None:
        from collimator.matrix_store import MatrixWriter

        # Bracket fresh extraction/prediction with version reads. Unchanged
        # xmin binds scores to those report versions. A legacy matrix cache
        # lacks row-version evidence, so it does not receive this audit claim.
        before_fingerprints = _capture_row_fingerprints(db_path, rows)
        writer = MatrixWriter(os.getenv("COLLIMATOR_MATRIX_DISK_DIR",
                                        "out/cache/matrix-scratch"), spec.total_features)
        progress_at = time.perf_counter()
        kept_chunks: list[np.ndarray] = []
        try:
            for block, block_labels in features.extract_labeled_from_db_batches(
                db_path, rows, spec, n_workers=workers, kept_ids=kept_chunks,
            ):
                writer.append(block, block_labels)
                now = time.perf_counter()
                if now - progress_at >= 30:
                    LOG.info("%s: extraction progress %d/%d rows (%.1f%%), "
                             "%d nnz, %.2f GiB written, %.1f rows/s; last_row_id=%d",
                             route["route"], writer.rows, len(rows),
                             100 * writer.rows / max(1, len(rows)), writer.nnz,
                             (12 * writer.nnz + 12 * writer.rows + 8) / 2**30,
                             writer.rows / max(now - t0, 1e-9), rows[writer.rows - 1][0])
                    progress_at = now
            extract_s = time.perf_counter() - t0
            t0 = time.perf_counter()
            x_matrix, matrix_labels = writer.finish()
            matrix_s = time.perf_counter() - t0
        finally:
            writer.close()
        if x_matrix.shape[0] != len(rows):
            rows, indices, before_fingerprints = _align_to_extracted_rows(
                route["route"], rows, indices, before_fingerprints, kept_chunks, matrix_labels)
        else:
            # A matrix missing deleted rows must not be cached under the full row list.
            feature_cache_write_s = _save_route_feature_cache(
                matrix_cache_dir,
                route_name=route["route"],
                max_id=max_id,
                spec_hash=spec_hash,
                rows_hash=rows_hash,
                matrix=x_matrix,
            )
    else:
        extract_s = 0.0
        matrix_s = 0.0
    t0 = time.perf_counter()
    logits = _predict_matrix(clf, x_matrix, spec)
    predict_s = time.perf_counter() - t0
    audit_fields = _score_audit_fields(db_path, rows, before_fingerprints, output_dir)
    if _hash_route_artifacts(output_dir) != artifact_hash:
        raise ValueError(f'{output_dir}: model artifacts changed during calibration scoring')
    t0 = time.perf_counter()
    temporary = cache_path.with_name(f"{cache_path.stem}.tmp.{os.getpid()}.npz")
    np.savez_compressed(
        temporary,
        indices=indices,
        logits=logits.astype(np.float32),
        route_hash=np.asarray(route_hash),
        max_id=np.asarray(max_id, dtype=np.int64),
        **audit_fields,
    )
    os.replace(temporary, cache_path)
    if shared_path is not None and shared_path != cache_path:
        _materialize_score_cache(cache_path, shared_path)
    write_s = time.perf_counter() - t0
    LOG.info(
        "%s: refreshed %d rows in %.1fs "
        "(fetch %.1fs, filter %.1fs, load %.1fs, extract %.1fs, matrix %.1fs, predict %.1fs, write %.1fs; "
        "feature_cache_read %.1fs, feature_cache_write %.1fs; features=%d nnz=%d)",
        route["route"],
        len(rows),
        time.perf_counter() - started,
        fetch_s,
        filter_s,
        load_s,
        extract_s,
        matrix_s,
        predict_s,
        write_s,
        feature_cache_read_s,
        feature_cache_write_s,
        spec.total_features,
        x_matrix.nnz,
    )
    return {
        "name": route["route"],
        "kind": route["kind"],
        "file_types": route["file_types"],
        "output_dir": str(output_dir),
        "indices": indices,
        "logits": logits.astype(np.float32),
    }


def _budget(n_benign: int, target_per_million: float) -> int:
    return thresholds.resolution_adjusted_fp_budget(n_benign, target_per_million * 100.0)


def _candidate_thresholds(
    labels: np.ndarray,
    indices: np.ndarray,
    logits: np.ndarray,
    *,
    max_fp: int,
    n_rows: int | None = None,
    empty_bits: np.ndarray | None = None,
) -> list[dict[str, float | int | None]]:
    if n_rows is None:
        n_rows = len(labels)
    if empty_bits is None:
        empty_bits = np.packbits(np.zeros(n_rows, dtype=bool))
    candidates: list[dict[str, Any]] = [
        {"threshold": None, "fp": 0, "tp": 0, "hit_bits": empty_bits},
    ]
    if len(indices) == 0:
        return candidates
    y = labels[indices]
    order = np.argsort(-logits, kind="mergesort")
    sorted_p = logits[order]
    sorted_y = y[order]
    tp_cum = np.cumsum(sorted_y == 1)
    fp_cum = np.cumsum(sorted_y == 0)
    best_by_fp: dict[int, dict[str, float | int]] = {}
    hit = np.zeros(n_rows, dtype=bool)
    pos = 0
    while pos < len(sorted_p):
        threshold = sorted_p[pos]
        end = pos
        while end + 1 < len(sorted_p) and sorted_p[end + 1] == threshold:
            end += 1
        hit[indices[order[pos : end + 1]]] = True
        fp = int(fp_cum[end])
        if fp > max_fp:
            break
        tp = int(tp_cum[end])
        old = best_by_fp.get(fp)
        if old is None or int(old["tp"]) <= tp:
            best_by_fp[fp] = {
                "threshold": float(threshold),
                "fp": fp,
                "tp": tp,
                "hit_bits": np.packbits(hit),
            }
        pos = end + 1
    candidates.extend(best_by_fp[fp] for fp in sorted(best_by_fp))
    return candidates


# Shared standalone calibration curve. Final routed policies can select other
# cuts under the same L-1 count allowance. Keep the private alias used by
# azoth_route_policy_search.
_quantile_severity_threshold = thresholds.quantile_severity_threshold

# --- Route admission --------------------------------------------------------
#
# A route ships only where it is beneficial. Same spirit as the 50-benign
# cutoff below it: don't emit a model we can't justify. This is the ONLY gate
# that sees filegroups — the conversion-time weakness gate
# (`route_prune.weak_filetype_specialists`) walks filetypes exclusively.
#
# The motivating case is a SATURATED route — one that scores benign files at
# the p=1.0 ceiling. Such a route has no dial: no threshold separates its top
# benigns from malware, so it is either off or spending its entire ceiling mass
# at once. On 2026-08-04 nine of them together put a floor of 2,016 false
# positives under the whole fleet, which is why L0 through L70 all realized the
# same FP count — three decades of dial that moved 227 FP on top of an
# immovable 2,016. filetypes/svg was the extreme: 353,179 benign files fired to
# catch 59 malicious ones.
#
# Deliberately NOT a saturation test. Saturation is a symptom; "does this route
# earn its keep" is the question, and some saturated routes are real detectors
# (png caught 494 with 171 FP). Judging them on marginal contribution keeps
# those and drops the rest, and it does so per level — a route too expensive at
# L25 can still be admitted at L5000, where the budget affords it.
#
# The comparison is against what would cover the file anyway. `general` scores
# every row and the filegroups cover most of the rest, so dropping a specialist
# degrades to them rather than to nothing.
_SPECIALIST_MIN_MARGINAL_TP_PER_FP = 1.0


def _is_backstop_route(name: str, kind: str | None) -> bool:
    """True for the one route that must never be gated out.

    `general` scores every row in the corpus, so gating it would leave files
    with nothing scoring them at all — a different and worse failure than an
    unhelpful specialist.

    Filegroups are NOT exempt, though they were until 2026-08-04. The original
    reasoning — "the filegroups are the fallback for their filetypes" — is
    wrong: general is already behind them, so a filegroup is never the last
    line of defence. Exempting them meant nothing checked them at all, because
    the conversion-time weakness gate (`route_prune.weak_filetype_specialists`)
    only walks `per_filetype_metrics["filetypes"]`. filegroups/media, trained
    that day at 0.4627 ROC-AUC and 0.0850 average precision — at or below a
    coin flip, i.e. actively misleading — would have shipped unexamined.
    """
    return name == "general"


def _clopper_pearson_fp_per_million_upper(
    x: int, n: int, *, alpha: float = 0.05,
) -> float:
    """One-sided 1−α Clopper-Pearson upper bound on the per-sample FP rate
    given x observed FPs in n benign samples, expressed as FP per million.

    Used to translate dev-observed FP counts into honest deployment FP/M
    bounds. Reflects the binomial sampling uncertainty in the observed FP
    fraction. The classic "rule of three" emerges as the x=0 case:
    upper bound ≈ 3/n × 10⁶ for large n.

    For x=0 and n=150,000 at α=0.05, this returns ~20 FP/M — the volume
    floor for our dev partition. Below this floor, no threshold can claim
    a deployment FP rate at 95% confidence.
    """
    if n <= 0:
        return float("inf")
    if x < 0 or x > n:
        raise ValueError(f"x={x} not in [0, n={n}]")
    if x == n:
        return 1_000_000.0
    import scipy.stats  # noqa: PLC0415
    upper = float(scipy.stats.beta.isf(alpha, x + 1, n - x))
    return upper * 1_000_000.0


def _max_dev_fp_for_target(
    target_per_million: float, n_benign: int, *, alpha: float = 0.05,
) -> tuple[int, bool]:
    """Largest dev FP count whose CP upper-bound projects to ≤ target FP/M.

    Returns (max_fp, below_resolution). ``below_resolution`` is True iff
    even x=0 dev FPs in n_benign already projects to a CP upper bound
    above the target — i.e., no threshold satisfies the constraint at the
    chosen confidence level. In that case the caller should fall back to
    the loosest empirical threshold producing zero dev FPs and surface
    the actual upper bound instead of pretending to hit the target.

    With n_benign=150k at α=0.05 and α=0.05, the boundary q below which
    everything is below-resolution is approximately 3/150k × 10⁶ = 20 FP/M.
    """
    if n_benign <= 0:
        return 0, True
    # Below-resolution check: x=0 already over budget.
    upper_x0 = _clopper_pearson_fp_per_million_upper(0, n_benign, alpha=alpha)
    if upper_x0 > target_per_million:
        return 0, True
    # Binary search for max x in [0, n_benign] s.t. upper(x) <= target.
    lo, hi = 0, n_benign
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if _clopper_pearson_fp_per_million_upper(mid, n_benign, alpha=alpha) <= target_per_million:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return best, False


def _count_masked_bits(bits: np.ndarray, mask_bits: np.ndarray) -> int:
    return int(_POPCOUNT8[np.bitwise_and(bits, mask_bits)].sum(dtype=np.uint64))


def _hit_mask(
    n_rows: int,
    indices: np.ndarray,
    logits: np.ndarray,
    threshold: float | None,
) -> np.ndarray:
    hit = np.zeros(n_rows, dtype=bool)
    if threshold is None:
        return hit
    hit[indices[logits >= threshold]] = True
    return hit


def _union_bits(
    active: dict[str, dict[str, Any]],
    *,
    empty_bits: np.ndarray,
    replace_name: str | None = None,
    replacement: dict[str, Any] | None = None,
) -> np.ndarray:
    out = empty_bits.copy()
    names = set(active)
    if replace_name is not None and replacement is not None and replacement["threshold"] is not None:
        names.add(replace_name)
    for name in names:
        candidate = replacement if name == replace_name and replacement is not None else active.get(name)
        if candidate is None or candidate["threshold"] is None:
            continue
        np.bitwise_or(out, candidate["hit_bits"], out=out)
    return out


def _prepare_calibration(
    labels: np.ndarray,
    route_scores: list[dict[str, Any]],
    *,
    max_fp: int,
) -> dict[str, Any]:
    n_rows = len(labels)
    benign = labels == 0
    malware = labels == 1
    empty_bits = np.packbits(np.zeros(n_rows, dtype=bool))
    candidates = {
        route["name"]: _candidate_thresholds(
            labels,
            route["indices"],
            route["logits"],
            max_fp=max_fp,
            n_rows=n_rows,
            empty_bits=empty_bits,
        )
        for route in route_scores
    }
    return {
        "n_rows": n_rows,
        "benign": benign,
        "malware": malware,
        "n_benign": int(np.sum(benign)),
        "n_malware": int(np.sum(malware)),
        "empty_bits": empty_bits,
        "benign_bits": np.packbits(benign),
        "malware_bits": np.packbits(malware),
        "candidates": candidates,
    }


def _calibrate_one(
    labels: np.ndarray,
    route_scores: list[dict[str, Any]],
    *,
    target_per_million: float,
    prepared: dict[str, Any] | None = None,  # noqa: ARG001 - kept for API stability
) -> dict[str, Any]:
    """Derive per-route severity-tier thresholds at ``target_per_million``.

    The legacy ``target_per_million`` argument encodes displayed level L/100.
    Positive L has allowance 1 + (L-1)*N_benign/1e8; L0 is the separate
    zero-observed-FP case. The shared curve interpolates observed benign
    order-statistic anchors in log-rate/logit-score space and extrapolates
    its strict tail. It does not fit a generalized-Pareto distribution.

    These are per-route anchors across the configured level grid. The final
    routed policy search chooses shared-budget decisions separately; these
    standalone thresholds are not additive FP credits or population guarantees.

    Returns the same dict shape the legacy FP-budget search emitted so the
    rest of the pipeline (cards, route_policies.json, runtime config) keeps
    its current schema; ``below_resolution`` and ``cp_floor_per_million``
    survive as informational annotations on the chosen threshold rather
    than as gates on candidate selection.
    """
    n_rows = int(len(labels))
    benign = labels == 0
    malware = labels == 1
    n_benign = int(np.sum(benign))
    n_malware = int(np.sum(malware))
    cp_floor_per_million = _clopper_pearson_fp_per_million_upper(0, n_benign, alpha=0.05) \
        if n_benign else math.nan
    _, below_resolution = _max_dev_fp_for_target(target_per_million, n_benign, alpha=0.05) \
        if n_benign else (0, True)

    selected: dict[str, float] = {}
    diagnostics: dict[str, Any] = {}
    union_hit = np.zeros(n_rows, dtype=bool)

    # PASS 1 — every route's candidate threshold and the rows it would fire on.
    # Admission is decided afterwards, because whether a specialist is worth
    # having depends on what the rest of the ensemble already covers.
    candidates: list[dict[str, Any]] = []
    for route in route_scores:
        name = route["name"]
        indices = np.asarray(route["indices"], dtype=np.int64)
        logits = np.asarray(route["logits"], dtype=np.float64)
        n_route = int(len(indices))
        if n_route == 0:
            diagnostics[name] = {
                "kind": route.get("kind"),
                "rows": 0,
                "selected": False,
                "reason": "no rows",
                "selected_threshold": None,
                "standalone": {"threshold": None, "tp": 0, "fp": 0},
            }
            continue
        valid = ~np.isnan(logits)
        route_labels = labels[indices]
        benign_mask = valid & (route_labels == 0)
        malware_mask = valid & (route_labels == 1)
        benign_logits = logits[benign_mask]
        if len(benign_logits) < 50:
            diagnostics[name] = {
                "kind": route.get("kind"),
                "rows": n_route,
                "selected": False,
                "reason": "too few benigns to derive a quantile",
                "selected_threshold": None,
                "standalone": {"threshold": None, "tp": 0, "fp": 0},
            }
            continue
        threshold, method = _quantile_severity_threshold(benign_logits, target_per_million)
        if threshold is None:
            diagnostics[name] = {
                "kind": route.get("kind"),
                "rows": n_route,
                "selected": False,
                "reason": "quantile derivation failed",
                "selected_threshold": None,
                "standalone": {"threshold": None, "tp": 0, "fp": 0},
            }
            continue
        hit_local = (logits >= threshold) & valid
        candidates.append({
            "name": name,
            "kind": route.get("kind"),
            "rows": n_route,
            "threshold": float(threshold),
            "method": method,
            "hit_rows": indices[hit_local],
            "tp": int(np.sum(hit_local & malware_mask)),
            "fp": int(np.sum(hit_local & benign_mask)),
        })

    # PASS 2 — the fallback: what still covers a file if its route is dropped.
    # `general` carries every row, so it alone is the real counterfactual — not
    # an approximation of one. It is also the only route never gated.
    fallback_hit = np.zeros(n_rows, dtype=bool)
    for cand in candidates:
        if _is_backstop_route(cand["name"], cand["kind"]):
            fallback_hit[cand["hit_rows"]] = True

    # PASS 3 — admit. A route earns its place at this level only if it finds
    # malware general misses, at least as often as it raises false alarms
    # general would not have raised. Filegroups face this too; see
    # `_is_backstop_route` for why they are not exempt.
    for cand in candidates:
        name = cand["name"]
        row = {
            "kind": cand["kind"],
            "rows": cand["rows"],
            "method": cand["method"],
            "standalone": {
                "threshold": cand["threshold"],
                "tp": cand["tp"],
                "fp": cand["fp"],
            },
        }
        if _is_backstop_route(name, cand["kind"]):
            marginal_tp = marginal_fp = None
            admit = True
        else:
            fresh = cand["hit_rows"][~fallback_hit[cand["hit_rows"]]]
            fresh_labels = labels[fresh]
            marginal_tp = int(np.sum(fresh_labels == 1))
            marginal_fp = int(np.sum(fresh_labels == 0))
            admit = marginal_tp >= _SPECIALIST_MIN_MARGINAL_TP_PER_FP * marginal_fp
        row["marginal"] = {"tp": marginal_tp, "fp": marginal_fp}
        if not admit:
            row["selected"] = False
            row["selected_threshold"] = None
            row["reason"] = (
                f"not beneficial: {marginal_tp} new TP vs {marginal_fp} new FP "
                f"over the general/filegroup fallback"
            )
            diagnostics[name] = row
            continue
        selected[name] = cand["threshold"]
        union_hit[cand["hit_rows"]] = True
        row["selected"] = True
        row["selected_threshold"] = cand["threshold"]
        diagnostics[name] = row

    tp = int(np.sum(union_hit & malware))
    fp = int(np.sum(union_hit & benign))
    return {
        "target_per_million": float(target_per_million),
        "below_resolution": bool(below_resolution),
        "cp_floor_per_million": float(cp_floor_per_million),
        "thresholds": selected,
        "diagnostics": diagnostics,
        "tp": tp,
        "fp": fp,
        "tn": n_benign - fp,
        "fn": n_malware - tp,
        "recall": float(tp / n_malware) if n_malware else math.nan,
        "precision": float(tp / max(tp + fp, 1)),
        "fp_per_100M": float(fp * 100_000_000.0 / n_benign) if n_benign else math.nan,
    }


def _apply_mask_to_routes(
    route_scores: list[dict[str, Any]],
    mask: np.ndarray,
) -> list[dict[str, Any]]:
    """Rebuild route_scores so each route's indices/logits cover only mask=True
    rows, with indices remapped to positions in the masked label array.

    Used to restrict calibration internals (isotonic fit, threshold search,
    test eval) to a partition while leaving the score_table written over the
    full labeled corpus — downstream tools (route_diagnostics, policy_search,
    global_policy_metrics) need full coverage to compute deployment-time
    FP/M against the real benign denominator.
    """
    if mask.dtype != bool:
        mask = mask.astype(bool)
    cumsum = np.cumsum(mask.astype(np.int64)) - 1
    out: list[dict[str, Any]] = []
    for r in route_scores:
        idx = np.asarray(r["indices"], dtype=np.int64)
        keep = mask[idx]
        new_indices = cumsum[idx[keep]].astype(np.int64)
        new_logits = np.asarray(r["logits"])[keep]
        out.append({**r, "indices": new_indices, "logits": new_logits})
    return out


def _evaluate_thresholds_at_level(
    labels: np.ndarray,
    route_scores: list[dict[str, Any]],
    *,
    thresholds_for_level: dict[str, float],
    target_per_million: float,
) -> dict[str, Any]:
    """Apply already-chosen thresholds to (possibly different) labels+scores.

    Mirrors _calibrate_one's return shape but does no fitting or search.
    Use for "fit on dev, evaluate on test" scoring: thresholds come from a
    prior dev run; labels and logits come from the test partition.

    Routes named in thresholds_for_level but missing from route_scores are
    skipped (they were deployed but their model isn't present in this
    invocation, e.g. a specialist whose feature spec wasn't built).
    """
    n_rows = len(labels)
    benign_bits = np.packbits(labels == 0)
    malware_bits = np.packbits(labels == 1)
    n_benign = int(np.sum(labels == 0))
    n_malware = int(np.sum(labels == 1))
    by_name = {route["name"]: route for route in route_scores}
    selected: dict[str, float | None] = {route["name"]: None for route in route_scores}
    union = np.zeros_like(benign_bits)
    diagnostics: dict[str, Any] = {}
    for name, threshold in thresholds_for_level.items():
        route = by_name.get(name)
        if route is None or threshold is None:
            continue
        selected[name] = float(threshold)
        hit = _hit_mask(n_rows, route["indices"], route["logits"], float(threshold))
        union = np.bitwise_or(union, np.packbits(hit))
        # Per-route standalone counts (no union across routes).
        standalone_tp = _count_masked_bits(np.packbits(hit), malware_bits)
        standalone_fp = _count_masked_bits(np.packbits(hit), benign_bits)
        diagnostics[name] = {
            "kind": route.get("kind"),
            "rows": int(len(route["indices"])),
            "selected": True,
            "selected_threshold": float(threshold),
            "standalone": {
                "threshold": float(threshold),
                "tp": int(standalone_tp),
                "fp": int(standalone_fp),
            },
            "best_marginal": {"threshold": float(threshold), "inc_tp": 0, "inc_fp": 0,
                              "tp": int(standalone_tp), "fp": int(standalone_fp)},
        }
    tp = _count_masked_bits(union, malware_bits)
    fp = _count_masked_bits(union, benign_bits)
    return {
        "target_per_million": float(target_per_million),
        "budget": _budget(n_benign, target_per_million),
        "thresholds": {n: t for n, t in selected.items() if t is not None},
        "diagnostics": diagnostics,
        "tp": tp,
        "fp": fp,
        "tn": n_benign - fp,
        "fn": n_malware - tp,
        "recall": float(tp / n_malware) if n_malware else math.nan,
        "precision": float(tp / max(tp + fp, 1)),
        "fp_per_100M": float(fp * 100_000_000.0 / n_benign) if n_benign else math.nan,
    }


def _load_routes(summary_path: Path) -> list[dict[str, Any]]:
    # Residual buckets cleave can't characterize coherently (see
    # azoth_specialist_suite.RESIDUAL_FILETYPES). Older bundles may
    # still carry trained specialist artifacts on disk for these; skip
    # them here so they don't enter the route list, regardless of what
    # specialists.json says.
    residual_filetypes = {"unknown", "data"}
    with open(summary_path) as f:
        summary = json.load(f)
    root = summary_path.parent
    routes: list[dict[str, Any]] = []
    for item in summary["results"]:
        if item.get("error") or item.get("kind") not in {"filegroup", "filetype"}:
            continue
        if item.get("kind") == "filetype" and item.get("name") in residual_filetypes:
            continue
        route = (
            f"filegroups/{item['name']}"
            if item["kind"] == "filegroup"
            else f"filetypes/{item['name']}"
        )
        route_dir = root / route
        # No model on disk → not a deployable route. This covers routes
        # training deliberately refused to emit (constant predictors) as
        # well as partial/legacy bundles. Dropping it here keeps it out of
        # config.json so litmus routes those files to the filegroup/general
        # ensemble (absent specialists are droppable on the loader side).
        if not (bundle.has_model(route_dir) and (route_dir / "feature_spec.json").exists()):
            LOG.info("skipping route %s: no model on disk", route)
            continue
        # Degenerate (constant-predictor) routes carry no signal. Drop them
        # so they never enter config.json — the stager copies per config, so
        # this keeps them out of the entire deploy; litmus routes those files
        # to the filegroup/general ensemble.
        if export.route_model_is_degenerate(route_dir):
            LOG.info("skipping route %s: constant-predictor model (no split learned)", route)
            continue
        normalized = {**item, "route": route, "output_dir": str(route_dir)}
        if item["kind"] == "filetype":
            normalized["file_types"] = list(data.expand_route_filetypes(
                tuple(item.get("file_types", [])) + (item["name"],)))
        routes.append(normalized)
    return routes


def _filetype_to_group() -> dict[str, str]:
    out: dict[str, str] = {}
    for group, file_types in DEPLOYMENT_GROUPS.items():
        for file_type in file_types:
            out[file_type] = group
    return out


def _sha_bucket(canonical_sha: object) -> int:
    """The byte that picks a row's partition (collimator.data.partition_of).

    A row without a usable hash gets 255, a train bucket: outside test and
    dev, as the DB-side partition query treats a NULL canonical_sha256.
    """
    try:
        return int(str(canonical_sha)[-2:], 16)
    except ValueError:
        return 255


def _write_score_table(
    path: Path,
    *,
    row_ids: np.ndarray,
    labels: np.ndarray,
    file_types: np.ndarray,
    file_groups: np.ndarray,
    route_scores: list[dict[str, Any]],
    sha_buckets: np.ndarray | None = None,
) -> str:
    names = np.asarray([route["name"] for route in route_scores])
    kinds = np.asarray([route["kind"] for route in route_scores])
    scores = np.full((len(route_scores), len(row_ids)), np.nan, dtype=np.float32)
    for idx, route in enumerate(route_scores):
        scores[idx, route["indices"]] = route["logits"]
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write via a process-unique temp + os.replace. np.savez_compressed
    # streams a zip straight to the target, so a killed/overlapping writer (the
    # autocollie loop runs calibrate concurrently) would leave a truncated .npz
    # that crashes every downstream reader with EOFError. The pid suffix keeps
    # the temp private; os.replace makes the final file appear all-at-once.
    tmp = path.with_name(path.name.removesuffix(".npz") + f".tmp.{os.getpid()}.npz")
    np.savez_compressed(
        tmp,
        row_ids=row_ids,
        labels=labels,
        file_types=file_types,
        file_groups=file_groups,
        route_names=names,
        route_kinds=kinds,
        **{policy.SCORE_KEY: scores},
        score_space=np.asarray("raw"),
        # Last byte of each row's canonical sha: its test/dev/train bucket
        # (collimator.data.partition_of). Lets readers partition without a
        # 19M-row canonical_sha256 query against the DB.
        **({"sha_bucket": sha_buckets} if sha_buckets is not None else {}),
    )
    os.replace(tmp, path)
    return _file_sha256(path)


@timed("calibration.evaluate_captured")
def _evaluate_captured_scores(args, routes) -> int:
    """Evaluate frozen dev thresholds on the test rows captured in that run.

    The dev pass already scores every partition. Re-reading live reports here
    wastes a second extraction pass and can mix new inputs with old labels.
    Bind reuse to the exact table, general cache, models and feature specs.
    """
    prior = json.loads(Path(args.apply_thresholds_from).read_text())
    if prior.get("fit_partition") != "dev" or prior.get("score_space") != "raw":
        raise ValueError("test evaluation requires thresholds fitted on dev production scores")
    if prior.get("score_table_hash") != _file_sha256(args.score_table):
        raise ValueError("score table changed since calibration; recalibrate")
    expected = {"general", *(route["route"] for route in routes)}
    records = prior.get("models", [])
    if len(records) != len(expected) or {r["route"] for r in records} != expected:
        raise ValueError("route set changed since calibration; recalibrate")
    model_routes = []
    for record in records:
        directory = args.azoth_root / record["route"]
        if (record.get("model_revision") != cache_identity.model_revision(directory)
                or record.get("spec_revision") != _file_sha256(directory / "feature_spec.json")):
            raise ValueError(f"{record['route']}: models or features changed since calibration")
        model_routes.append({"name": record["route"], "output_dir": str(directory)})
    if prior.get("model_set_hash") != _hash_model_set(args.general_scores, model_routes):
        raise ValueError("general scores or model set changed since calibration; recalibrate")
    with np.load(args.score_table, allow_pickle=False) as table:
        if str(table["score_space"]) != "raw":
            raise ValueError("test evaluation requires raw production scores")
        names = table["route_names"].tolist()
        if len(names) != len(expected) or set(names) != expected:
            raise ValueError("score table route set differs from calibration")
        selected = (dict(table) if args.partition == "all"
                    else policy.partition_table(table, args.partition))
    eval_labels = selected["labels"]
    if not len(eval_labels):
        raise ValueError(f"no rows in partition '{args.partition}'")
    eval_route_scores = []
    for name, scores in zip(names, policy.table_logits(selected), strict=True):
        indices = np.flatnonzero(np.isfinite(scores))
        eval_route_scores.append({"name": name, "indices": indices, "logits": scores[indices]})
    LOG.info("evaluating %d captured %s rows; score-table and model identities verified",
             len(eval_labels), args.partition)
    prior_levels = prior.get("levels", [])
    if not prior_levels:
        raise SystemExit(
            f"--apply-thresholds-from {args.apply_thresholds_from} has no "
            "levels; was the dev calibration completed?",
        )
    eval_levels: list[dict[str, Any]] = []
    for prior_level in prior_levels:
        level_id = int(prior_level["level"])
        hostile = _evaluate_thresholds_at_level(
            eval_labels, eval_route_scores,
            thresholds_for_level=prior_level["hostile"].get("thresholds", {}),
            target_per_million=float(prior_level["hostile"]["target_per_million"]),
        )
        # Carry through the dev-side resolution flags. These are
        # properties of the threshold-fit data, not of test eval — we
        # propagate them so cards rendered from test_metrics.json can
        # mark "below resolution" rows transparently.
        sev_src = prior_level["hostile"]
        if "below_resolution" in sev_src:
            hostile["below_resolution"] = bool(sev_src["below_resolution"])
        if "cp_floor_per_million" in sev_src:
            hostile["cp_floor_per_million"] = float(sev_src["cp_floor_per_million"])
        LOG.info(
            "L%d on %s: hostile recall=%.2f%% fp=%d (FP/100M=%.2f)",
            level_id, args.partition,
            hostile["recall"] * 100, hostile["fp"], hostile["fp_per_100M"],
        )
        eval_levels.append({"level": level_id, "hostile": hostile})
    metrics_path = args.azoth_root / f"{args.partition}_metrics.json"
    bundle.atomic_write_json(metrics_path, {
        "schema": "azoth.evaluation.v1",
        "timestamp": datetime.now(UTC).isoformat(),
        "applied_from": str(args.apply_thresholds_from),
        "partition": args.partition,
        "rows": int(eval_labels.size),
        "malware": int(np.sum(eval_labels == 1)),
        "benign": int(np.sum(eval_labels == 0)),
        "levels": eval_levels,
    })
    print(f"wrote {metrics_path}")
    return 0


_POOL_ROW_INDEX = None


def _score_pool_init(log_level: str, index_paths=None) -> None:
    global _POOL_ROW_INDEX
    from collimator.worker_guard import exit_with_parent
    exit_with_parent()
    if index_paths is not None:
        _POOL_ROW_INDEX = _open_row_index(index_paths)
    initialize_worker()
    logging.basicConfig(
        level=getattr(logging, log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@timed("calibration.score_route")
def _score_route_worker(job: dict[str, Any]) -> dict[str, Any]:
    return _score_route(
        job["db_path"],
        job["route"],
        row_index=job.get("row_index", _POOL_ROW_INDEX),
        max_id=job["max_id"],
        workers=job["workers"],
        refresh=job["refresh"],
        refresh_routes=job["refresh_routes"],
        feature_cache_dir=job["feature_cache_dir"],
        oof_route_scores_dir=job.get("oof_route_scores_dir"),
        cache_context=job.get("cache_context"),
        score_partitions=job.get("score_partitions"),
        shared_score_cache_dir=job.get("shared_score_cache_dir"),
    )


@contextmanager
def _scoring_threads():
    """Bound native pools before spawn imports; also limit this interpreter."""
    from threadpoolctl import threadpool_limits

    values = {name: "1" for name in (
        "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
    )}
    # Keep the inference default: ORT changes floating reduction order when
    # thread counts change. Bound concurrent routes, not prediction arithmetic.
    values["COLLIMATOR_ONNX_THREADS"] = os.getenv("COLLIMATOR_ONNX_THREADS", "8")
    previous = {name: os.environ.get(name) for name in values}
    os.environ.update(values)
    try:
        with threadpool_limits(limits=1):
            yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _run_score_jobs(jobs, row_ids, parallelism, log_level):
    """Bound job payloads, native threads, and report progress while waiting."""
    if not jobs:
        return []
    parallelism = max(1, min(parallelism, len(jobs)))
    scratch = os.getenv("COLLIMATOR_MATRIX_DISK_DIR", "out/cache/matrix-scratch")
    with _shared_row_index(row_ids, scratch) as paths, _scoring_threads():
        if parallelism == 1:
            index = _open_row_index(paths)
            results = []
            for job in jobs:
                LOG.info("scoring %s", job["route"]["route"])
                results.append(_score_route_worker(dict(job, row_index=index)))
            return results
        import multiprocessing

        results = [None] * len(jobs)
        LOG.info("scoring %d routes (parallelism=%d, shared row index, ONNX threads=%s)",
                 len(jobs), parallelism, os.environ["COLLIMATOR_ONNX_THREADS"])
        # Spawn avoids inherited BLAS/OpenMP locks. All workers map the same
        # two index files once; task messages contain only small metadata.
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=parallelism, mp_context=multiprocessing.get_context("spawn"),
            initializer=_score_pool_init, initargs=(log_level, paths),
        ) as pool:
            pending = {pool.submit(_score_route_worker, job): idx for idx, job in enumerate(jobs)}
            started = time.monotonic()
            while pending:
                done, _ = concurrent.futures.wait(
                    pending, timeout=30, return_when=concurrent.futures.FIRST_COMPLETED,
                )
                for future in done:
                    idx = pending.pop(future)
                    results[idx] = future.result()
                    LOG.info("scored %s (%d/%d routes)", jobs[idx]["route"]["route"],
                             len(jobs) - len(pending), len(jobs))
                if not done:
                    LOG.info("route scoring waiting: %d/%d complete, %.0fs elapsed",
                             len(jobs) - len(pending), len(jobs), time.monotonic() - started)
        return results


def _validate_general_scores(general_cache, general_dir: Path) -> None:
    """A one-seed or fold cache must never calibrate another ensemble."""
    expected = {"model_revision": cache_identity.model_revision(general_dir),
                "spec_revision": _file_sha256(general_dir / "feature_spec.json"),
                "score_space": "raw"}
    for name, value in expected.items():
        if name not in general_cache or str(general_cache[name]) != value:
            raise SystemExit(f"general score cache has wrong/missing {name}; regenerate with the production ensemble")


def _rescore_captured_route(args, routes, workers):
    """Replace one model's scores on the baseline's fixed calibration cohort."""
    baseline = args.baseline_bundle
    target = args.rescore_route
    prior = json.loads((baseline / "config.json").read_text())
    source = baseline / "score_table.npz"
    general_source = baseline / "general" / "threshold_scores.npz"
    if (baseline.resolve() == args.azoth_root.resolve()
            or source.resolve() == args.score_table.resolve()
            or (baseline / "config.json").resolve() == args.output.resolve()
            or general_source.resolve() == args.general_scores.resolve()):
        raise ValueError("candidate calibration needs a separate baseline bundle")
    if (prior.get("fit_partition") != "dev" or prior.get("score_space") != "raw"
            or prior.get("score_table_hash") != _file_sha256(source)):
        raise ValueError("candidate calibration requires the baseline's verified dev score table")
    corpus_id = cache_identity.pinned_corpus_identity(args.db)
    if prior.get("corpus_identity", corpus_id) != corpus_id:
        raise ValueError("candidate calibration database differs from the baseline corpus")
    pipeline = cache_identity.pipeline_version()
    if prior.get("scoring_pipeline_version", pipeline) != pipeline:
        raise ValueError("scoring pipeline changed; refresh the baseline before validating candidates")

    by_name = {route["route"]: route for route in routes}
    models = {row["route"]: row for row in prior["models"]}
    if models.keys() != (by_name.keys() | {"general"}) or target not in models:
        raise ValueError("single model validation requires the baseline route set and a target in it")
    baseline_routes = {route["route"]: route for route in _load_routes(baseline / "specialists.json")}
    for name, record in models.items():
        candidate_dir = args.azoth_root / name
        if name in by_name:
            before = baseline_routes.get(name)
            if before is None or set(by_name[name]["file_types"]) != set(before["file_types"]):
                raise ValueError(f"{name}: route scope changed; refresh the baseline")
        if name != target and (
            record["model_revision"] != cache_identity.model_revision(candidate_dir)
            or record["spec_revision"] != _file_sha256(candidate_dir / "feature_spec.json")
        ):
            raise ValueError(f"{name}: companion weights or features differ from the baseline")

    with np.load(source, allow_pickle=False) as archive:
        table = dict(archive)
    names = table["route_names"].tolist()
    if len(names) != len(models) or set(names) != models.keys() or str(table["score_space"]) != "raw":
        raise ValueError("baseline score table does not match its model manifest")
    row_ids, labels = table["row_ids"], table["labels"]
    buckets = table["sha_bucket"]
    route_position = names.index(target)
    target_scores = policy.table_logits(table)[route_position]
    indices = np.flatnonzero(np.isfinite(target_scores))
    indices = indices[np.argsort(row_ids[indices], kind="stable")]
    ids = row_ids[indices]
    max_id = int(prior["max_id"])
    if not len(ids) or max_id <= 0 or ids[-1] > max_id or np.any(ids[1:] == ids[:-1]):
        raise ValueError(f"{target}: invalid captured evaluation rows or corpus cutoff")

    # Validate live labels, type and partition on the captured rows. New
    # rows are evaluated by nightly when it builds the next baseline.
    rows = []
    retained = []
    file_types = table["file_types"]
    for start in range(0, len(ids), 50_000):
        batch_ids = ids[start:start + 50_000].tolist()
        metadata = data.selected_sample_metadata(args.db, batch_ids)
        for rid, index in zip(batch_ids, indices[start:start + len(batch_ids)], strict=True):
            sample = metadata.get(rid)
            if (sample is None or sample[1] != labels[index]
                    or data.route_filetype(sample[2]) != file_types[index]
                    or _sha_bucket(sample[0]) != buckets[index]):
                continue
            rows.append((rid, sample[1]))
            retained.append(index)
    if len(retained) != len(indices):
        LOG.warning("%s: excluding %d captured rows whose labels, types, or split changed",
                    target, len(indices) - len(retained))
    if not rows:
        raise ValueError(f"{target}: no unchanged captured rows remain")
    keep = np.zeros(len(row_ids), dtype=bool)
    keep[np.asarray(retained, dtype=np.int64)] = True
    for key in ("row_ids", "labels", "file_types", "file_groups", "sha_bucket"):
        table[key] = table[key][keep]
    table[policy.SCORE_KEY] = policy.table_logits(table)[:, keep]
    row_ids, labels = table["row_ids"], table["labels"]
    buckets, file_types = table["sha_bucket"], table["file_types"]
    indices = np.arange(len(row_ids), dtype=np.int64)
    target_scores = policy.table_logits(table)[route_position]
    ids = row_ids

    directory = args.azoth_root / target
    artifact_hash = _hash_route_artifacts(directory)
    spec = features.FeatureSpec.load(directory / "feature_spec.json")
    classifier = bundle.Ensemble.load_bundle(directory)
    environment = artifact_features.scoring_feature_env(directory, spec)
    LOG.info("rescoring %s on %d captured rows; reusing predictions for %d companion models",
             target, len(ids), len(models) - 1)
    kept = []
    offset = 0
    with artifact_features.temporary_feature_env(environment):
        for matrix, batch_labels in features.extract_labeled_from_db_batches(
            args.db, rows, spec, n_workers=workers, kept_ids=kept,
        ):
            batch_ids = kept.pop()
            end = offset + len(batch_ids)
            if (not np.array_equal(batch_ids, ids[offset:end])
                    or not np.array_equal(batch_labels, labels[indices[offset:end]])):
                raise ValueError(f"{target}: scoring rows changed during extraction; retry validation")
            logits = _predict_matrix(classifier, matrix, spec)
            if not np.isfinite(logits).all():
                raise ValueError(f"{target}: model returned nonfinite scores")
            target_scores[indices[offset:end]] = logits
            offset = end
            if offset == len(ids) or offset // 100_000 > (offset - len(batch_ids)) // 100_000:
                LOG.info("%s: scored %d/%d captured rows", target, offset, len(ids))
    if offset != len(ids):
        raise ValueError(f"{target}: extraction did not cover the full captured route")
    if _hash_route_artifacts(directory) != artifact_hash:
        raise ValueError(f"{target}: model artifacts changed during scoring")

    if target == "general":
        with np.load(general_source, allow_pickle=False) as cache:
            if (not np.array_equal(cache["row_ids"], row_ids)
                    or not np.array_equal(cache["labels"], labels)):
                raise ValueError("baseline General cache does not align with the score table")
            # The fixed cohort is deliberately distinct from a fresh corpus cache.
            metadata = {key: cache[key] for key in cache.files
                        if key not in {"score_identity", "logits", "model_revision", "spec_revision"}}
        temporary = args.general_scores.with_name(f".threshold_scores.{os.getpid()}.npz")
        try:
            np.savez(temporary, **metadata, logits=target_scores,
                     model_revision=cache_identity.model_revision(directory),
                     spec_revision=_file_sha256(directory / "feature_spec.json"))
            os.replace(temporary, args.general_scores)
        finally:
            temporary.unlink(missing_ok=True)
    else:
        if not args.general_scores.is_file():
            _materialize_score_cache(general_source, args.general_scores)
        with np.load(args.general_scores, allow_pickle=False) as cache:
            _validate_general_scores(cache, args.azoth_root / "general")
            if (not np.array_equal(cache["row_ids"], row_ids)
                    or not np.array_equal(cache["labels"], labels)
                    or not np.array_equal(cache["logits"], policy.table_logits(table)[names.index("general")])):
                raise ValueError("candidate General cache does not match the captured baseline")
        (directory / "calibration_scores.npz").unlink(missing_ok=True)

    route_scores = []
    for name, logits in zip(names, table.pop(policy.SCORE_KEY), strict=True):
        positions = np.flatnonzero(np.isfinite(logits))
        route_scores.append({"name": name, "kind": models[name]["kind"],
                             "output_dir": str(args.azoth_root / name),
                             "indices": positions, "logits": logits[positions]})
    return row_ids, labels, table["file_types"], table["file_groups"], buckets, max_id, route_scores


def _capture_full_bundle_scores(args, routes):
    general_cache = np.load(args.general_scores)
    _validate_general_scores(general_cache, args.azoth_root / "general")
    feature_cache_dir = None if str(args.feature_cache_dir).lower() == "none" else args.feature_cache_dir
    row_ids = general_cache["row_ids"].astype(np.int64)
    labels = general_cache["labels"].astype(np.int8)
    general_logits = general_cache["logits"].astype(np.float32)
    max_id = int(general_cache["corpus_requested_max_id"])
    if max_id <= 0:
        max_id = int(general_cache["corpus_max_row_id"])
    # A specialist can contribute scores only for rows in the General cache.
    # Skip unused partitions before loading report metadata. Legacy caches
    # without a declared partition scope still use the full metadata pass.
    score_partitions = (tuple(general_cache["score_partitions"].tolist())
                        if "score_partitions" in general_cache.files else None)
    shared_context = (_shared_score_context(args.db, row_ids, labels, score_partitions)
                      if args.shared_score_cache_dir is not None else None)

    # Partition handling. The score_table is always written over the FULL
    # labeled corpus so downstream tools (route_diagnostics, policy_search,
    # global_policy_metrics) can compute deployment-time FP/M against the
    # real benign denominator. The partition filter is applied DEEP — at the
    # isotonic-fit and threshold-search call sites — by restricting labels
    # and route_scores to mask=True rows. This separates score-table coverage
    # from calibration honesty: routes are scored on every row; calibrators
    # and L0..L9 thresholds only see the dev partition.
    if args.partition != "all":
        if "canonical_shas" not in general_cache.files:
            raise SystemExit(
                "general_scores cache lacks canonical_shas; rebuild it (e.g. via "
                "make thresholds-refresh) before calibrating with --partition="
                f"{args.partition}",
            )
        canonical_shas = general_cache["canonical_shas"]
        partition_mask = np.array(
            [data.partition_of(str(c)) == args.partition for c in canonical_shas],
            dtype=bool,
        )
        n_keep = int(np.sum(partition_mask))
        if n_keep == 0:
            raise SystemExit(f"no rows in partition '{args.partition}'")
        LOG.info(
            "partition '%s': %d of %d rows (%.1f%%) kept for fit/eval; score_table covers all %d",
            args.partition, n_keep, len(row_ids),
            100.0 * n_keep / max(len(row_ids), 1), len(row_ids),
        )
        # Unicode hashes can occupy several GiB; retain only the byte needed
        # by the score table, rather than reading and holding them twice.
        sha_buckets = np.fromiter(map(_sha_bucket, canonical_shas), dtype=np.uint8)
        del canonical_shas
    else:
        partition_mask = np.ones(len(row_ids), dtype=bool)
        sha_buckets = (np.fromiter(map(_sha_bucket, general_cache["canonical_shas"]), dtype=np.uint8)
                       if "canonical_shas" in general_cache.files else None)

    file_types_by_row = _fetch_file_types(args.db, row_ids)
    file_types = np.asarray(
        [file_types_by_row.get(int(row_id), "unknown") for row_id in row_ids],
    )
    observed_filetypes = dict(sorted(Counter(file_types_by_row.values()).items()))
    del file_types_by_row
    filetype_to_group = _filetype_to_group()
    file_groups = np.asarray([filetype_to_group.get(file_type, "") for file_type in file_types])
    route_scores = [
        {
            "name": "general",
            "kind": "general",
            "file_types": [],
            "output_dir": str(args.azoth_root / "general"),
            "indices": np.arange(len(row_ids), dtype=np.int64),
            "logits": general_logits,
        },
    ]
    refresh_routes = set(args.refresh_route)
    # Each extraction worker buffers reports even with disk-backed matrices.
    # Divide the resolved total worker budget across routes; workers=0 must
    # not accidentally give every route a full host-sized extraction pool.
    # Override the per-route cap via AZOTH_CALIBRATE_EXTRACT_WORKERS_MAX.
    requested_workers = features.resolve_worker_count(args.workers)
    ceiling = max(1, int(os.environ.get("AZOTH_CALIBRATE_EXTRACT_WORKERS_MAX", "16")))
    per_job = requested_workers // max(1, args.parallelism)
    extract_workers = max(1, min(per_job, ceiling))
    LOG.info("per-route extraction workers=%d (total requested=%d, parallelism=%d, ceiling=%d)",
             extract_workers, requested_workers, args.parallelism, ceiling)
    # Hash the shared corpus/order once, rather than duplicating multi-million
    # row arrays in every worker. The score file includes IDs and canonical groups.
    cache_context = shared_context
    if cache_context is None and routes:
        cache_context = hashlib.sha256((
            _file_sha256(args.general_scores) + cache_identity.pinned_corpus_identity(args.db)
            + cache_identity.pipeline_version()
        ).encode()).hexdigest()
    score_jobs = [
        {
            "db_path": args.db,
            "route": route,
            "max_id": max_id,
            "workers": extract_workers,
            "refresh": args.refresh,
            "refresh_routes": refresh_routes,
            "feature_cache_dir": feature_cache_dir,
            "oof_route_scores_dir": args.oof_route_scores_dir,
            "cache_context": cache_context,
            "score_partitions": score_partitions,
            "shared_score_cache_dir": args.shared_score_cache_dir,
        }
        for route in routes
    ]
    route_scores.extend(_run_score_jobs(score_jobs, row_ids, args.parallelism, args.log_level))

    return (row_ids, labels, file_types, file_groups, sha_buckets, max_id,
            route_scores, partition_mask, observed_filetypes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--azoth-root", type=Path, default=Path("out/models/azoth"))
    parser.add_argument("--summary", type=Path, default=Path("out/models/azoth/specialists.json"))
    parser.add_argument("--general-scores", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("out/models/azoth/config.json"))
    parser.add_argument(
        "--score-table",
        type=Path,
        default=Path("out/models/azoth/score_table.npz"),
    )
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--check-inputs-only", action="store_true", help="Check model provenance before expensive scoring")
    parser.add_argument("--rescore-route", help="Replace one model's scores on a baseline cohort")
    parser.add_argument("--baseline-bundle", type=Path, help="Trained bundle supplying captured companion scores")
    parser.add_argument(
        "--refresh-route",
        action="append",
        default=[],
        help="Force-refresh one route score cache, e.g. filetypes/python or python; repeatable",
    )
    parser.add_argument(
        "--skip-level-calibration",
        action="store_true",
        help="Write score_table/config targets, but skip fallback ensemble threshold search",
    )
    parser.add_argument(
        "--feature-cache-dir",
        type=Path,
        default=Path("out/cache/azoth-route-features"),
        help="Shared cache for extracted route feature matrices; use 'none' to disable",
    )
    parser.add_argument("--shared-score-cache-dir", type=Path,
                        help="Reuse exact specialist scores across bundles in the same exported database snapshot")
    parser.add_argument(
        "--oof-route-scores-dir",
        type=Path,
        default=None,
        help=("Obsolete: OOF scores are diagnostics; calibrate production ensembles on dev"),
    )
    parser.add_argument(
        "--partition",
        choices=("dev", "test", "all"),
        default="dev",
        help=(
            "Which partition to fit calibrators and report metrics on. 'dev' "
            "(default) is the held-out selection slice — calibrators and L0..L9 "
            "thresholds are fit honestly here. 'test' applies the existing bundle "
            "to the locked test slice for headline reporting (use with "
            "--apply-thresholds-from to skip fitting). 'all' is evaluation-only "
            "and also requires --apply-thresholds-from."
        ),
    )
    parser.add_argument(
        "--apply-thresholds-from",
        type=Path,
        default=None,
        help=(
            "Path to a config.json from a prior calibration run (typically the "
            "dev-fit one). When set, this invocation skips isotonic fitting and "
            "threshold search; it loads the per-level thresholds and applies "
            "them to the rows in --partition, writing a metrics-only artifact at "
            "{azoth_root}/{partition}_metrics.{json,md}. Standard config.json / "
            "score_table / route policies are NOT overwritten — those came from "
            "the dev fit and stay deployed."
        ),
    )
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument(
        "--parallelism",
        type=int,
        default=1,
        help=(
            "Score this many routes concurrently in worker processes. "
            "Default 1 (sequential). Bump to 2-3 to overlap feature "
            "extraction and prediction across routes; mind the same "
            "CPU/DB caveats as azoth_specialist_suite --parallelism."
        ),
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.partition != "dev" and args.apply_thresholds_from is None:
        parser.error("threshold fitting requires --partition dev; test is evaluation-only")
    if args.oof_route_scores_dir is not None:
        parser.error("OOF scores belong to different models; use production scores on dev")
    if bool(args.rescore_route) != bool(args.baseline_bundle):
        parser.error("--rescore-route and --baseline-bundle must be supplied together")
    if args.rescore_route and args.rescore_route.endswith("_frozen"):
        parser.error("frozen models are ineligible for single model calibration")
    if args.rescore_route and (args.refresh or args.refresh_route or args.shared_score_cache_dir):
        parser.error("single model calibration uses the baseline scores for companion models")
    general_dir = args.azoth_root / "general"
    cache_identity.require_reserved_dev(general_dir)
    if any(p.suffix != ".onnx" for p in bundle.model_files(general_dir)):
        raise ValueError("export general to ONNX before calibration")
    routes = list(_load_routes(args.summary))
    for route in routes:
        directory = Path(route["output_dir"])
        cache_identity.require_reserved_dev(directory)
        if any(p.suffix != ".onnx" for p in bundle.model_files(directory)):
            raise ValueError(f"export {route['route']} to ONNX before calibration")
    if args.check_inputs_only:
        return 0
    if args.apply_thresholds_from is not None:
        return _evaluate_captured_scores(args, routes)
    filetype_to_group = _filetype_to_group()
    if args.rescore_route:
        workers = min(features.resolve_worker_count(args.workers),
                      max(1, int(os.environ.get("AZOTH_CALIBRATE_EXTRACT_WORKERS_MAX", "16"))))
        for attempt in range(3):
            try:
                row_ids, labels, file_types, file_groups, sha_buckets, max_id, route_scores = (
                    _rescore_captured_route(args, routes, workers)
                )
                break
            except ValueError as exc:
                if "scoring rows changed during extraction" not in str(exc) or attempt == 2:
                    raise
                LOG.warning("%s: captured rows changed during extraction; refreshing the route cohort and retrying (%d/2)",
                            args.rescore_route, attempt + 1)
        partition_mask = (sha_buckets >= data.TEST_BUCKET_MAX) & (sha_buckets < data.DEV_BUCKET_MAX)
        if not partition_mask.any():
            raise ValueError("baseline has no captured dev rows")
        observed_filetypes = dict(sorted(Counter(file_types.tolist()).items()))
    else:
        (row_ids, labels, file_types, file_groups, sha_buckets, max_id,
         route_scores, partition_mask, observed_filetypes) = _capture_full_bundle_scores(args, routes)

    # Score table over the full labeled corpus — downstream tools need full
    # benign coverage to compute deployment-time FP/M.
    score_table_hash = _write_score_table(
        args.score_table,
        row_ids=row_ids,
        labels=labels,
        file_types=file_types,
        file_groups=file_groups,
        route_scores=route_scores,
        sha_buckets=sha_buckets,
    )
    # Calibrators and L0..L9 thresholds are fit on the partition subset
    # only — that's where the leakage protection lives. Score table above
    # is unaffected.
    fit_labels = labels[partition_mask]
    fit_route_scores = _apply_mask_to_routes(route_scores, partition_mask)
    # No per-route isotonic calibrator is emitted: it was decision-irrelevant
    # (monotonic; litmus mapped thresholds through it) and saturated the
    # upper score tail, which also collapsed the learned blend's logit inputs.
    # Deploy now runs on raw GBDT probabilities end to end — the level grids and
    # blends are fit on raw scores. See the project_calibrator_decision_irrelevant
    # memory. (litmus treats an absent calibrator.json as raw passthrough.)
    model_set_hash = _hash_model_set(args.general_scores, route_scores)
    levels: list[dict[str, Any]] = []
    if args.skip_level_calibration:
        n_benign = int(np.sum(fit_labels == 0))
        for target in thresholds.SEVERITY_LEVEL_TARGETS:
            level = int(target["level"])
            hostile_target = float(target["hostile_per_million"])
            levels.append(
                {
                    "level": level,
                    "hostile": {
                        "target_per_million": hostile_target,
                        "budget": _budget(n_benign, hostile_target),
                        "thresholds": {},
                        "diagnostics": {},
                        "tp": 0,
                        "fp": 0,
                        "tn": n_benign,
                        "fn": int(np.sum(fit_labels == 1)),
                        "recall": 0.0,
                        "precision": 0.0,
                        "fp_per_100M": 0.0,
                        "skipped": True,
                    },
                },
            )
        LOG.info("skipped fallback level calibration; wrote score table and policy targets only")
    else:
        for target in thresholds.SEVERITY_LEVEL_TARGETS:
            level = int(target["level"])
            hostile = _calibrate_one(
                fit_labels,
                fit_route_scores,
                target_per_million=float(target["hostile_per_million"]),
            )
            LOG.info(
                "L%d hostile recall=%.2f%% fp=%d",
                level,
                hostile["recall"] * 100,
                hostile["fp"],
            )
            levels.append({"level": level, "hostile": hostile})

    payload = {
        "timestamp": datetime.now(UTC).isoformat(),
        "schema": "azoth.routed_ensemble.v1",
        "cut_space": policy.CUT_SPACE,
        "max_id": max_id,
        "calibration_snapshot_id": max_id,
        "corpus_identity": cache_identity.pinned_corpus_identity(args.db),
        "scoring_pipeline_version": cache_identity.pipeline_version(),
        "score_table": str(args.score_table),
        "score_table_hash": score_table_hash,
        "model_set_hash": model_set_hash,
        "search": {
            "method": "skipped_score_table_only" if args.skip_level_calibration else "quantile_severity_v1",
            "objective": "per-route (1-q*1e-6) interpolated benign-score quantile; strict levels cluster at the 1-FP ceiling below resolution (no tail extrapolation)",
        },
        "rows": int(len(labels)),
        "malware": int(np.sum(labels == 1)),
        "benign": int(np.sum(labels == 0)),
        "fit_partition": args.partition,
        "score_space": "raw",
        "fit_rows": int(len(fit_labels)),
        "fit_malware": int(np.sum(fit_labels == 1)),
        "fit_benign": int(np.sum(fit_labels == 0)),
        "root": str(args.azoth_root),
        "filetype_to_group": filetype_to_group,
        "observed_filetypes": observed_filetypes,
        "models": [
            {
                "route": route["name"],
                "kind": route["kind"],
                "model_revision": cache_identity.model_revision(Path(route["output_dir"])),
                "spec_revision": _file_sha256(Path(route["output_dir"]) / "feature_spec.json"),
                "rows": int(len(route["indices"])),
            }
            for route in route_scores
        ],
        "levels": levels,
        # The deploy tuning goal prescribed BY THIS MODEL. collimator's single
        # knob (thresholds.DEFAULT_SEVERITY_LEVEL) is baked into the bundle here
        # so litmus and autocollie read the operating point from the model
        # config instead of mirroring a constant. litmus still honors an explicit
        # CLI level; this is only the default when none is requested. Consumers
        # fall back to their own const only for older configs lacking the field.
        "default_severity_level": int(thresholds.DEFAULT_SEVERITY_LEVEL),
    }
    # Atomic write: config.json is consumed by litmus, validate, deploy, etc.
    bundle.atomic_write_json(args.output, payload)
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
