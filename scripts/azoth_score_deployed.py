#!/usr/bin/env python3
"""Score the currently-deployed model for a route, cached by model identity.

Purpose
-------
Apples-to-apples baseline measurement for autocollie. When autocollie runs a
screen experiment, the candidate's metrics are computed on a small sampled
holdout of *today's* corpus. The natural baseline is "what would the
currently-deployed model score on the same rows?" — but recomputing that for
every screen is wasteful when the deployed model hasn't changed.

This script caches the deployed model's *per-row predictions* on the route's
SHA256-deterministic test partition slice, keyed by the deployed model's
sha256. Once the cache is warm, evaluating metrics on any subset of those
rows (e.g. the row IDs a screen actually held out) is a NumPy index +
arithmetic operation — milliseconds.

When a promote/redeploy changes the deployed model.txt, its sha256 changes
and the cache is naturally invalidated. The next score run repopulates.

CLI
---
::

    azoth_score_deployed.py --route filetypes/pe --db <DSN> \\
        --output /tmp/baseline.json [--row-ids-file /tmp/rows.txt]

When ``--row-ids-file`` is given, metrics are computed on the intersection of
the cache and the supplied row IDs. Without it, metrics are computed on the
full test partition slice — useful for periodic deploy-baseline reports.

Cache location: ``out/cache/autocollie-baseline/<route_slug>/<model_hash[:16]>.npz``
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import scipy.sparse as sp

# Reach src/ for collimator imports the way scripts/ normally does.
_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from collimator import bundle, cache_identity, data as collimator_data, features  # noqa: E402
from collimator.artifact_features import scoring_feature_env as _scoring_feature_env  # noqa: E402
from collimator.artifact_features import temporary_feature_env as _temporary_feature_env  # noqa: E402
from collimator.corpus_snapshot import frozen_corpus  # noqa: E402
from collimator import tail as _tail  # noqa: E402
from collimator.experiment import recall_at_per_100M  # noqa: E402
from collimator.filegroups import scoped_filegroup_filetypes  # noqa: E402

LOG = logging.getLogger("azoth_score_deployed")

DEFAULT_DEPLOY_ROOT = (
    Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
    / "litmus" / "models" / "azoth"
)
DEFAULT_CACHE_ROOT = Path("out/cache/autocollie-baseline")

# Bump when the cache layout changes incompatibly. Mismatching caches are
# invalidated on load and rebuilt from scratch.
CACHE_SCHEMA_VERSION = 2  # v2: labels are live-from-DB, not cached. Sidecar carries max_id.
FEATURE_ENVIRONMENT_CONTRACT = "artifact-feature-env-v1"
PILOT_REFERENCE_TAIL_SIZE = 50


def _resolve_route_dir(deploy_root: Path, route: str) -> Path:
    """``filetypes/pe`` → ``<deploy_root>/filetypes/pe``;
    ``general`` → ``<deploy_root>/general``."""
    if route == "general":
        return deploy_root / "general"
    if route.startswith(("filetypes/", "filegroups/")):
        return deploy_root / route
    raise SystemExit(f"invalid route name: {route!r}")


def _model_files(route_dir: Path) -> list[Path]:
    return bundle.model_files(route_dir)


def _deployed_model_hash(route_dir: Path) -> str:
    """Identity of every ensemble member, its feature layout and scoring settings."""
    h = hashlib.sha256()
    spec_path = route_dir / "feature_spec.json"
    h.update(FEATURE_ENVIRONMENT_CONTRACT.encode())
    h.update(cache_identity.model_revision(route_dir).encode())
    h.update(spec_path.read_bytes())
    env = _scoring_feature_env(route_dir, features.FeatureSpec.load(spec_path))
    h.update(json.dumps(env, sort_keys=True).encode())
    h.update(cache_identity.code_revision("features").encode())
    h.update(cache_identity.code_revision("training").encode())
    return h.hexdigest()


def _require_held_out(
    db: str, model_dir: Path, row_ids: list[int], *, row_keys: dict[int, str] | None = None,
) -> None:
    """Legacy models may use locked test rows; dev needs training provenance."""
    path = model_dir / "training_provenance.json"
    provenance = json.loads(path.read_text()) if path.exists() else {}
    dev_is_held_out = (
        provenance.get("training_partitions") == ["train"]
        and provenance.get("model_revision") == cache_identity.model_revision(model_dir)
    )
    keys = collimator_data.split_keys(db, row_ids) if row_keys is None else row_keys
    for split_key in keys.values():
        partition = collimator_data.partition_of(split_key)
        if partition == "train" or (partition == "dev" and not dev_is_held_out):
            raise ValueError("baseline training may include requested evaluation rows; retrain baseline with dev held out")
    if len(keys) != len(row_ids) or keys.keys() != set(row_ids):
        raise ValueError("evaluation rows were deleted, relabeled or skipped; rerun screening")


def _subset_cache_path(cache_root: Path, route: str, identity: str, revision: str) -> Path:
    key = hashlib.sha256((identity + revision).encode()).hexdigest()
    return cache_root / _route_slug(route) / f"subset_{key}.npz"


def _tail_pilot(args, row_ids: np.ndarray) -> tuple[np.ndarray, dict]:
    ids = row_ids.tolist()
    keys = collimator_data.split_keys(args.db, ids)
    if len(keys) != len(ids) or any(collimator_data.partition_of(key) != "dev" for key in keys.values()):
        raise ValueError("A tail-augmented pilot requires a fully labeled development cohort")
    labels = _fetch_labels(args.db, row_ids)
    if not np.isin(labels, [0, 1]).all() or not (labels == 1).any() or not (labels == 0).any():
        raise ValueError("A tail-augmented pilot requires usable rows from both classes")
    benign = np.flatnonzero(labels == 0)
    tails = []
    references = []
    for report in args.pilot_reference:
        reference = json.loads(report.read_text())
        if reference.get("route") != args.route or reference.get("held_out") is not True:
            raise ValueError(f"Pilot reference {report} must be held out on the same route")
        identity = reference["model_hash_used"]
        reference_revision = reference["evaluation_revision"]
        path = _subset_cache_path(args.cache_root, args.route, identity, reference_revision)
        with np.load(path, allow_pickle=False) as cached:
            scores = cached["probs"]
            if (not np.array_equal(cached["row_ids"], row_ids) or scores.shape != row_ids.shape
                    or not np.isfinite(scores).all()):
                raise ValueError(f"Pilot reference scores are incomplete or misaligned in {path}")
        order = np.argsort(-scores[benign], kind="stable")[:PILOT_REFERENCE_TAIL_SIZE]
        tails.append(benign[order])
        references.append({"model_hash": identity, "evaluation_revision": reference_revision})
    tail = np.unique(np.concatenate(tails))
    if len(tail) > args.pilot_benign_cap:
        raise ValueError(f"The {len(tail)} reference tail rows exceed the pilot's benign cap")
    other = benign[~np.isin(benign, tail)]
    random = np.random.default_rng(43).permutation(other)[:args.pilot_benign_cap - len(tail)]
    selected = np.sort(np.concatenate((np.flatnonzero(labels == 1), tail, random)))
    LOG.info("Development pilot: kept %d of %d benign rows, including %d from %d reference tails",
             len(tail) + len(random), len(benign), len(tail), len(references))
    # Reference evaluations bind the archived scores to the full roster. The
    # current report fingerprint is needed only for rows the pilot will score.
    return row_ids[selected], {
        "source_row_ids_sha256": hashlib.sha256(row_ids.astype("<i8", copy=False).tobytes()).hexdigest(),
        "source_benign": len(benign),
        "references": references, "reference_benign": len(tail), "seed": 43,
    }


def _score_subset(args, model_dir: Path, comparisons: list[tuple[Path, Path]] | None = None) -> int:
    ids = sorted({int(x) for x in args.row_ids_file.read_text().split()})
    if not ids:
        raise ValueError("evaluation row list is empty")
    targets = [(model_dir, args.output), *(comparisons or [])]
    if len({output.resolve() for _, output in targets}) != len(targets):
        raise ValueError("paired evaluation outputs must be distinct")
    row_ids = np.asarray(ids)
    with frozen_corpus(args.db) as snapshot:
        pilot = None
        if args.pilot_reference:
            row_ids, pilot = _tail_pilot(args, row_ids)
            ids = row_ids.tolist()
        # PostgreSQL workers and label reads import the same exported snapshot.
        has_pg_snapshot = bool(snapshot) and collimator_data._is_pg(args.db)
        row_keys = collimator_data.split_keys(args.db, ids) if has_pg_snapshot else None
        for directory, _ in targets:
            _require_held_out(args.db, directory, ids, row_keys=row_keys)
        revision = cache_identity.evaluation_revision(args.db, ids)
        groups = {}
        for directory, output in targets:
            identity = _deployed_model_hash(directory)
            path = _subset_cache_path(args.cache_root, args.route, identity, revision)
            group = output
            if has_pg_snapshot and len(targets) > 1 and not path.exists():
                spec_path = directory / "feature_spec.json"
                spec = features.FeatureSpec.load(spec_path)
                env = _scoring_feature_env(directory, spec)
                group = (hashlib.sha256(spec_path.read_bytes()).digest(), tuple(sorted(env.items())))
            groups.setdefault(group, []).append((directory, output, identity, path))
        for group in groups.values():
            # Hold at most one layout's matrix. Each model still predicts over
            # the same rows and batch boundaries as it would on its own.
            matrix = None
            for directory, output, identity, path in group:
                cached_predictions = path.exists()
                if cached_predictions:
                    with np.load(path, allow_pickle=False) as cached:
                        if not np.array_equal(cached["row_ids"], row_ids):
                            raise ValueError("cached evaluation row IDs disagree")
                        probs = cached["probs"]
                elif len(group) > 1:
                    clf = bundle.Ensemble.load_bundle(directory)
                    if matrix is None:
                        spec = features.FeatureSpec.load(directory / "feature_spec.json")
                        matrix = _extract_matrix(directory, args.db, ids, args.workers, spec)
                    probs = _predict_matrix(clf, matrix)
                    del clf
                else:
                    probs = _extract_and_predict(
                        route_dir=directory, db_path=args.db, row_ids=ids, workers=args.workers,
                    )
                metrics = _metrics(row_ids, probs, db_path=args.db, subset_ids=None)
                if not has_pg_snapshot and cache_identity.evaluation_revision(args.db, ids) != revision:
                    raise ValueError("evaluation rows changed during baseline scoring; retry")
                if metrics["n_rows"] != len(ids):
                    raise ValueError("baseline evaluation lost rows")
                if not cached_predictions:
                    _save_cache(path, row_ids, probs)
                metrics.update(held_out=True, evaluation_revision=revision, model_hash_used=identity, route=args.route,
                               feature_environment_contract=FEATURE_ENVIRONMENT_CONTRACT)
                if pilot is not None:
                    metrics.update(evaluation_scope="tail_augmented_dev_pilot", pilot=pilot)
                if output == args.output and getattr(args, "candidate_scores", None):
                    metrics["paired_tail_band"] = _paired_tail_band(args, row_ids, probs)
                bundle.atomic_write_json(output, _strip_nan(metrics))
    return 0


def _paired_tail_band(args, row_ids: np.ndarray, deployed: np.ndarray) -> dict[str, Any]:
    """Candidate minus deployed on the rows both scored, labelled with current labels."""
    with np.load(args.candidate_scores, allow_pickle=False) as data:
        cand_ids, cand_probs = data["row_ids"].astype(np.int64), data["probs"]
        operating = tuple(int(x) for x in data["operating_fprs"]) if "operating_fprs" in data else None
    if cand_ids.size == 0:
        return {"error": "candidate holdout is empty"}
    order = np.argsort(cand_ids)
    cand_ids, cand_probs = cand_ids[order], cand_probs[order]
    pos = np.searchsorted(cand_ids, row_ids)
    found = (pos < cand_ids.size) & (cand_ids[np.minimum(pos, cand_ids.size - 1)] == row_ids)
    labels = _fetch_labels(args.db, row_ids)
    keep = found & (labels >= 0)
    if not keep.size or not keep.all() or cand_ids.size != row_ids.size:
        return {"error": "candidate scores do not cover the identical labeled holdout"}
    if operating is not None and _tail.operating_levels(args.deploy_root / "config.json") != operating:
        return {"error": "paired baseline does not match the candidate's frozen incumbent FPR"}
    out = _tail.paired_bootstrap(labels[keep], cand_probs[pos[keep]], deployed[keep], operating=operating)
    out.update(rows=int(keep.sum()), rows_missing_from_candidate=int((~found).sum()))
    return out


def _route_slug(route: str) -> str:
    return route.replace("/", "_")


def _file_types_for_route(route: str, route_dir: Path, deploy_root: Path) -> list[str]:
    """A filetype route covers exactly one filetype. A filegroup route
    covers whatever filetypes are mapped to it in the deployed config. The
    ``general`` route covers every filetype — too broad for this script;
    callers should pass an explicit list via ``--file-type``."""
    if route.startswith("filetypes/"):
        return list(collimator_data.expand_route_filetypes((route.split("/", 1)[1],)))
    if route.startswith("filegroups/"):
        if filetypes := scoped_filegroup_filetypes().get(route):
            return list(filetypes)
        group = route.split("/", 1)[1]
        config_path = deploy_root / "config.json"
        if not config_path.is_file():
            raise SystemExit(
                f"{config_path} missing; cannot resolve filetypes for {route}"
            )
        with open(config_path) as f:
            config = json.load(f)
        mapping = config.get("filetype_to_group") or {}
        return sorted(ft for ft, g in mapping.items() if g == group)
    if route == "general":
        raise SystemExit(
            "general route covers all filetypes; pass --file-type explicitly",
        )
    raise SystemExit(f"unhandled route: {route}")


def _test_partition_row_ids(
    db_path: str,
    file_types: list[str],
    *,
    min_id_exclusive: int = 0,
) -> list[int]:
    """Test partition row IDs for the given filetypes — non-skip,
    SHA256 bucket < TEST_BUCKET_MAX. When ``min_id_exclusive`` > 0,
    only returns rows with ``id > min_id_exclusive`` (used for
    append-mode cache extension).

    Labels are NOT returned here. They're fetched live at metric time
    via ``_fetch_labels`` so the cache survives label corrections /
    reclassifications without producing stale comparisons.
    """
    return [
        row.row_id
        for row in collimator_data.stream_corpus(db_path, file_types=tuple(file_types), scores="none")
        if row.row_id > min_id_exclusive and collimator_data.is_test_sample(row.canonical_sha256)
    ]


def _fetch_labels(db_path: str, row_ids: np.ndarray) -> np.ndarray:
    """Fetch current labels (1=bad, 0=good) for ``row_ids`` from the DB,
    aligned to input order. Rows whose current label is neither 'bad'
    nor 'good' (relabelled to 'unknown', deleted, etc) get -1, and
    callers should drop them before computing metrics.

    Live-fetching labels closes a drift channel the previous cache
    layout left open: a cache populated months ago might hold a
    'bad' label that has since been corrected to 'good' (or vice
    versa), and the deployed-on-same-data metrics would silently
    score against stale truth. The probs themselves are a function
    of model bytes + row features, both stable, so they're safe to
    cache long-term.
    """
    n = int(row_ids.shape[0])
    if n == 0:
        return np.array([], dtype=np.int8)
    is_pg = collimator_data._is_pg(db_path)  # noqa: SLF001
    label_map: dict[int, int] = {}
    ids_int = [int(x) for x in row_ids.tolist()]
    with collimator_data._connect(db_path, repeatable_read=True) as conn:  # noqa: SLF001
        if is_pg:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, label FROM samples "
                    "WHERE id = ANY(%s) AND label IN ('bad','good')",
                    [ids_int],
                )
                for row_id, label in cur:
                    label_map[int(row_id)] = 1 if str(label) == "bad" else 0
        else:
            chunk = 5000
            for i in range(0, n, chunk):
                batch = ids_int[i : i + chunk]
                placeholders = ",".join("?" for _ in batch)
                for row_id, label in conn.execute(
                    f"SELECT id, label FROM samples "  # noqa: S608
                    f"WHERE id IN ({placeholders}) AND label IN ('bad','good')",
                    batch,
                ):
                    label_map[int(row_id)] = 1 if str(label) == "bad" else 0
    return np.asarray(
        [label_map.get(int(r), -1) for r in row_ids.tolist()],
        dtype=np.int8,
    )


def _db_max_test_partition_id(db_path: str, file_types: list[str]) -> int:
    """Return ``max(id)`` over test-partition rows for ``file_types``,
    or 0 if no rows match. Used to detect DB rollbacks (replica rebuild
    that restored an older snapshot, table truncate-and-restore, etc.):
    if the DB's current max is *less than* the sidecar's
    ``max_id_at_populate``, the cache references rows that no longer
    exist, and append-mode can't fix it — we must invalidate.

    Normally we'd retrain after such a reset (which would change the
    model hash and invalidate the cache anyway), but the check is
    near-free and turns a silent stale-cache failure into an obvious
    log line.
    """
    is_pg = collimator_data._is_pg(db_path)  # noqa: SLF001
    with collimator_data._connect(db_path, repeatable_read=True) as conn:  # noqa: SLF001
        if is_pg:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT max(id) FROM samples "
                    "WHERE label IN ('bad','good') AND file_type = ANY(%s)",
                    [file_types],
                )
                row = cur.fetchone()
                return int(row[0]) if row and row[0] is not None else 0
        placeholders = ",".join("?" for _ in file_types)
        row = conn.execute(
            f"SELECT max(id) FROM samples WHERE label IN ('bad','good') "  # noqa: S608
            f"AND file_type IN ({placeholders})",
            file_types,
        ).fetchone()
        return int(row[0]) if row and row[0] is not None else 0


def _sidecar_path(cache_path: Path) -> Path:
    return cache_path.with_suffix(".json")


def _load_sidecar(sidecar_path: Path) -> dict | None:
    if not sidecar_path.is_file():
        return None
    try:
        return json.loads(sidecar_path.read_text())
    except (OSError, ValueError):
        return None


def _save_sidecar(sidecar_path: Path, data: dict) -> None:
    sidecar_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = sidecar_path.parent / (sidecar_path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
    tmp.rename(sidecar_path)


def _save_cache(cache_path: Path, row_ids: np.ndarray, probs: np.ndarray) -> None:
    """Atomic write of a v2 cache file: (row_ids, probs) only — labels
    are pulled live at metric time. ``np.savez`` auto-appends '.npz'
    to string/path arguments, so write to a file handle to force the
    exact tmp filename, then rename onto the final path.
    """
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.parent / (cache_path.name + ".tmp")
    with open(tmp, "wb") as f:
        np.savez(f, row_ids=row_ids, probs=probs)
    tmp.rename(cache_path)


def _strip_nan(value):
    """Recursively replace non-finite floats with None so the output is
    standards-compliant JSON. Mirrors the helper used in other azoth
    scripts (azoth_specialist_suite, compute_routed_metrics) — same
    rationale: Go's strict JSON parser rejects literal NaN/Infinity.
    """
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, dict):
        return {k: _strip_nan(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_nan(v) for v in value]
    return value


def _is_v2_cache(npz: np.lib.npyio.NpzFile) -> bool:
    """v1 caches carry a 'labels' array; v2 does not. Used to detect
    old-schema caches and force a fresh populate."""
    return "labels" not in npz.files


def _extract_and_predict(
    *,
    route_dir: Path,
    db_path: str,
    row_ids: list[int],
    workers: int,
) -> np.ndarray:
    """Feature-extract + predict for a list of row IDs. Labels are
    not relevant here (predictions are label-independent); we pass
    dummy zeros to ``extract_labeled_from_db_batches`` and discard the
    label array."""
    if not row_ids:
        return np.array([], dtype=np.float32)
    spec_path = route_dir / "feature_spec.json"
    if not spec_path.is_file():
        raise SystemExit(f"{spec_path} missing; cannot score deployed model")
    spec = features.FeatureSpec.load(spec_path)
    clf = bundle.Ensemble.load_bundle(route_dir)
    matrix = _extract_matrix(route_dir, db_path, row_ids, workers, spec)
    return _predict_matrix(clf, matrix)


def _extract_matrix(
    route_dir: Path, db_path: str, row_ids: list[int], workers: int, spec: features.FeatureSpec,
) -> sp.csr_matrix:
    rows_with_dummy_labels = [(rid, 0) for rid in row_ids]
    t0 = time.perf_counter()
    with _temporary_feature_env(_scoring_feature_env(route_dir, spec)):
        batches = list(features.extract_labeled_from_db_batches(
            db_path, rows_with_dummy_labels, spec, n_workers=workers,
        ))
    if batches:
        x_matrix = sp.vstack([batch[0] for batch in batches], format="csr")
    else:
        x_matrix = sp.csr_matrix((0, spec.total_features), dtype=np.float32)
    LOG.info("  feature extract %.1fs (nnz=%d)", time.perf_counter() - t0, x_matrix.nnz)
    return x_matrix


def _predict_matrix(clf: bundle.Ensemble, matrix: sp.csr_matrix) -> np.ndarray:
    t0 = time.perf_counter()
    probs = clf.predict_proba(matrix).astype(np.float32)
    LOG.info("  predict %.1fs", time.perf_counter() - t0)
    return probs


def _populate_cache(
    *,
    route_dir: Path,
    db_path: str,
    file_types: list[str],
    workers: int,
    cache_path: Path,
    model_hash: str,
) -> dict:
    """Full populate: extract+predict every test-partition row for the
    route, write a fresh v2 cache and sidecar. Returns the sidecar
    dict the caller should persist. One-time cost per deployed model
    identity per route; subsequent calls reuse via ``_extend_cache``."""
    LOG.info("populating cache for %s (filetypes=%s)", route_dir, file_types)
    t0 = time.perf_counter()
    row_ids_list = _test_partition_row_ids(db_path, file_types)
    LOG.info("  %d test-partition rows fetched in %.1fs", len(row_ids_list), time.perf_counter() - t0)
    if not row_ids_list:
        raise SystemExit(f"no test-partition rows for filetypes={file_types}")

    probs = _extract_and_predict(
        route_dir=route_dir, db_path=db_path,
        row_ids=row_ids_list, workers=workers,
    )
    row_ids = np.asarray(row_ids_list, dtype=np.int64)
    _save_cache(cache_path, row_ids, probs)
    sidecar = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "model_hash": model_hash,
        "file_types": sorted(file_types),
        "max_id_at_populate": int(row_ids.max()) if len(row_ids) else 0,
        "n_rows": int(len(row_ids)),
        "populated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    _save_sidecar(_sidecar_path(cache_path), sidecar)
    LOG.info("  cached %d predictions → %s", len(row_ids), cache_path)
    return sidecar


def _extend_cache(
    *,
    cache_path: Path,
    route_dir: Path,
    db_path: str,
    file_types: list[str],
    workers: int,
    sidecar: dict,
) -> dict:
    """Append-mode update: query the DB for test-partition rows added
    since ``sidecar.max_id_at_populate``, extract+predict only those,
    concatenate onto the existing cache, atomic-rewrite. Returns the
    updated sidecar (caller persists)."""
    max_id = int(sidecar.get("max_id_at_populate", 0))
    t0 = time.perf_counter()
    new_row_ids_list = _test_partition_row_ids(
        db_path, file_types, min_id_exclusive=max_id,
    )
    LOG.info(
        "  cache extend: %d new test-partition rows since id=%d (%.1fs)",
        len(new_row_ids_list), max_id, time.perf_counter() - t0,
    )
    if not new_row_ids_list:
        return sidecar
    new_probs = _extract_and_predict(
        route_dir=route_dir, db_path=db_path,
        row_ids=new_row_ids_list, workers=workers,
    )
    with np.load(cache_path) as cached:
        existing_row_ids = np.asarray(cached["row_ids"], dtype=np.int64)
        existing_probs = np.asarray(cached["probs"], dtype=np.float32)
    new_row_ids = np.asarray(new_row_ids_list, dtype=np.int64)
    # Defensive: drop any new_row_ids already present in the cache.
    # Shouldn't happen given the id > max_id filter, but DB ID reuse or
    # races aren't impossible.
    if existing_row_ids.size:
        mask = ~np.isin(new_row_ids, existing_row_ids)
        if not mask.all():
            LOG.warning(
                "  cache extend: dropped %d row IDs already in cache (DB ID reuse?)",
                int((~mask).sum()),
            )
            new_row_ids = new_row_ids[mask]
            new_probs = new_probs[mask]
    if new_row_ids.size == 0:
        return sidecar
    combined_row_ids = np.concatenate([existing_row_ids, new_row_ids])
    combined_probs = np.concatenate([existing_probs, new_probs])
    _save_cache(cache_path, combined_row_ids, combined_probs)
    sidecar = {**sidecar}
    sidecar["max_id_at_populate"] = int(combined_row_ids.max())
    sidecar["n_rows"] = int(len(combined_row_ids))
    sidecar["last_extended_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _save_sidecar(_sidecar_path(cache_path), sidecar)
    return sidecar


def _metrics(
    row_ids: np.ndarray,
    probs: np.ndarray,
    *,
    db_path: str,
    subset_ids: np.ndarray | None,
) -> dict[str, Any]:
    """Compute PR AUC, ROC AUC, F1, and recall at FP/M targets on the
    rows that survive the (cache ∩ subset) intersection. Labels are
    fetched LIVE from the DB for that intersection so the metric uses
    current truth, not a snapshot from cache-populate time.

    Rows whose current DB label is neither 'bad' nor 'good' (relabelled
    to unknown, deleted, etc) get -1 from ``_fetch_labels`` and are
    dropped here so they don't pollute the metric.
    """
    if subset_ids is not None and subset_ids.size:
        keep = np.isin(row_ids, subset_ids)
        row_ids = row_ids[keep]
        probs = probs[keep]
    labels = _fetch_labels(db_path, row_ids)
    valid = labels >= 0
    if not valid.all():
        n_dropped = int((~valid).sum())
        if n_dropped:
            LOG.info("  dropped %d rows with non-{bad,good} current labels", n_dropped)
        row_ids = row_ids[valid]
        labels = labels[valid]
        probs = probs[valid]
    n = len(labels)
    n_mal = int(np.sum(labels == 1))
    n_ben = int(np.sum(labels == 0))
    out: dict[str, Any] = {
        "n_rows": n,
        "n_malware": n_mal,
        "n_benign": n_ben,
        "model_hash_used": None,  # set by caller
    }
    if n_mal == 0 or n_ben == 0:
        return out
    from sklearn.metrics import (  # noqa: PLC0415
        average_precision_score, roc_auc_score, f1_score,
        precision_recall_curve,
    )
    out["avg_precision"] = float(average_precision_score(labels, probs))
    out["roc_auc"] = float(roc_auc_score(labels, probs))
    # Max-F1 via PR-curve sweep (matches azoth_specialist_suite convention).
    precision, recall, thresholds = precision_recall_curve(labels, probs)
    f1_vals = np.divide(
        2.0 * precision * recall, precision + recall,
        out=np.zeros_like(precision), where=(precision + recall) > 0,
    )
    best = int(np.argmax(f1_vals))
    thr = 1.0 if best >= len(thresholds) else float(thresholds[best])
    out["max_f1"] = float(f1_score(labels, (probs >= thr).astype(int), zero_division=0))
    # recall_at_X_per_100M — delegated to the SHARED estimator the candidate
    # uses (collimator.experiment.recall_at_per_100M -> thresholds.
    # quantile_severity_threshold), so autocollie's "deployed vs screen" delta
    # compares two models rather than two methods.
    #
    # This used to be a local sweep with `budget = max(1, floor(n_ben*k/1e8))`.
    # On a 10k-benign screen holdout that clamp collapsed every level from
    # 1..900/100M onto the SAME point, and that point was the *dominating* 1-FP
    # threshold (loosest threshold still admitting one benign) rather than the
    # conservative ships-at threshold the candidate is scored with — so the
    # baseline read ~0.9pp better than like-for-like on filetypes/pe
    # (0.6618 vs 0.6527, 2026-08-08). The tell-tale was a deployed block whose
    # 50/100/300/500/900 values were all identical.
    #
    # Emitting the full shared grid also fixes the silent fallback in
    # autocollie's prediction block: it looks up recall_at_<DEFAULT_LEVEL>_
    # per_100M first and only fell back to the legacy L50 field because the
    # legacy k-set here never contained the deploy level.
    out.update(recall_at_per_100M(labels, probs))
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--route", required=True, help="general | filetypes/<X> | filegroups/<X>")
    p.add_argument("--db", default=os.environ.get("DB", ""))
    p.add_argument(
        "--deploy-root", type=Path, default=DEFAULT_DEPLOY_ROOT,
        help="Root of the deployed bundle (default: litmus's deploy dir)",
    )
    p.add_argument(
        "--cache-root", type=Path, default=DEFAULT_CACHE_ROOT,
        help="Where to store cached predictions (default: out/cache/autocollie-baseline)",
    )
    p.add_argument(
        "--row-ids-file", type=Path, default=None,
        help="Optional newline-delimited file of row IDs to restrict metrics to. "
             "When omitted, metrics are computed on the full cached test slice.",
    )
    p.add_argument("--file-type", action="append", default=[],
                   help="Override file types (repeatable). Required for --route general.")
    p.add_argument("--workers", type=int, default=0,
                   help="Feature extraction workers (0 = auto).")
    p.add_argument("--output", required=True, type=Path)
    p.add_argument(
        "--compare", nargs=2, action="append", default=[], type=Path, metavar=("ROOT", "OUTPUT"),
        help="Also score this bundle root on the same row IDs and corpus snapshot (repeatable).",
    )
    p.add_argument(
        "--pilot-reference", action="append", default=[], type=Path, metavar="REPORT",
        help="Retain the 50 highest-scoring benign dev rows from an earlier paired report on the full cohort (repeatable).",
    )
    p.add_argument("--pilot-benign-cap", type=int, default=6000,
                   help="Benign row cap for a pilot using --pilot-reference")
    p.add_argument(
        "--candidate-scores", type=Path, default=None,
        help="A candidate run's holdout_scores.npz (row_ids, probs). Adds paired_tail_band: candidate "
             "minus deployed tail-band and guard recall on the same rows, with bootstrap intervals.",
    )
    p.add_argument("--log-level", default="INFO")
    args = p.parse_args()
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(message)s")

    if not args.db:
        raise SystemExit("--db required (or set DB env)")
    if args.compare and args.row_ids_file is None:
        p.error("--compare requires --row-ids-file")
    if args.pilot_reference and (args.row_ids_file is None or args.pilot_benign_cap < 1):
        p.error("--pilot-reference requires --row-ids-file and a positive --pilot-benign-cap")

    route_dir = _resolve_route_dir(args.deploy_root, args.route)
    if not route_dir.is_dir():
        raise SystemExit(f"deployed route dir not found: {route_dir}")

    # A route with no specialist model — suite-skipped raw-compressed filetypes
    # (zst/gz/xz/tar) or any route that fell below the min-bad/min-good floor —
    # is served by the GENERAL model at inference, so baseline its rows against
    # general rather than dying with "no model files". This gives autocollie a
    # real apples-to-apples baseline (what the deployed ensemble actually scores
    # these rows) instead of an exit-2 that drops it to the weaker legacy
    # promoted_baselines comparison. file_types stays the route's own — we score
    # the route's rows, just through the general model.
    model_dir = route_dir
    if not _model_files(route_dir):
        general_dir = args.deploy_root / "general"
        if not _model_files(general_dir):
            raise SystemExit(
                f"no model files under {route_dir} and no general fallback at {general_dir}"
            )
        LOG.info(
            "route %s has no specialist model; baselining its rows against general",
            args.route,
        )
        model_dir = general_dir

    if args.row_ids_file is not None:
        comparisons = [(_resolve_route_dir(root, args.route), report) for root, report in args.compare]
        return _score_subset(args, model_dir, comparisons)

    file_types = args.file_type or _file_types_for_route(args.route, route_dir, args.deploy_root)
    db_revision = cache_identity.database_revision(args.db)
    model_hash = hashlib.sha256((_deployed_model_hash(model_dir) + db_revision).encode()).hexdigest()
    cache_path = args.cache_root / _route_slug(args.route) / f"{model_hash[:16]}.npz"
    sidecar_path = _sidecar_path(cache_path)

    # Cache state machine, in order of preference:
    #   1. v2 cache + sidecar present → check sidecar.max_id_at_populate
    #      against the DB. If new rows exist, append-extract them
    #      (cheap, O(delta)); otherwise reuse as-is.
    #   2. v1 cache present (labels stored, no sidecar) → invalidate.
    #      The drift channels v2 closes (label drift, repin staleness)
    #      are exactly why we don't trust v1 long-term.
    #   3. No cache → full populate.
    sidecar = _load_sidecar(sidecar_path) if cache_path.is_file() else None
    needs_full_populate = False
    if cache_path.is_file():
        with np.load(cache_path) as cached_check:
            cache_is_v2 = _is_v2_cache(cached_check)
        schema = (sidecar or {}).get("schema_version")
        if not cache_is_v2 or sidecar is None or schema != CACHE_SCHEMA_VERSION:
            LOG.info(
                "cache at %s is pre-v%d schema (v2=%s, sidecar=%s, schema=%s); "
                "invalidating and repopulating",
                cache_path, CACHE_SCHEMA_VERSION, cache_is_v2,
                "present" if sidecar else "missing", schema,
            )
            cache_path.unlink(missing_ok=True)
            sidecar_path.unlink(missing_ok=True)
            needs_full_populate = True
        elif sidecar.get("file_types") != sorted(file_types):
            LOG.info("cache at %s used a different filetype scope; repopulating", cache_path)
            needs_full_populate = True
        else:
            # Rollback guard: if the DB's current max(id) is *below*
            # the sidecar's max_id_at_populate, the DB has gone
            # backward (replica rebuild from an older snapshot, table
            # truncate-and-restore, full DB reset). Append-mode is
            # unsalvageable in that case — extracting id >
            # max_id_at_populate yields nothing, but the cache still
            # references row IDs that may no longer exist or now
            # belong to different content. Invalidate and repopulate.
            db_max = _db_max_test_partition_id(args.db, file_types)
            sidecar_max = int(sidecar.get("max_id_at_populate", 0))
            if db_max < sidecar_max:
                LOG.warning(
                    "DB max(id)=%d < sidecar max_id_at_populate=%d for "
                    "%s: DB appears to have rolled back. Invalidating "
                    "cache and repopulating from scratch.",
                    db_max, sidecar_max, args.route,
                )
                cache_path.unlink(missing_ok=True)
                sidecar_path.unlink(missing_ok=True)
                needs_full_populate = True
    else:
        needs_full_populate = True

    if needs_full_populate:
        LOG.info("cache miss: %s", cache_path)
        sidecar = _populate_cache(
            route_dir=model_dir,
            db_path=args.db,
            file_types=file_types,
            workers=args.workers,
            cache_path=cache_path,
            model_hash=model_hash,
        )
    else:
        LOG.info(
            "cache hit: %s (max_id=%d, n_rows=%d)",
            cache_path,
            int(sidecar.get("max_id_at_populate", 0)),
            int(sidecar.get("n_rows", 0)),
        )
        sidecar = _extend_cache(
            cache_path=cache_path,
            route_dir=model_dir,
            db_path=args.db,
            file_types=file_types,
            workers=args.workers,
            sidecar=sidecar,
        )

    with np.load(cache_path) as cached:
        row_ids = np.asarray(cached["row_ids"], dtype=np.int64)
        probs = np.asarray(cached["probs"], dtype=np.float32)

    subset_ids: np.ndarray | None = None
    if args.row_ids_file is not None:
        raw = args.row_ids_file.read_text().split()
        subset_ids = np.asarray([int(x) for x in raw if x.strip()], dtype=np.int64)

    # Populate-on-miss: when the caller passes a subset of row IDs that
    # don't all overlap with the cache's coverage (which only stores
    # test-partition rows for this route), score the missing rows on
    # demand and merge them into the cache. Without this, autocollie's
    # apples-to-apples scoring silently returned n_rows=0 whenever the
    # candidate's holdout rows (its internal screen-time split) fell
    # outside the deployed model's test-partition population — which
    # is the common case, since the candidate's holdout is drawn from
    # its own training pool, not from the deployed test bucket. The
    # screen gate would then fall back to legacy promoted_baselines
    # comparison without telling anyone the apples-to-apples evidence
    # was missing.
    if subset_ids is not None and subset_ids.size:
        cache_set = set(int(x) for x in row_ids.tolist())
        missing = [int(x) for x in subset_ids.tolist() if int(x) not in cache_set]
        if missing:
            LOG.info(
                "subset has %d row IDs not in cache; scoring on-demand and "
                "extending cache (cache had %d rows)",
                len(missing), int(row_ids.size),
            )
            new_probs = _extract_and_predict(
                route_dir=model_dir, db_path=args.db,
                row_ids=missing, workers=args.workers,
            )
            new_row_ids = np.asarray(missing, dtype=np.int64)
            row_ids = np.concatenate([row_ids, new_row_ids])
            probs = np.concatenate([probs, new_probs])
            _save_cache(cache_path, row_ids, probs)
            sidecar = {**(sidecar or {})}
            sidecar["max_id_at_populate"] = int(row_ids.max())
            sidecar["n_rows"] = int(row_ids.size)
            sidecar["last_extended_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _save_sidecar(sidecar_path, sidecar)

    metrics = _metrics(row_ids, probs, db_path=args.db, subset_ids=subset_ids)
    metrics["model_hash_used"] = model_hash
    metrics["feature_environment_contract"] = FEATURE_ENVIRONMENT_CONTRACT
    metrics["route"] = args.route
    metrics["cache_path"] = str(cache_path)
    metrics["cache_max_id_at_populate"] = int(sidecar.get("max_id_at_populate", 0))
    metrics["cache_n_rows"] = int(sidecar.get("n_rows", 0))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Strip non-finite floats (NaN, ±inf) before serializing — Python's
    # json.dumps emits them as literal NaN/Infinity tokens which aren't
    # valid JSON and break Go's strict parser on the autocollie side.
    # _metrics() can emit None for min_observable_per_100M (n_benign == 0,
    # where the floor is mathematically infinite); replace any non-finite
    # with None (=> JSON null) so the consumer can detect-and-skip without
    # parse failures.
    # Also pass allow_nan=False so any non-finite we missed crashes here
    # loudly rather than producing invalid JSON.
    args.output.write_text(
        json.dumps(_strip_nan(metrics), indent=2, default=str, allow_nan=False)
    )
    LOG.info("wrote %s", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
