#!/usr/bin/env python3
"""Train and benchmark azoth filegroup/filetype specialist models."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import logging
import math
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, fields, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import scipy.sparse as sp
from sklearn.metrics import (
    average_precision_score,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

from collimator import model_config
from collimator import bundle, cache_identity, data, export, features, model, thresholds, train
from collimator.artifact_features import route_feature_settings as _route_feature_settings
from collimator.artifact_features import temporary_feature_env as _temporary_feature_env
from collimator.autocollie_selection import (
    replay_feature_env,
    replay_malware_score,
    select_bootstrap_run,
    selection_record,
    write_selection_report,
)
from collimator.filegroups import FILE_GROUPS, TRAINED_GROUPS, scoped_filegroup_filetypes
from collimator.fit_resources import claim_oversize_admission, fit_wait_seconds, release_oversize_admission
from collimator.memory import memory_shares

LOG = logging.getLogger("azoth_specialist_suite")


def _feature_cache_helpers() -> tuple[Any, Any, Any, Any]:
    """Lazy-import the cache helpers from ``azoth_calibrate_ensemble``.

    The top-level import would create a cycle:
    ``azoth_calibrate_ensemble`` already imports ``DEPLOYMENT_GROUPS``
    from this module, so importing back would fail mid-load. Deferring
    the import to call time avoids the cycle without duplicating the
    cache format across two files.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from azoth_calibrate_ensemble import (  # noqa: PLC0415
        _file_sha256,
        _hash_ints,
        _load_route_feature_cache,
        _save_route_feature_cache,
    )
    return _file_sha256, _hash_ints, _load_route_feature_cache, _save_route_feature_cache

# Archive-shaped filetypes whose contents litmus extracts AND for which
# cleave emits no container-level kv_tree subtree. Specialists on these
# learn nothing the general/inner-file pipeline can't already see: litmus
# decomposes the container and re-grades each member at depth>0, and
# there is no archive-level metadata (manifest, signatures, headers) in
# cleave_result for a specialist to exploit.
#
# Sources of truth:
#  * cleave's is_archive() at composite_rules/types.rs:417
#  * the extractor match at analyzers/archive/mod.rs:967-1043 (covers
#    single-file decompression and cab on top of is_archive)
#  * the kv-subtree emitters audited against analyzers/archive/{mod.rs,
#    analyzers.rs} and analyzers/{jar_kv,rpm_kv,chm/chm_kv}.rs
#
# DELIBERATELY KEPT as eligible specialists (extracted by litmus *but*
# cleave emits container kv data):
#   - jar / war / ear → jar_kv (jar_kv.rs:275): manifest, signing, POM
#   - rpm → rpm_kv (archive/mod.rs:747): headers, signatures, build meta
#   - chm → chm_kv (archive/mod.rs:753): ITSF + system metadata
#
# DELIBERATELY KEPT (no full extraction):
#   - msi: ole-container; metadata emitted as findings, not kv_tree, but
#     the binary itself is graded in place. Specialist remains useful.
#
# If any addition to cleave's extractor list also adds a kv subtree,
# remove that filetype from this set; if it adds extraction without kv,
# add it here.
# Residual buckets cleave emits when the file's format couldn't be
# identified (`unknown`) or could only be characterized as a generic
# binary blob (`data`). These are catch-all labels with no shared
# underlying structure — a "specialist" trained on them learns whatever
# weak path/size/fragmentary-feature correlation exists in the
# unidentifiable subset, which doesn't generalize. The general model
# handles these rows on its own.
RESIDUAL_FILETYPES: frozenset[str] = frozenset({"unknown", "data"})


# Minimum holdout sizes for an apples-to-apples claim to count as
# trustworthy in the fallback picker. The deployed_on_same_data field
# records counts from the *candidate's* holdout — both candidate and
# deployed score the same rows. But if those rows can't distinguish
# models in the first place (e.g., 93-benign holdouts make 3 FP/M
# unmeasurable since min-observable FP/M = 1e6/93 ≈ 10752), then even
# a paired comparison can't extract signal. Below these floors the
# run is ineligible for paired ranking. Bootstrap selection instead uses
# PR AUC on a recent common evaluation cohort. This is what
# would have prevented the 2026-05-22 pdf regression: an old screen
# run with r3=1.0 on a tiny holdout was picked over recent runs with
# stronger configs because no apples-to-apples baseline disqualified
# it.
APPLES_MIN_MALWARE_HOLDOUT: int = 500
APPLES_MIN_BENIGN_HOLDOUT: int = 200


def _seed_health_failure(
    result: train.TrainResult,
    *,
    min_roc_auc: float,
) -> str | None:
    """Return why a trained seed is unsafe to ensemble, or ``None``.

    Multi-seed averaging reduces ordinary fit variance, but it also blindly
    includes catastrophically inverted members. Keep this gate deliberately
    narrow: it rejects structurally constant models, malformed metrics, and
    models whose evaluation ranking is worse than the configured random-rank
    floor. Calibration degeneracy alone is not a rejection because
    ``train.train`` already falls back to raw scores before computing metrics.
    """
    if export.is_constant_predictor(result.model):
        return "constant predictor (no split learned)"

    checked: dict[str, float] = {}
    for key in ("roc_auc", "avg_precision", "f1"):
        raw = result.metrics.get(key)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return f"missing or non-numeric {key}={raw!r}"
        if not math.isfinite(value):
            return f"non-finite {key}={value!r}"
        # Summed ranking metrics can land a few ulps outside [0, 1]
        # (e.g. sklearn AP=1.0000000000000002 for a perfect ranking).
        # Allow only numerical roundoff; keep the configured AUC floor exact.
        if not -1e-12 <= value <= 1.0 + 1e-12:
            return f"out-of-range {key}={value:.6g}"
        checked[key] = min(1.0, max(0.0, value))

    if checked["roc_auc"] < min_roc_auc:
        return (
            f"roc_auc={checked['roc_auc']:.4f} below seed-health minimum "
            f"{min_roc_auc:.4f}"
        )
    return None


def _initial_split_blocker(
    config: train.TrainConfig, *, n_benign: int, n_malware: int,
) -> dict[str, Any] | None:
    """Prove that every seed's final fit must be constant, when possible.

    For our unweighted binary GBDT, p=M/N is the initial probability and
    scale_pos_weight=(B/M)*mult. Total initial Hessian is therefore
    p*(1-p)*B*(1+mult) <= B**2*(1+mult)/N. B cannot exceed the whole
    corpus's benign count, even after the holdout and row bagging. Both
    children require min_child_weight, so a strict upper bound below twice
    that threshold rules out every root split, independently of features
    and random seed. Leave weighted refits and other objectives untouched.
    """
    if (config.learner != "azoth" or config.boosting_type != "gbdt"
            or config.benign_filetype_weights
            or (config.hard_negative_fraction > 0 and config.hard_negative_weight > 1)
            or not getattr(config, "boost_from_average", True)
            or min(n_benign, n_malware) <= 0):
        return None
    minimum = float(config.min_child_weight)
    multiplier = max(float(config.scale_pos_weight_mult), 0.0)
    fraction = config.holdout_fraction
    if not math.isfinite(minimum) or not math.isfinite(multiplier) or minimum <= 0:
        return None
    if not math.isfinite(fraction) or fraction >= 1:
        return None  # Leave invalid configuration reporting to training.
    fit_rows = n_benign + n_malware
    if fraction > 0 and min(n_benign, n_malware) >= train.MIN_HOLDOUT_CLASS_SIZE:
        fit_rows -= math.ceil(fit_rows * fraction)
    if fit_rows <= 0:
        return None
    upper = n_benign ** 2 * (1 + multiplier) / fit_rows
    required = 2 * minimum
    # Stay well clear of floating-point boundary cases in the C++ learner.
    if upper >= required * (1 - 1e-6):
        return None
    return {"initial_hessian_upper_bound": upper,
            "two_leaf_hessian_minimum": required,
            "minimum_fit_rows": fit_rows,
            "reason": "initial Hessian cannot support two leaves for any seed; "
                      "revisit class weighting, initialization, or min_child_weight"}


def _train_healthy_seed_ensemble(
    *,
    name: str,
    base_seed: int,
    target_members: int,
    retry_budget: int,
    min_roc_auc: float,
    fit_seed: Callable[[int], train.TrainResult],
    requested_seeds: list[int] | None = None,
) -> tuple[list[tuple[int, train.TrainResult]], list[dict[str, Any]]]:
    """Train until ``target_members`` healthy seeds exist or retries run out.

    Rejections consume the bounded retry budget and are retained in the audit
    trail. Seeds are monotonically increasing, making a failed unattended run
    reproducible from its benchmark metadata and logs.
    """
    if target_members < 1:
        raise ValueError("target_members must be at least 1")
    if retry_budget < 0:
        raise ValueError("retry_budget must be non-negative")
    if not 0.0 <= min_roc_auc <= 1.0:
        raise ValueError("min_roc_auc must be between 0 and 1")

    accepted: list[tuple[int, train.TrainResult]] = []
    attempts: list[dict[str, Any]] = []
    if requested_seeds is not None:
        model_config.validate_ensemble_seeds(requested_seeds)
        if len(requested_seeds) != target_members:
            raise ValueError('Pinned ensemble membership must match target_members')
    seeds = requested_seeds if requested_seeds is not None else list(range(int(base_seed), int(base_seed) + target_members + retry_budget))
    max_attempts = len(seeds)
    for attempt_index, attempt_seed in enumerate(seeds):
        LOG.info(
            "%s: training seed candidate %d/%d (seed=%d; accepted=%d/%d)",
            name,
            attempt_index + 1,
            max_attempts,
            attempt_seed,
            len(accepted),
            target_members,
        )
        result = fit_seed(attempt_seed)
        reason = _seed_health_failure(result, min_roc_auc=min_roc_auc)
        record: dict[str, Any] = {
            "seed": attempt_seed,
            "accepted": reason is None,
            "roc_auc": result.metrics.get("roc_auc"),
            "avg_precision": result.metrics.get("avg_precision"),
            "f1": result.metrics.get("f1"),
        }
        if reason is None:
            accepted.append((attempt_seed, result))
            LOG.info(
                "%s: accepted seed=%d (AUC=%.4f F1=%.4f; %d/%d members)",
                name,
                attempt_seed,
                float(result.metrics["roc_auc"]),
                float(result.metrics["f1"]),
                len(accepted),
                target_members,
            )
        else:
            record["reason"] = reason
            LOG.warning(
                "%s: quarantined seed=%d: %s (attempt slots remaining=%d)",
                name,
                attempt_seed,
                reason,
                max_attempts - attempt_index - 1,
            )
        attempts.append(record)
        if len(accepted) == target_members:
            break
    return accepted, attempts


def _op_recall(metrics: dict[str, Any] | None) -> float | None:
    """Operating-point recall for the picker.

    Prefers the canonical per-100M field at the deploy-default level
    (derived from ``DEFAULT_SEVERITY_LEVEL`` via
    ``default_recall_per_100M_field()``); falls back to the legacy
    per-million field ``recall_at_fp_per_million_3`` (L3, 3 FP/M) so
    old run JSONs still rank. Returns None when neither is present or
    both are NaN.
    """
    if not metrics:
        return None
    for key in (thresholds.default_recall_per_100M_field(), "recall_at_fp_per_million_3"):
        v = metrics.get(key)
        if isinstance(v, (int, float)) and not math.isnan(float(v)):
            return float(v)
    return None


# filefacts' `compressed` group: single-stream compression, with no multi-file
# container structure for a specialist to learn from. Litmus decompresses
# them and re-routes the single inner file; the wrapper itself has no
# signal of its own. Skip specialist training entirely.
#
# Archive/container formats (tar, tar.gz, zip, 7z, deb, apk, etc.) are
# DIFFERENT: even though litmus extracts their contents and re-routes
# the inner files, the container structure (file count, layout,
# member-name patterns, oversized headers, etc.) carries malware
# signal that a specialist can learn. Those are NOT in this set and
# DO get trained.
RAW_COMPRESSED_FILETYPES: frozenset[str] = frozenset(FILE_GROUPS["compressed"])

# Backwards-compatible alias. Older code (and possibly downstream
# scripts) still imports LITMUS_EXTRACTED_FILETYPES; keep it as the
# raw-compressed set so existing skip semantics for those formats
# stay intact. Archive formats that USED to be in this set (tar,
# tar.gz, zip, 7z, deb, ...) now train specialists.
LITMUS_EXTRACTED_FILETYPES: frozenset[str] = RAW_COMPRESSED_FILETYPES


# filefacts' groups, so a group model covers what filefacts groups at runtime.
# Training SQL matches stored spellings, while calibration and runtime routing
# use canonical labels. Include both for every group, or old rows (`oledoc`,
# `vbscript`, `pyc`) silently lose their group model.
DEPLOYMENT_GROUPS: dict[str, tuple[str, ...]] = {
    group: data.expand_filetype_aliases(file_types)
    for group, file_types in TRAINED_GROUPS.items()
}


def _strip_nan(value: Any) -> Any:
    """Replace non-finite floats (NaN, ±inf) with None recursively.

    JSON written via ``json.dump(..., allow_nan=True)`` emits the literal
    token ``NaN`` (Python convention) which is not valid JSON and breaks
    strict parsers — including Go's ``encoding/json`` used by autocollie's
    ``loadDeployedRouteMetrics``. Pre-sanitizing the payload here lets
    us write with ``allow_nan=False`` and produces standards-compliant
    JSON that every consumer can parse.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _strip_nan(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strip_nan(v) for v in value]
    return value


def _read_oof_exclude() -> int | None:
    """Honor EXP_OOF_FOLD_EXCLUDE the same way experiment.py does.

    Matches the contract at src/collimator/experiment.py:417-429 so a single
    env var drives both general and specialist OOF training: setting it to 0
    or 1 excludes that fold from training, leaving its rows held out for
    out-of-fold scoring downstream. Anything else is ignored with a warning.
    """
    raw = os.getenv("EXP_OOF_FOLD_EXCLUDE", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        LOG.warning("ignoring invalid EXP_OOF_FOLD_EXCLUDE=%r (need 0 or 1)", raw)
        return None
    if value not in (0, 1):
        LOG.warning("ignoring EXP_OOF_FOLD_EXCLUDE=%d (need 0 or 1)", value)
        return None
    return value


class _FetchedRows(list):
    """Corpus rows as ``_fetch_rows`` always returned them, plus each row's OOF fold.

    ``folds[row_id]`` is 0 or 1 for a train or dev row and None for a test row. It
    is what lets the fold and production trainers share vocabulary counts.
    """

    def __init__(self):
        super().__init__()
        self.folds: dict[int, int | None] = {}


def _fetch_rows(
    db_path: Path | str,
    *,
    file_types: tuple[str, ...],
    max_id: int,
    min_score: int | None,
    min_malware_score: int | None = None,
) -> list[tuple[int, int, bool, str]]:
    """Return row_id, label, is_test, file_type for labeled samples.

    ``min_malware_score`` applies the asymmetric label-quality gate: malware
    with ``score < min_malware_score`` is dropped from TRAINING only (benigns
    and test-partition malware are kept). Mirrors the general model's
    ``experiment.py`` semantics — focuses specialists on confident malware
    without touching benign volume or the honest test eval.
    """
    # EXP_OOF_FOLD_EXCLUDE turns a normal specialist training run into one
    # half of a k=2 OOF pair. Skipping rows whose split key hashes to the
    # excluded fold leaves those rows available for honest OOF scoring
    # afterwards. Test partition rows have oof_fold_of() == None and are
    # untouched by this filter (they're already excluded from training via
    # _ids_labels(test=False)).
    oof_exclude = _read_oof_exclude()
    rows = _FetchedRows()
    for row in data.stream_corpus(
        db_path, max_id=max_id, file_types=file_types, min_score=min_score,
        scores="bad" if min_malware_score is not None else "none",
    ):
        split_key = row.canonical_sha256
        if data.is_dev_sample(split_key):
            continue
        if oof_exclude is not None and data.oof_fold_of(split_key) == oof_exclude:
            continue
        is_test_val = data.is_test_sample(split_key)
        # Drop low-confidence malware from TRAINING only; keep all benigns and
        # all test-partition malware (honest eval).
        if (min_malware_score is not None and row.label == 1 and not is_test_val
                and row.score < min_malware_score):
            continue
        rows.append((row.row_id, row.label, is_test_val, row.file_type))
        rows.folds[row.row_id] = data.oof_fold_of(split_key)
    return rows


def _count_rows(
    db_path: Path | str,
    *,
    file_types: tuple[str, ...],
    max_id: int,
    min_score: int | None,
) -> dict[str, int]:
    bad = total = 0
    for row in data.stream_corpus(
        db_path, max_id=max_id, file_types=file_types, min_score=min_score, scores="none",
    ):
        bad += row.label
        total += 1
    return {"bad": bad, "good": total - bad, "total": total}


def _eligible_filetypes(
    db_path: Path | str,
    *,
    max_id: int,
    min_score: int | None,
    min_bad: int,
    min_good: int,
    file_types: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Every file type that clears the support gates; ``file_types`` (stored spellings) narrows the pass."""
    # Group raw rows by canonical route label so both compressed archive
    # variants (tar.gz, tar.bz2, tar.xz, … → tar) AND historical spellings
    # (python-bytecode → python_bytecode, xlsx → ooxml) merge onto one route
    # before we apply the bad/good thresholds. This matches the score-table's
    # labels (see data.route_filetype) and gives one specialist per canonical
    # filefacts type — a tar.gz file hits the same model the tar.zst file does,
    # and a row stored as `xlsx` trains the same `ooxml` specialist scan routes
    # OOXML files to at scan time.
    grouped: dict[str, dict[str, Any]] = {}
    for row in data.stream_corpus(db_path, max_id=max_id, min_score=min_score, scores="none",
                                  file_types=file_types):
        normalized = data.route_filetype(row.file_type)
        if not normalized:
            continue
        entry = grouped.setdefault(
            normalized,
            {"variants": set(), "bad": 0, "good": 0, "total": 0},
        )
        entry["variants"].add(row.file_type)
        entry["bad"] += row.label
        entry["good"] += 1 - row.label
        entry["total"] += 1
    out: list[dict[str, Any]] = []
    for normalized, agg in sorted(grouped.items(), key=lambda kv: -kv[1]["total"]):
        if normalized in RAW_COMPRESSED_FILETYPES:
            # Raw single-file compression: litmus decompresses and
            # re-routes the inner file. The wrapper itself has no
            # multi-file container structure for a specialist to
            # learn from.
            LOG.info(
                "%s: skipping filetype specialist (raw-compressed; %d bad, %d good)",
                normalized, agg["bad"], agg["good"],
            )
            continue
        if normalized in RESIDUAL_FILETYPES:
            # Residual bucket — cleave couldn't identify the format.
            LOG.info(
                "%s: skipping filetype specialist (residual bucket; %d bad, %d good)",
                normalized, agg["bad"], agg["good"],
            )
            continue
        if agg["bad"] < min_bad or agg["good"] < min_good:
            # Apply support limits to the canonical type, not each spelling.
            continue
        variants = sorted(agg["variants"])
        if variants != [normalized]:
            LOG.info(
                "%s: merged %d raw variants %s (%d bad, %d good)",
                normalized, len(variants), variants, agg["bad"], agg["good"],
            )
        out.append(
            {
                "name": normalized,
                # Keep all raw variants in `file_types` so the data query
                # (`_fetch_rows(file_types=route["file_types"], ...)`) still
                # sees every compressed sibling — `samples.file_type` is the
                # un-normalized raw value, normalization happens on read.
                "file_types": list(data.expand_route_filetypes(tuple(variants))),
                "bad": agg["bad"],
                "good": agg["good"],
                "total": agg["total"],
            },
        )
    return out


def _ids_labels(
    rows: list[tuple[int, int, bool, str]],
    *,
    test: bool | None = None,
) -> list[tuple[int, int]]:
    return [
        (row_id, label)
        for row_id, label, is_test, _ft in rows
        if test is None or is_test == test
    ]


# hopper rewrites verdicts while a run is in flight, so a row streamed into the
# corpus can be unreadable by the time extraction fetches it, and extraction
# drops it. A handful is normal churn; this much means the DB is wrong or a
# rescan wave hit the group, and the model would train on a different slice
# than was selected.
_MAX_DROPPED_TRAIN_FRACTION = 0.01
_DROPPED_ROWS_LOGGED = 50


def _align_train_file_types(
    train_rows: list[tuple[int, int, bool, str]],
    extracted_ids: np.ndarray,
    *,
    name: str,
    db_path: Path | str | None = None,
    max_dropped_fraction: float = _MAX_DROPPED_TRAIN_FRACTION,
) -> np.ndarray:
    """Per-row file types for the training rows extraction actually read.

    ``extracted_ids`` are the row ids in the order of the extracted matrix
    (``identity["train_row_ids"]``). Rows selected but not extracted are
    logged with their ids and, given *db_path*, their current verdict state;
    more than *max_dropped_fraction* of the selection raises.
    """
    selected = [(row_id, ft) for row_id, _label, is_test, ft in train_rows if not is_test]
    selected_ids = np.fromiter((row_id for row_id, _ft in selected), dtype=np.int64, count=len(selected))
    file_types = np.asarray([ft for _row_id, ft in selected], dtype=object)
    order = np.argsort(selected_ids, kind="stable")
    selected_ids, file_types = selected_ids[order], file_types[order]

    extracted = np.asarray(extracted_ids, dtype=np.int64)
    pos = np.searchsorted(selected_ids, extracted)
    if len(extracted) and (
        pos.max() >= len(selected_ids) or not np.array_equal(selected_ids[pos], extracted)
    ):
        raise ValueError(f"{name}: extraction returned row ids that were not selected for training")

    dropped = np.setdiff1d(selected_ids, extracted)
    if len(dropped):
        fraction = len(dropped) / len(selected_ids)
        shown = dropped[:_DROPPED_ROWS_LOGGED].tolist()
        LOG.warning(
            "%s: extraction dropped %d/%d training rows (%.4f%%) that were unreadable when fetched; ids%s: %s",
            name, len(dropped), len(selected_ids), 100.0 * fraction,
            "" if len(dropped) <= _DROPPED_ROWS_LOGGED else f" (first {_DROPPED_ROWS_LOGGED})", shown,
        )
        if db_path is not None:
            try:
                state = data.describe_rows(db_path, dropped.tolist())
            except Exception:  # diagnostics must never fail the fit
                LOG.warning("%s: could not describe dropped rows", name, exc_info=True)
                state = {}
            for row_id in shown:
                LOG.warning("%s: dropped row %d now: %s", name, row_id, state.get(row_id, "no sample row"))
        if fraction > max_dropped_fraction:
            raise ValueError(
                f"{name}: extraction dropped {len(dropped)}/{len(selected_ids)} training rows "
                f"({100.0 * fraction:.2f}%), over the {100.0 * max_dropped_fraction:.2f}% limit",
            )
    return file_types[pos]


def _classification_metrics(y_true: np.ndarray, y_prob: np.ndarray) -> dict[str, float]:
    if len(y_true) == 0:
        return {}
    from sklearn.metrics import precision_recall_curve

    # NB: bind to pr_thresholds, not `thresholds` — the latter is the imported
    # collimator.thresholds module, referenced below for _LEVELS_PER_100M.
    precision, recall, pr_thresholds = precision_recall_curve(y_true, y_prob)
    f1_values = np.divide(
        2.0 * precision * recall,
        precision + recall,
        out=np.zeros_like(precision),
        where=(precision + recall) > 0,
    )
    best_idx = int(np.argmax(f1_values))
    best_threshold = 1.0 if best_idx >= len(pr_thresholds) else float(pr_thresholds[best_idx])
    y_pred = (y_prob >= best_threshold).astype(int)
    out = {
        "roc_auc": (
            float(roc_auc_score(y_true, y_prob))
            if len(np.unique(y_true)) > 1
            else math.nan
        ),
        "avg_precision": (
            float(average_precision_score(y_true, y_prob))
            if len(np.unique(y_true)) > 1
            else math.nan
        ),
        "max_f1": float(f1_score(y_true, y_pred, zero_division=0)),
        "max_f1_threshold": best_threshold,
        "precision_at_max_f1": float(precision_score(y_true, y_pred, zero_division=0)),
        "recall_at_max_f1": float(recall_score(y_true, y_pred, zero_division=0)),
    }
    # Operating-point recall at every FP/100M level in the canonical grid.
    # Two consumers read these:
    #   1. autocollie's promote gate (operational comparison against the
    #      baseline at DEFAULT_SEVERITY_LEVEL) — without recall_at_<default>,
    #      the gate falls back to the PR-AUC-only legacy path.
    #   2. write_azoth_readmes.py per-filetype recall-curve SVGs — they
    #      iterate the same canonical grid and draw NaN-broken lines where
    #      a level wasn't recorded.
    # Iterating thresholds._LEVELS_PER_100M means grid extensions (e.g.
    # adding L2000–L10000 to the loose tail) automatically pick up here.
    for fp100m in thresholds._LEVELS_PER_100M:
        op = _operating_point(y_true, y_prob, float(fp100m) / 100.0)
        rec = op.get("recall")
        thr = op.get("threshold")
        out[f"recall_at_{fp100m}_per_100M"] = (
            float(rec) if isinstance(rec, (int, float)) else math.nan
        )
        out[f"threshold_at_{fp100m}_per_100M"] = (
            float(thr) if isinstance(thr, (int, float)) else math.nan
        )
    return out


# Canonical per-level emitters live in collimator.thresholds — one shared
# implementation for every script that writes a `levels` array. The local
# twins this replaced had two bugs (array INDEX emitted as the level label,
# and `float(level)` passed as target_per_million = 100x-loose targets), so
# every specialists.json/benchmark.json `levels` table written before
# 2026-08-03 has mislabeled rows: entry "level: 25" was really L750 scored
# at 2500 FP/100M. Regenerate benchmarks before comparing against history.
_operating_point = thresholds.operating_point
_level_table = thresholds.level_table


def _parse_mask_specs(values: list[str]) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for value in values:
        if "=" not in value:
            raise ValueError(f"invalid --mask-spec {value!r}; expected name=feature_spec.json")
        name, path = value.split("=", 1)
        out[name] = Path(path)
    return out


def _parse_feature_envs(values: list[str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for value in values:
        try:
            route, assignment = value.split(":", 1)
            key, raw = assignment.split("=", 1)
        except ValueError as exc:
            raise ValueError(
                f"invalid --feature-env {value!r}; expected name:ENV_VAR=value",
            ) from exc
        route = route.strip()
        key = key.strip()
        if not route or not key:
            raise ValueError(f"invalid --feature-env {value!r}; route and ENV_VAR are required")
        out.setdefault(route, {})[key] = raw
    return out


def _train_config_field_names() -> set[str]:
    return {field.name for field in fields(train.TrainConfig)} - {"learner"}


def _route_key_for_target(target: dict[str, Any]) -> str:
    """Canonical route key as recorded in autocollie run JSONs."""
    name = str(target["name"])
    if target["kind"] == "filegroup":
        return f"filegroups/{name}"
    return f"filetypes/{name}"


def _load_promoted_baseline_run(
    baselines_path: Path, runs_dir: Path, route: str,
) -> dict[str, Any] | None:
    """Return the run JSON for a route's promoted baseline, or None.

    Mirrors azoth_train_best._load_promoted_baseline. promoted baselines
    have passed the full screen → confirm → promote chain (including the
    regression check against the deployed bundle), so they're the only
    operationally-verified historical source. Prefer them over raw
    screen runs whenever an entry exists.
    """
    if not baselines_path.is_file():
        return None
    try:
        with open(baselines_path) as f:
            baselines = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    entry = (baselines.get("routes") or {}).get(route)
    if not isinstance(entry, dict):
        return None
    # Retired entries: mirror of azoth_train_best._load_promoted_baseline.
    # `retired_at` marks an entry as demoted but kept in-file for audit.
    # The picker treats it as if it didn't exist, so the route falls
    # through to the apples-to-apples screen scan or to defaults.
    if entry.get("retired_at"):
        LOG.info(
            "promoted baseline for %s is retired (at=%s, reason=%s); "
            "falling through to fallback picker",
            route, entry.get("retired_at"), entry.get("retired_reason") or "unspecified",
        )
        return None
    for key_field in ("full_train_key", "promote_key"):
        key = entry.get(key_field)
        if not isinstance(key, str) or not key:
            continue
        run_path = runs_dir / f"{key}.json"
        if not run_path.is_file():
            continue
        try:
            with open(run_path) as f:
                run = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if run.get("route") == route:
            return run
    return None


def _load_autocollie_best_per_route(
    runs_dir: Path,
    targets: list[dict[str, Any]],
    baselines_path: Path | None = None,
    selection_report_path: Path | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]], dict[str, int]]:
    """Scan ``runs_dir/*.json`` for each target's best historical run by
    operational metric and return its train_config + feature_env as
    per-route override dicts.

    This is how autocollie's discovered wins flow into ``make
    azoth-specialist-suite`` retrains: instead of every retrain reverting to
    the Makefile's hardcoded defaults (which predate autocollie), the suite
    picks each route's best-known config from autocollie's history and
    replays it.

    Selection key (priority order):
      1. ``has_apples_to_apples`` — a run with ``deployed_on_same_data``
         (autocollie's post-screen apples-to-apples baseline) always
         outranks a legacy run without one. Legacy runs' r@L50 is on
         a small training holdout the deployed model never sees, so
         even a big "win" there can flip on the test slice.
      2. ``delta_recall_at_L50`` — when apples-to-apples is present:
         candidate's holdout r@L50 minus the deployed model's
         r@L50 on those same rows. The cleanest "this config beats
         deployed on identical data" signal.
      3. ``recall_at_50_per_100M`` — recall at the L50 hostile
         deploy budget (0.5 FP/M). Tiebreaker within apples-to-apples;
         primary key for legacy runs. Falls back to the legacy
         ``recall_at_fp_per_million_3`` field for older run JSONs.
      4. ``avg_precision`` — curve-summarized PR/recall tradeoff.
      5. ``save_all_seeds`` — prefer multi-seed bundles when otherwise tied.
      6. ``timestamp`` — most recent tied run.

    Selecting on ``avg_precision`` alone misses swaps where two
    candidates have ~identical PR AUC but several-fold different
    recall at the deploy budget. Selecting on raw recall@L50 (the
    prior rule) misses the holdout-vs-test-slice gap — the picker
    used to grab ``filegroups/native`` configs with 88.89% holdout
    recall that scored 56% on the test PE slice. Apples-to-apples
    delta closes that gap by comparing the candidate and the
    deployed model on identical rows.

    Without a promoted or meaningful paired result, use a provisional
    bootstrap config chosen by PR AUC on a recent common test cohort.
    This does not promote the candidate or claim a deployed-model win.
    Routes without usable evidence fall through to CLI defaults. Runs missing both
    ``recall_at_50_per_100M`` and ``recall_at_fp_per_million_3`` get
    sorted with a fallback recall of 0.0 — penalized vs runs that
    recorded the operational metric, but not excluded.

    Returns ``(train_overrides_by_route, feature_envs_by_route, malware_cutoffs_by_route)``. All
    maps are keyed by the canonical route name (e.g. ``filetypes/perl``).
    """
    if not runs_dir.is_dir():
        LOG.info("autocollie-best: %s is not a directory; skipping", runs_dir)
        return {}, {}, {}

    targeted_routes = {_route_key_for_target(t) for t in targets}

    # First pass: pull any route that has a promoted baseline. Those are
    # the operationally-verified historical configs; we always prefer
    # them over raw screen runs when present.
    promoted_runs: dict[str, dict[str, Any]] = {}
    if baselines_path is not None and baselines_path.is_file():
        for route in targeted_routes:
            run = _load_promoted_baseline_run(baselines_path, runs_dir, route)
            if run is not None:
                promoted_runs[route] = run

    # Track best per route as
    # (has_apples, delta_r_op, r_op, avg_precision, save_all_seeds, timestamp, run_dict).
    # r_op is recall at the operating point (L50 preferred, L3 fallback).
    # Skip routes that already have a promoted baseline — those win.
    best: dict[str, tuple[bool, float, float, float, bool, str, dict[str, Any]]] = {}
    apples_counts: dict[str, list[int]] = {}  # route -> [apples, legacy]
    unpaired: dict[str, dict[str, dict[str, Any]]] = {}
    for path in runs_dir.glob("*.json"):
        # Skip the *_feature_spec.json sidecars and the multi-seed dirs.
        if path.name.endswith("_feature_spec.json"):
            continue
        try:
            with open(path) as f:
                run = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        route = run.get("route")
        if route not in targeted_routes or run.get("research_only") is True:
            continue
        if route in promoted_runs:
            continue  # promoted baseline wins; don't bother evaluating screens
        metrics = run.get("sampled_test_metrics") or {}
        ap = metrics.get("avg_precision")
        if not isinstance(ap, (int, float)) or not math.isfinite(ap):
            continue
        op_val = _op_recall(metrics)
        r_op = op_val if op_val is not None else 0.0
        # Apples-to-apples gate: a run is only eligible to win the
        # fallback picker if it carries deployed_on_same_data on a
        # statistically meaningful holdout. Without it, screen-time
        # r_op is dominated by threshold noise on tiny slices —
        # picking by raw r_op across legacy runs is how a lucky-perfect
        # r_op=1.0 on a small holdout beat strong recent configs.
        # See APPLES_MIN_*_HOLDOUT for the floor rationale.
        deployed = run.get("deployed_on_same_data") or {}
        deployed_op = _op_recall(deployed)
        n_mal = deployed.get("n_malware", 0) or 0
        n_ben = deployed.get("n_benign", 0) or 0
        has_apples = (
            deployed_op is not None
            and deployed.get("held_out") is True
            and bool(run.get("evaluation_revision"))
            and deployed.get("evaluation_revision") == run.get("evaluation_revision")
            and n_mal >= APPLES_MIN_MALWARE_HOLDOUT
            and n_ben >= APPLES_MIN_BENIGN_HOLDOUT
        )
        counts = apples_counts.setdefault(route, [0, 0])
        if not has_apples:
            counts[1] += 1
            unpaired.setdefault(route, {})[str(run.get("experiment_key") or path.stem)] = run
            continue
        counts[0] += 1
        delta_r_op = r_op - float(deployed_op)
        save_all = bool(run.get("save_all_seeds"))
        timestamp = str(run.get("timestamp") or "")
        candidate = (has_apples, delta_r_op, r_op, float(ap), save_all, timestamp, run)
        prev = best.get(route)
        if prev is None or candidate[:6] > prev[:6]:
            best[route] = candidate
    for route, (n_apples, n_legacy) in apples_counts.items():
        if route in best:
            winner = best[route]
            LOG.info(
                "autocollie-best (fallback) %s: scanned %d apples-to-apples + "
                "%d legacy (skipped) runs; winner delta_r_op=%+.4f r_op=%.4f (L50)",
                route, n_apples, n_legacy,
                winner[1], winner[2],
            )
        elif n_legacy > 0:
            LOG.warning(
                "autocollie-best %s: scanned %d screen run(s), none with "
                "apples-to-apples on holdout >= %d malware / %d benign; "
                "trying provisional bootstrap selection by PR AUC on a "
                "recent common evaluation cohort.",
                route, n_legacy,
                APPLES_MIN_MALWARE_HOLDOUT, APPLES_MIN_BENIGN_HOLDOUT,
            )

    valid_train_fields = _train_config_field_names()
    train_overrides: dict[str, dict[str, Any]] = {}
    feature_envs: dict[str, dict[str, str]] = {}
    malware_cutoffs: dict[str, int] = {}
    selections: dict[str, dict[str, Any]] = {}

    def _record(route: str, run: dict[str, Any], source: str) -> None:
        train_cfg = run.get("train_config") or {}
        # Filter to TrainConfig fields the suite knows about; drop unknown
        # keys silently rather than raising — tolerates schema drift.
        cfg_overrides = {
            k: v for k, v in train_cfg.items()
            if k in valid_train_fields and v is not None
        }
        if cfg_overrides:
            train_overrides[route] = cfg_overrides

        env_overrides = replay_feature_env(run)
        cutoff = replay_malware_score(run)
        if cutoff is not None:
            malware_cutoffs[route] = cutoff
        if env_overrides:
            feature_envs[route] = env_overrides
        selections[route] = selection_record(run, source)

        metrics = run.get("sampled_test_metrics") or {}
        r_op = _op_recall(metrics)
        ap = metrics.get("avg_precision")
        LOG.info(
            "autocollie-best: %s -> key=%s source=%s recall@L50=%s avg_precision=%s save_all=%s overrides=%d env=%d",
            route, run.get("experiment_key", "?"), source,
            "%.4f" % r_op if r_op is not None else "?",
            "%.4f" % ap if isinstance(ap, (int, float)) else "?",
            bool(run.get("save_all_seeds")),
            len(cfg_overrides), len(env_overrides),
        )

    # Promoted baselines win when present — they've been operationally
    # validated by the screen → confirm → promote chain.
    for route, run in promoted_runs.items():
        _record(route, run, source="promoted_baseline")
    # Fallback: best raw screen run by operational metric. Logs the
    # source explicitly so the human sees which routes need a promote
    # cycle to graduate off the brittle path.
    for route, (has_apples, _delta, _r_op, _ap, _save_all, _ts, run) in best.items():
        if route in promoted_runs:
            continue
        source = "screen_runs_apples_to_apples" if has_apples else "screen_runs_legacy"
        _record(route, run, source=source)

    for route, candidates in unpaired.items():
        if route in promoted_runs or route in best:
            continue
        run = select_bootstrap_run(list(candidates.values()))
        if run is not None:
            _record(route, run, source="screen_bootstrap_pr_auc")
        else:
            LOG.warning("autocollie-best %s: no healthy bootstrap evidence; using suite defaults", route)

    if selection_report_path is not None:
        write_selection_report(selection_report_path, selections)

    if best and not promoted_runs:
        LOG.warning(
            "no promoted_baselines.json entries for any of %d target routes; "
            "all overrides come from raw screen runs and may not generalize to "
            "the deployed slice. Run autocollie promote cycles on the affected "
            "routes to graduate them to the operationally-verified path.",
            len(best),
        )

    return train_overrides, feature_envs, malware_cutoffs


def _merge_route_overrides(
    cli: dict[str, dict[str, Any]],
    auto: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Combine autocollie-best per-route overrides with CLI per-route overrides.

    CLI wins on collisions (operator intent overrides auto-discovery).  Both
    inputs use the canonical route-key form (``filegroups/X`` /
    ``filetypes/Y``); the resulting map gets re-keyed for the suite's
    ``_target_override_keys`` lookup, which checks both the bare-name form
    and the prefixed form.  We emit only the prefixed form here; the bare
    name is left for the operator's manual override (no auto-population).
    """
    merged: dict[str, dict[str, Any]] = {}
    for route, fields_dict in auto.items():
        merged[route] = dict(fields_dict)
    for route, fields_dict in cli.items():
        merged.setdefault(route, {}).update(fields_dict)
    return merged


def _coerce_train_override(field_name: str, raw: str) -> Any:
    if raw.lower() in {"none", "null"}:
        return None
    int_fields = {
        "seed",
        "n_folds",
        "n_estimators",
        "max_depth",
        "early_stopping_rounds",
        "min_child_weight",
        "min_child_samples",
        "num_leaves",
    }
    float_fields = {
        "holdout_fraction",
        "learning_rate",
        "colsample_bytree",
        "subsample",
        "gamma",
        "reg_alpha",
        "reg_lambda",
        "beta",
        "threshold_fpr_target",
        "hard_negative_fraction",
        "hard_negative_weight",
        "scale_pos_weight_mult",
        "max_delta_step",
    }
    json_fields = {"monotone_constraints", "benign_filetype_weights"}
    if field_name in int_fields:
        return int(raw)
    if field_name in float_fields:
        return float(raw)
    if field_name in json_fields:
        return json.loads(raw)
    return raw


def _parse_train_overrides(values: list[str]) -> dict[str, dict[str, Any]]:
    valid_fields = _train_config_field_names()
    out: dict[str, dict[str, Any]] = {}
    for value in values:
        try:
            route, assignment = value.split(":", 1)
            key, raw = assignment.split("=", 1)
        except ValueError as exc:
            raise ValueError(
                f"invalid --train-override {value!r}; expected route:train_config_field=value",
            ) from exc
        route = route.strip()
        key = key.strip()
        if not route or not key:
            raise ValueError(f"invalid --train-override {value!r}; route and field are required")
        if key not in valid_fields:
            raise ValueError(
                f"invalid --train-override {value!r}; {key!r} is not a TrainConfig field",
            )
        out.setdefault(route, {})[key] = _coerce_train_override(key, raw)
    return out


def _explicit_overrides_win(
    targets: list[dict[str, Any]],
    overrides: dict[str, dict[str, Any]],
    explicit: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Restate explicit (CLI) overrides under each target's prefixed key, so they beat every other layer.

    Lookups apply the bare name first and the prefixed key last. An operator's ``perl:x=1`` sat under the
    bare name, so an autocollie-best pick under ``filetypes/perl`` silently replaced it (2026-12-11: a tuning
    sweep's n_estimators and hard-negative settings never reached perl, ruby or static-lib).
    """
    merged = {route: dict(fields) for route, fields in overrides.items()}
    for target in targets:
        bare, prefixed = _target_override_keys(target)
        if bare in explicit or prefixed in explicit:
            fields = merged.setdefault(prefixed, {})
            fields.update(explicit.get(bare, {}))
            fields.update(explicit.get(prefixed, {}))
    return merged


def _target_override_keys(target: dict[str, Any]) -> tuple[str, ...]:
    name = str(target["name"])
    if target["kind"] == "filegroup":
        return name, f"filegroups/{name}"
    return name, f"filetypes/{name}"


def _route_train_config(
    base_config: train.TrainConfig,
    target: dict[str, Any],
    train_overrides: dict[str, dict[str, Any]],
) -> train.TrainConfig:
    overrides: dict[str, Any] = {}
    for key in _target_override_keys(target):
        overrides.update(train_overrides.get(key, {}))
    # Historical model settings cannot raise this run's CPU budget. Keep a
    # smaller route limit, but treat None/0/negative (unbounded) as the cap.
    if base_config.num_threads is not None and base_config.num_threads > 0:
        route_threads = overrides.get("num_threads")
        if "num_threads" in overrides and (
            route_threads is None or route_threads <= 0 or route_threads > base_config.num_threads
        ):
            overrides["num_threads"] = base_config.num_threads
    if not overrides:
        return base_config
    LOG.info("%s: using route train overrides %s", target["name"], dict(sorted(overrides.items())))
    return replace(base_config, **overrides)


def _route_malware_score(
    target: dict[str, Any],
    cutoffs: dict[str, int],
    default: int,
    override: int | None,
) -> int:
    if override is not None:
        return override
    return cutoffs.get(_route_key_for_target(target), default)


def _route_feature_env(
    target: dict[str, Any],
    feature_envs: dict[str, dict[str, str]],
) -> dict[str, str]:
    """Resolve a target's feature env, honoring BOTH key forms exactly like
    ``_route_train_config`` does for train overrides (bare name from CLI,
    canonical ``filetypes/X`` / ``filegroups/X`` from autocollie-best and the
    small-route defaults; prefixed wins on collision).

    The job builder used to look up only the bare name — so every env that
    ``_load_autocollie_best_per_route`` discovered (keyed by canonical route)
    was silently dropped and 42 promoted routes trained on the shared general
    spec with ``feature_spec_policy: general_shared``. Only ``native``, whose
    env arrived via CLI under its bare name, ever went route-specific.
    """
    env: dict[str, str] = {}
    for key in _target_override_keys(target):
        env.update(feature_envs.get(key, {}))
    return env


def _allowed_mask_from_spec(
    general_spec: features.FeatureSpec,
    mask_spec_path: Path | None,
) -> tuple[np.ndarray | None, dict[str, Any] | None]:
    if mask_spec_path is None:
        return None, None
    mask_spec = features.FeatureSpec.load(mask_spec_path)
    allowed_names = set(mask_spec.feature_names)
    general_names = general_spec.feature_names
    mask = np.asarray([name in allowed_names for name in general_names], dtype=bool)
    missing = len(allowed_names.difference(general_names))
    metadata = {
        "policy": "general_shared_masked",
        "source_spec": str(mask_spec_path),
        "source_features": int(len(allowed_names)),
        "allowed_features": int(np.sum(mask)),
        "missing_features": int(missing),
    }
    return mask, metadata


def _mask_sparse_columns(x_matrix: sp.spmatrix, allowed_mask: np.ndarray | None) -> sp.csr_matrix:
    if allowed_mask is None:
        return x_matrix.tocsr()
    coo = x_matrix.tocoo(copy=False)
    keep = allowed_mask[coo.col]
    return sp.csr_matrix(
        (coo.data[keep], (coo.row[keep], coo.col[keep])),
        shape=x_matrix.shape,
    )


def _shared_vocabulary_options(train_rows, train_ids_labels) -> dict[str, Any]:
    """Let fold and production trainers count each training fold once.

    Fold A trains on one half of the rows, fold B on the other and production on
    both, and discovery counts add over disjoint rows. The pipeline exports
    COLLIMATOR_SHARED_VOCAB_DIR; without it, or without a fold for every training
    row, the vocabulary is built independently as before.
    """
    shared = os.environ.get("COLLIMATOR_SHARED_VOCAB_DIR", "").strip()
    folds = getattr(train_rows, "folds", None)
    if not shared or folds is None:
        return {}
    row_folds = [folds.get(row_id) for row_id, _label in train_ids_labels]
    if any(fold not in (0, 1) for fold in row_folds):
        return {}
    return {"shared_cache_dir": Path(shared), "row_folds": row_folds}


def _train_one(
    *,
    db_path: Path | str,
    name: str,
    kind: str,
    file_types: tuple[str, ...],
    output_dir: Path,
    general_spec_path: Path,
    general_spec: features.FeatureSpec,
    mask_spec_path: Path | None,
    feature_env: dict[str, str],
    config: train.TrainConfig,
    workers: int,
    max_id: int,
    filegroup_score_filter: bool,
    min_malware_score: int | None = None,
    n_seed_extras: int = 0,
    seed_health_min_roc_auc: float = 0.5,
    seed_retry_budget: int = 3,
    skip_benchmark: bool = False,
    feature_cache_dir: Path | None = None,
    requested_seeds: list[int] | None = None,
) -> dict[str, Any]:
    LOG.info("%s: malware training cutoff=%s", name, min_malware_score)
    db_revision = cache_identity.database_revision(db_path)
    train_rows = _fetch_rows(
        db_path,
        file_types=file_types,
        max_id=max_id,
        # A floor of 0 keeps every row; asking for it would only make the pass read every report.
        min_score=data.sample_floor() if kind == "filegroup" and filegroup_score_filter else None,
        min_malware_score=min_malware_score,
    )
    train_ids_labels = _ids_labels(train_rows, test=False)
    if not train_ids_labels:
        raise ValueError(f"{name}: no train rows")
    if skip_benchmark:
        # OOF fold runs deploy nothing — only the OOF prediction npz is
        # consumed downstream. The per-specialist benchmark exists purely
        # for diagnostic metrics in benchmark.json / specialists.json, so
        # skipping it shaves the test-partition extraction + scoring pass
        # without affecting OOF correctness. write_azoth_readmes.py (the
        # one downstream consumer that requires non-empty benchmark.json)
        # only runs against the production bundle, not the fold bundles.
        benchmark_rows = []
        benchmark_ids_labels = []
    else:
        benchmark_rows = _fetch_rows(db_path, file_types=file_types, max_id=max_id, min_score=None)
        benchmark_ids_labels = _ids_labels(benchmark_rows, test=True)
        if not benchmark_ids_labels:
            raise ValueError(f"{name}: no benchmark rows")

    feature_spec_policy = "route_specific"
    with _temporary_feature_env(feature_env):
        # Local overrides alone omit inherited Makefile settings. Persist the
        # effective environment so replay produces the features actually fit.
        from collimator.experiment import _collimator_env
        feature_env_metadata = _collimator_env()
        LOG.info("%s: building route vocabulary from %d training rows (%d env overrides)", name, len(train_ids_labels), len(feature_env))
        spec = model_config.pinned_feature_spec(feature_env_metadata)
        if spec is None:
            spec = features.build_vocab_from_db(
                db_path, train_ids_labels, n_workers=workers,
                **_shared_vocabulary_options(train_rows, train_ids_labels))
        else:
            feature_spec_policy = 'accepted_pinned'
            LOG.info('%s: replaying accepted vocabulary (%d features)', name, spec.total_features)
        spec, kept_columns = features.prune_feature_spec(
            spec, features.configured_feature_drop_prefixes(feature_env_metadata),
        )
        aggregation = bundle.validate_ensemble_aggregation(
            feature_env_metadata.get("COLLIMATOR_ENSEMBLE_AGGREGATION", "mean"),
        )
        if kept_columns is not None:
            LOG.info("%s: applied saved feature exclusions (%d features remain)", name, spec.total_features)
        spec.bind_metric_contract()
        spec_path = output_dir / "feature_spec.json"
        # Cache lookup hashes this file; persist it before extracting matrices.
        output_dir.mkdir(parents=True, exist_ok=True)
        spec.save(spec_path)
        LOG.info(
            "%s: extracting train and benchmark features with %s spec (%d features)",
            name,
            feature_spec_policy,
            spec.total_features,
        )
        # Feature-cache lookup for the training matrix. Cache key matches
        # what azoth_calibrate_ensemble._score_route uses so a matrix
        # produced by either side is interchangeable. The cache covers
        # only the TRAINING half — benchmark features are typically empty
        # (skip_benchmark=True is the OOF default) or small relative to
        # train, and live on a separate extract path either way.
        #
        # Cross-fold sharing: when azoth_prefill_specialist_features.py
        # has pre-populated the cache with fold-A and fold-B matrices
        # (each computed from a single shared union extraction), this
        # lookup hits and skips the per-fold ``extract_partitioned_from_db``
        # entirely. On a cache miss we fall back to today's extract path,
        # then save the result so a retry or a parallel fold benefits.
        cached_train_matrix = None
        feature_cache_read_s = 0.0
        cache_key: dict[str, Any] | None = None
        if feature_cache_dir is not None:
            _file_sha256, _hash_ints, _load_cache, _save_cache = _feature_cache_helpers()
            cache_route_name = (
                f"filegroups/{name}" if kind == "filegroup" else f"filetypes/{name}"
            )
            spec_hash = _file_sha256(output_dir / "feature_spec.json") \
                if (output_dir / "feature_spec.json").exists() \
                else _file_sha256(spec_path)
            spec_hash = hashlib.sha256(
                (spec_hash + db_revision + cache_identity.code_revision("features")).encode()
            ).hexdigest()
            train_row_ids = np.asarray(
                [rid for rid, _label in train_ids_labels], dtype=np.int64,
            )
            rows_hash = _hash_ints(train_row_ids)
            cache_key = {
                "route_name": cache_route_name,
                "max_id": max_id,
                "spec_hash": spec_hash,
                "rows_hash": rows_hash,
            }
            cached_train_matrix, feature_cache_read_s = _load_cache(
                feature_cache_dir,
                expected_rows=len(train_ids_labels),
                expected_features=spec.total_features,
                **cache_key,
            )
        if cached_train_matrix is not None:
            LOG.info(
                "%s: cache hit (%.1fs); skipping train extraction",
                name, feature_cache_read_s,
            )
            x_train = cached_train_matrix
            # Labels are recoverable from train_ids_labels directly — the
            # extract function sorts by row_id, so reconstruct the same
            # ordering here. (_load_route_feature_cache verified row
            # count + feature count above; the per-row label is in the
            # input list, no second DB hit needed.)
            sorted_train = sorted(train_ids_labels, key=lambda r: r[0])
            y_train = np.asarray(
                [label for _row_id, label in sorted_train], dtype=np.float32,
            )
            extracted_train_ids = np.fromiter(
                (row_id for row_id, _label in sorted_train), dtype=np.int64, count=len(sorted_train),
            )
            # Benchmark still needs extraction (or stays empty under
            # skip_benchmark). Keep the existing call shape but with an
            # empty train side — extract_partitioned_from_db handles the
            # empty-train case correctly.
            if benchmark_ids_labels:
                _x_train_empty, _y_train_empty, x_bench, y_bench = features.extract_partitioned_from_db(
                    db_path,
                    [],
                    benchmark_ids_labels,
                    spec,
                    n_workers=workers,
                )
            else:
                x_bench = sp.csr_matrix((0, spec.total_features), dtype=np.float32)
                y_bench = np.array([], dtype=np.float32)
        else:
            extracted_identity: dict[str, Any] = {}
            x_train, y_train, x_bench, y_bench = features.extract_partitioned_from_db(
                db_path,
                train_ids_labels,
                benchmark_ids_labels,
                spec,
                n_workers=workers,
                identity=extracted_identity,
            )
            extracted_train_ids = extracted_identity["train_row_ids"]
            # The cache key hashes the full selection, so a matrix missing rows
            # would only ever be rejected on read; don't write it.
            if (feature_cache_dir is not None and cache_key is not None and x_train.shape[0] > 0
                    and len(extracted_train_ids) == len(train_ids_labels)
                    and cache_identity.database_revision(db_path) == db_revision):
                _, _, _, _save_cache = _feature_cache_helpers()
                _save_cache(feature_cache_dir, matrix=x_train, **cache_key)
    allowed_mask, mask_metadata = _allowed_mask_from_spec(spec, mask_spec_path)
    if mask_metadata is not None:
        LOG.info(
            "%s: applying feature mask from %s (%d/%d general features, %d missing)",
            name,
            mask_spec_path,
            mask_metadata["allowed_features"],
            spec.total_features,
            mask_metadata["missing_features"],
        )
        x_train = _mask_sparse_columns(x_train, allowed_mask)
        x_bench = _mask_sparse_columns(x_bench, allowed_mask)
    sample_file_types = _align_train_file_types(
        train_rows, extracted_train_ids, name=name, db_path=db_path,
    )

    # A slice with zero malware samples can't teach a specialist anything —
    # there are no positives to learn from, so any model it produces is
    # constant-benign and carries no signal. Skip before training rather than
    # crashing in the metrics path; litmus routes these files to the
    # filegroup/general ensemble (same end state as the constant-predictor skip
    # below).
    n_malware = int((y_train > 0).sum())
    if n_malware == 0:
        LOG.info(
            "%s: no malware samples (%d benign) — refusing to emit a route; "
            "litmus will route these files to the filegroup/general ensemble",
            name, len(y_train),
        )
        return {
            "name": name,
            "kind": kind,
            "file_types": list(file_types),
            "error": True,
            "skip_reason": "no_malware_samples",
        }

    target_seed_members = len(requested_seeds) if requested_seeds is not None else 1 + max(0, int(n_seed_extras))

    blocker = _initial_split_blocker(
        config, n_benign=int((y_train == 0).sum()), n_malware=n_malware,
    )
    if blocker is not None:
        LOG.warning(
            "%s: skipping all seed attempts: initial Hessian <= %.6g, "
            "but two leaves require %.6g; using filegroup/general fallback",
            name, blocker["initial_hessian_upper_bound"],
            blocker["two_leaf_hessian_minimum"],
        )
        return {"name": name, "kind": kind, "file_types": list(file_types),
                "error": True, "skip_reason": "unsplittable_initial_hessian",
                "preflight": blocker,
                "seed_health": {"target_members": target_seed_members,
                                "retry_budget": seed_retry_budget,
                                "min_roc_auc": seed_health_min_roc_auc,
                                "accepted_seeds": [], "attempts": []}}

    def _fit_seed(seed: int) -> train.TrainResult:
        # Discovery's temporary environment has already been restored. Each
        # seed must also receive this route's fit-local keyword selector knobs.
        with _temporary_feature_env(feature_env):
            return train.train(
                x_train,
                y_train,
                replace(config, seed=seed),
                feature_names=spec.feature_names,
                sample_file_types=sample_file_types,
            )

    accepted_seed_results, seed_attempts = _train_healthy_seed_ensemble(
        name=name,
        base_seed=int(config.seed),
        target_members=target_seed_members,
        retry_budget=seed_retry_budget,
        min_roc_auc=seed_health_min_roc_auc,
        fit_seed=_fit_seed,
        **({'requested_seeds': requested_seeds} if requested_seeds is not None else {}),
    )
    seed_health = {
        "target_members": target_seed_members,
        "retry_budget": seed_retry_budget,
        "min_roc_auc": seed_health_min_roc_auc,
        "accepted_seeds": [seed for seed, _result in accepted_seed_results],
        "attempts": seed_attempts,
        "requested_seeds": requested_seeds,
    }
    if len(accepted_seed_results) != target_seed_members:
        LOG.error(
            "%s: seed-health gate exhausted after %d attempt(s): got %d/%d "
            "healthy members; refusing to emit this route",
            name,
            len(seed_attempts),
            len(accepted_seed_results),
            target_seed_members,
        )
        return {
            "name": name,
            "kind": kind,
            "file_types": list(file_types),
            "error": True,
            "skip_reason": "seed_health_exhausted",
            "seed_health": seed_health,
        }

    result = accepted_seed_results[0][1]
    accepted_models = [seed_result.model for _seed, seed_result in accepted_seed_results]
    if len(accepted_models) == 1:
        aggregation = "mean"

    output_dir.mkdir(parents=True, exist_ok=True)
    spec.with_ensemble_aggregation(aggregation).save(output_dir / "feature_spec.json")

    # Multi-seed (item A): with --n-seed-extras=K, train K additional models
    # against the SAME extracted matrix (cheap — extraction was the slow part)
    # using seeds [base+1, base+K]. All K+1 ship under models/seed_<S>.txt and
    # litmus averages their predictions at inference time. Variance reduction
    # by ~(K+1) without the bias trade-offs of within-model bagging.
    if n_seed_extras > 0 or requested_seeds is not None:
        # Atomic write per seed: train, write to a `.tmp` sibling, then
        # rename in place. A kill mid-loop leaves at most one stray `.tmp`
        # which `bundle.model_files()` skips because it filters by the
        # canonical extension. The legacy single-model artifact is unlinked
        # LAST — only after every new seed file is durable on disk — so
        # an interrupted run never produces a bundle with zero models.
        def _save_seed_atomic(seed: int, model_obj: Any) -> None:
            # Write .txt then .onnx, each via a `.tmp` sibling renamed into
            # place (model_files() ignores `.tmp`, so an interrupted run never
            # exposes a half-written seed). The .onnx is emitted EXPLICITLY:
            # the `.tmp` suffix would otherwise suppress save_model's automatic
            # sibling export, and the deployed bundle is ONNX-only — every seed
            # needs an .onnx or the route strands on the retired LightGBM loader.
            final_txt = bundle.write_seed_model_path(output_dir, seed, "txt")
            export.save_model(model_obj, final_txt)
        for accepted_seed, accepted_result in accepted_seed_results:
            _save_seed_atomic(accepted_seed, accepted_result.model)

        # A retry can shift the accepted seed set (e.g. 42 is quarantined and
        # 45 replaces it). Remove canonical artifacts from an older run only
        # after every fresh accepted member is durable, so runtime discovery
        # cannot silently include a rejected/stale ensemble member.
        accepted_seeds = {seed for seed, _result in accepted_seed_results}
        models_dir = output_dir / "models"
        for pattern in ("seed_*.txt", "seed_*.onnx", "seed_*.json"):
            for stale in models_dir.glob(pattern):
                try:
                    stale_seed = int(stale.stem.removeprefix("seed_"))
                except ValueError:
                    continue
                if stale_seed not in accepted_seeds:
                    stale.unlink()
        for legacy in (output_dir / "model.txt", output_dir / "model.json", output_dir / "model.onnx"):
            if legacy.is_file():
                legacy.unlink()
    else:
        export.save_model(result.model, output_dir / "model.txt")
        if (output_dir / "models").is_dir():
            shutil.rmtree(output_dir / "models")

    # Benchmark probabilities use the aggregation the deployed runtime will,
    # so reported metrics match what litmus emits. Skipped entirely when
    # --skip-benchmark is set: x_bench is an empty matrix and predict_proba
    # would return an empty array, so we shortcut and leave probs empty.
    if skip_benchmark:
        probs = np.array([], dtype=np.float32)
    else:
        probs = bundle.Ensemble(accepted_models, aggregation=aggregation).predict_proba(x_bench)
    # `model_path` reflects the layout actually written: legacy single-model
    # (model.txt) for K=0, primary multi-seed file (models/seed_<base>.txt)
    # for K>=1. Downstream consumers that need every seed should use
    # ``collimator.bundle.model_files``.
    primary_model = bundle.primary_model_file(output_dir)
    payload = {
        "training_partitions": ["train"],
        "score_space": "raw",
        "name": name,
        "kind": kind,
        "file_types": list(file_types),
        "output_dir": str(output_dir),
        "model_path": str(primary_model),
        "n_seed_models": len(accepted_models),
        "seed_health": seed_health,
        "spec_path": str(output_dir / "feature_spec.json"),
        "train_rows": int(len(y_train)),
        "train_malware": int(np.sum(y_train == 1)),
        "train_benign": int(np.sum(y_train == 0)),
        "benchmark_rows": int(len(y_bench)),
        "benchmark_malware": int(np.sum(y_bench == 1)),
        "benchmark_benign": int(np.sum(y_bench == 0)),
        "n_features": int(spec.total_features),
        "feature_spec_policy": (
            f"{feature_spec_policy}_masked" if mask_metadata is not None else feature_spec_policy
        ),
        "feature_mask": mask_metadata,
        "feature_env": feature_env_metadata,
        "feature_env_scope": "effective_inherited_and_route",
        "train_metrics": result.metrics,
        # When skip_benchmark is set, y_bench/probs are empty and the metric
        # helpers can't compute anything meaningful. Emit a sentinel marker
        # so downstream tools (notably write_azoth_readmes) can either
        # gracefully degrade or refuse to consume a fold bundle.
        "metrics": (
            {"skipped": "benchmark"}
            if skip_benchmark
            else _classification_metrics(y_bench, probs)
        ),
        "levels": [] if skip_benchmark else _level_table(y_bench, probs),
        "train_config": asdict(config),
        "min_malware_training_score": min_malware_score,
        "train_score_filter": (
            {"min_score": data.MIN_SAMPLE_SCORE, "scope": "all labels"}
            if kind == "filegroup" and filegroup_score_filter
            else {"min_score": None, "scope": "full labeled filetype corpus"}
        ),
    }
    with open(output_dir / "benchmark.json", "w") as f:
        json.dump(_strip_nan(payload), f, indent=2, allow_nan=False)
    bundle.atomic_write_json(output_dir/'training_config.json', {
        'schema':model_config.SCHEMA, 'route':('filegroups/' if kind=='filegroup' else 'filetypes/')+name,
        'updated_at':datetime.now(UTC).isoformat(), 'train_config':payload['train_config'],
        'feature_env':payload['feature_env'], 'min_malware_training_score':int(min_malware_score or 0),
        'ensemble_seeds':seed_health['accepted_seeds'],
        'training_score_filter':payload['train_score_filter'],
        'provenance':{'kind':'effective_training_configuration','includes_explicit_overrides':True}})
    cache_identity.write_training_provenance(output_dir)
    return payload


def _publish_general(general_dir: Path, output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    if general_dir.resolve() != output_dir.resolve():
        for name in ("model.txt", "model.json", "model.onnx", "training_provenance.json"):
            (output_dir / name).unlink(missing_ok=True)
        if (output_dir / "models").is_dir():
            shutil.rmtree(output_dir / "models")
        if (general_dir / "models").is_dir():
            shutil.copytree(general_dir / "models", output_dir / "models")
    for filename in ("model.txt", "model.onnx", "feature_spec.json", "threshold_tuning.json", "training_provenance.json"):
        src = general_dir / filename
        dst = output_dir / filename
        if src.exists() and src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
    return {
        "name": "general",
        "kind": "general",
        "output_dir": str(output_dir),
        "source_dir": str(general_dir),
    }


def _finished_since(output_dir: Path, general_spec_path: Path) -> bool:
    """A group finished against this run's general, so a rerun may reuse it.

    ``benchmark.json`` is written last. A group is current only if it is newer
    than the general it was trained after: a general retrained since (the next
    night's, or a rerun of the stage) is newer than every group built on its
    predecessor, so those are retrained rather than shipped.
    """
    try:
        return (output_dir / "benchmark.json").stat().st_mtime >= Path(general_spec_path).stat().st_mtime
    except OSError:
        return False


# Discovery asks ~18 independent read-only questions of the pinned corpus (one
# row count per deployment group, plus one pass over every file type). Run one
# after another they took ~100 minutes while the machine sat nearly idle; they
# overlap freely, so the longest one (~26 minutes) sets the pace instead.
_DISCOVERY_THREADS = 6


def _full_filetype_pass_cached(db_path: Path | str, max_id: int) -> bool:
    """Whether the pass cache holds the unfiltered file-type pass _eligible_filetypes asks for at this pin."""
    directory = os.getenv(data.CORPUS_PASS_CACHE_ENV, "").strip()
    if not directory or max_id <= 0:
        return False
    # The arguments stream_corpus keys that pass by (tests/test_specialist_discovery.py checks they agree).
    arguments = dict(max_id=max_id, file_types=None, min_score=None, max_score=None, scores="none",
                     path_substr=None, with_path=False, limit=0, percent=None, ordered=True, partitions=None)
    return (Path(directory) / f"corpus-{data._pass_cache_key(db_path, arguments)}.npz").is_file()


def _targets(args: argparse.Namespace) -> list[dict[str, Any]]:
    filegroups = dict(DEPLOYMENT_GROUPS)
    filegroups.update({route.split("/", 1)[1]: filetypes
                       for route, filetypes in scoped_filegroup_filetypes().items()})
    # --only narrows discovery itself: a targeted retrain counts just its own groups and streams just its
    # own file types' spellings (one canonical type's counts never depend on another's), instead of
    # paying the ~25-minute pass over every file type a full run needs.
    # A narrowed pass is one serial cursor, though, while the full pass fans out over parallel fetchers: for
    # the big types (javascript, text, python) narrowing took over 90 minutes where the full pass takes 25. So
    # when the pass cache already holds this pin's full pass (any nightly leaves it behind), read that and keep
    # the requested types; the final selection below drops the rest.
    requested = set(args.only or ())
    filetype_spellings: tuple[str, ...] | None = None
    if requested:
        filetype_spellings = data.expand_route_filetypes(tuple(sorted(requested - filegroups.keys())))
        filegroups = {name: fts for name, fts in filegroups.items() if name in requested}
        if filetype_spellings and _full_filetype_pass_cached(args.db, args.max_id):
            LOG.info("discovery: reading the cached full file-type pass for max_id=%d", args.max_id)
            filetype_spellings = None
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, int(os.environ.get("AZOTH_DISCOVERY_THREADS", _DISCOVERY_THREADS))),
        thread_name_prefix="discovery",
    ) as pool:
        # The longest pass goes first so it overlaps everything else.
        filetypes_future = pool.submit(
            lambda: [] if filetype_spellings == () else list(_eligible_filetypes(
                args.db,
                max_id=args.max_id,
                min_score=None,
                min_bad=args.min_bad,
                min_good=args.min_good,
                **({"file_types": filetype_spellings} if filetype_spellings is not None else {}),
            )),
        )
        count_futures = {
            name: pool.submit(
                _count_rows,
                args.db,
                file_types=file_types,
                max_id=args.max_id,
                min_score=data.sample_floor(),
            )
            for name, file_types in filegroups.items()
        }
        # Results are read in the original order, so the groups, their log
        # lines and the final list come out exactly as when run in sequence.
        groups: list[dict[str, Any]] = []
        for name, file_types in filegroups.items():
            counts = count_futures[name].result()
            if counts["bad"] < args.min_bad or counts["good"] < args.min_good:
                LOG.info(
                    "%s: skipping filegroup, below gate (%d bad, %d good)",
                    name,
                    counts["bad"],
                    counts["good"],
                )
                continue
            groups.append(
                {
                    "name": name,
                    "kind": "filegroup",
                    "file_types": sorted(file_types),
                    **counts,
                },
            )
        filetypes = [
            {
                "name": row["name"],
                "kind": "filetype",
                "file_types": row["file_types"],
                "bad": row["bad"],
                "good": row["good"],
                "total": row["total"],
            }
            for row in filetypes_future.result()
        ]
    selected = groups + filetypes
    if requested:
        selected = [target for target in selected if target["name"] in requested]
    return selected


def _pool_init(log_level: str) -> None:
    """Initialize logging in each worker. With fork start-method workers
    inherit handlers; with spawn they don't, so set up explicitly."""
    from collimator.profiling import initialize_worker
    from collimator.worker_guard import exit_with_parent
    exit_with_parent()
    initialize_worker()
    logging.basicConfig(
        level=getattr(logging, log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _train_target_worker(job: dict[str, Any]) -> dict[str, Any]:
    """ProcessPool entrypoint. Loads general_spec inside the worker so the
    parent doesn't have to pickle it across the boundary, and isolates the
    os.environ mutations performed by ``_temporary_feature_env`` from sibling
    workers."""
    target = job["target"]
    try:
        general_spec = features.FeatureSpec.load(job["general_spec_path"])
        return _train_one(
            db_path=job["db_path"],
            name=str(target["name"]),
            kind=str(target["kind"]),
            file_types=tuple(target["file_types"]),
            output_dir=job["output_dir"],
            general_spec_path=job["general_spec_path"],
            general_spec=general_spec,
            mask_spec_path=job.get("mask_spec_path"),
            feature_env=job.get("feature_env") or {},
            config=job["route_config"],
            workers=job["workers"],
            max_id=job["max_id"],
            filegroup_score_filter=job["filegroup_score_filter"],
            min_malware_score=job.get("min_malware_score"),
            n_seed_extras=job["n_seed_extras"],
            seed_health_min_roc_auc=job.get("seed_health_min_roc_auc", 0.5),
            seed_retry_budget=job.get("seed_retry_budget", 3),
            skip_benchmark=job.get("skip_benchmark", False),
            feature_cache_dir=job.get("feature_cache_dir"),
            requested_seeds=job.get("requested_seeds"),
        )
    except Exception:
        LOG.exception("%s: failed", target["name"])
        return {"name": target["name"], "kind": target["kind"], "error": True}


def _fit_in_own_process(job: dict[str, Any]) -> dict[str, Any]:
    """Pool entrypoint (max_tasks_per_child=1): one fit, plus its peak memory.

    The peak is the largest RSS of this process plus its fixed slice of
    extraction workers (the AZOTH_EXTRACT_WORKERS_MAX largest descendants),
    sampled every 2s for the life of the fit. It sizes this route's slot in
    the next run. Workers an elastic pool adds beyond the slice are admitted
    against live memory as they start, so counting them here would reserve
    them twice and run the next suite more serially (2026-12-04, 3% sample:
    archives recorded 60 GB with its whole pool counted).
    """
    peak_kb = 0
    done = threading.Event()
    slice_workers = max(1, int(os.environ.get("AZOTH_EXTRACT_WORKERS_MAX", "6")))

    def watch() -> None:
        nonlocal peak_kb
        while True:
            peak_kb = max(peak_kb, _tree_rss_kb(os.getpid(), largest_descendants=slice_workers))
            if done.wait(2):
                return

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        payload = _train_target_worker(job)
    finally:
        done.set()
        watcher.join()
    return {**payload, "peak_mem_gb": peak_kb / 2**20}


def _tree_rss_kb(pid: int, largest_descendants: int | None = None) -> int:
    """Summed RSS (KiB) of ``pid`` and its descendants; vanished ones count 0.

    With ``largest_descendants``, only that many of the largest descendants are added.
    """
    sizes, stack = [], [pid]
    while stack:
        p = stack.pop()
        try:
            with open(f"/proc/{p}/status") as status:
                sizes.append(next(int(line.split()[1]) for line in status if line.startswith("VmRSS:")))
            for task in os.listdir(f"/proc/{p}/task"):
                with open(f"/proc/{p}/task/{task}/children") as children:
                    stack.extend(int(child) for child in children.read().split())
        except (OSError, StopIteration, ValueError):
            if p == pid:
                return 0
            continue
    if not sizes:
        return 0
    own, descendants = sizes[0], sorted(sizes[1:], reverse=True)
    if largest_descendants is not None:
        descendants = descendants[:max(0, largest_descendants)]
    return own + sum(descendants)


def fit_mem_budget_gb() -> float | None:
    """This suite's share of the RAM still free for fits, in GB.

    AZOTH_CONCURRENT_SUITES divides the headroom: two suites started together
    would otherwise each admit fits against all of it. The headroom honours
    COLLIMATOR_MEM_CEILING_GB (features.ram_headroom_gb). None where
    /proc/meminfo is unreadable. Tune the host reserve with AZOTH_MEM_RESERVE_GB.
    """
    suites = memory_shares(max(1, int(os.environ.get("AZOTH_CONCURRENT_SUITES", "1"))))
    headroom = fit_mem_headroom_gb()
    return None if headroom is None else headroom / suites


def fit_mem_headroom_gb() -> float | None:
    """The whole box's RAM still free for fits, in GB, before any share split."""
    return features.ram_headroom_gb(float(os.environ.get("AZOTH_MEM_RESERVE_GB", "32")))


def admit_oversize_fit(name: str, need_gb: float, share_free_gb: float | None) -> bool:
    """Let an idle suite start a fit larger than its share of the box.

    Shares keep two concurrent suites from both admitting against the same
    headroom, but a fit bigger than one share (full-corpus PE) could then
    never start until the sibling chain exited — it idled the prod suite for
    5h on 2026-11-04 and was then the critical path for another 3.5h. Admit
    it against the undivided live headroom (which already excludes other
    fits' unspent reservations) when the run-wide oversize ticket is free;
    the ticket keeps two suites from doing this at the same moment. The
    fit's own fit_reservation still guards its allocation.
    """
    if share_free_gb is None or need_gb <= share_free_gb:
        return False
    whole = fit_mem_headroom_gb()
    if whole is None or need_gb > whole:
        return False
    return claim_oversize_admission(f"specialist {name} ({need_gb:.1f} GiB)")


# Most DB fetchers one suite keeps in flight: two concurrent suites plus
# hopper's own connections must stay under postgres's max_connections (100).
SUITE_MAX_FETCHERS = 24


# A fit is admitted against the memory budget at the peak it measured last
# run, plus this margin for corpus growth. A route never measured is assumed
# to be as heavy as full-corpus PE (AZOTH_MEM_PER_FIT_GB), which serializes
# it exactly as the old fixed 28 GB-per-fit clamp serialized every route.
FIT_MEM_MARGIN = 1.2


def fit_mem_estimate_gb(measured: dict[str, float], route: str) -> float:
    if gb := measured.get(route):
        return gb * FIT_MEM_MARGIN
    return float(os.environ.get("AZOTH_MEM_PER_FIT_GB", "28"))


def next_fit(
    queue: list[dict[str, Any]],
    running_gb: float,
    n_running: int,
    budget_gb: float | None,
    max_running: int,
    free_gb: float | None = None,
) -> dict[str, Any] | None:
    """Pop the head of the queue if it fits beside the running fits.

    It must fit both the budget taken at suite start and the RAM free right
    now (``free_gb``), since anything else on the box (the other chain, the
    scan server) can grow mid-run. Strictly in order, so small fits can
    never starve a big one. An idle pool must also respect the budget: starting
    an oversized job to force progress can instead cause a host-wide OOM.
    """
    if not queue or n_running >= max_running:
        return None
    need = queue[0]["mem_gb"]
    if (
        (budget_gb is not None and running_gb + need > budget_gb)
        or (free_gb is not None and need > free_gb)
    ):
        return None
    return queue.pop(0)


def _slot_key(target: dict[str, Any]) -> tuple[str, str]:
    """A target's place in the summary: its kind and name.

    A name alone is not unique -- "text" is both a filegroup and a filetype -- so keying
    slots by name left one of the two empty and the merge stage crashed on the hole.
    """
    return str(target["kind"]), str(target["name"])


def _require_every_slot_filled(results: list[Any], slot_index: dict[tuple[str, str], int]) -> None:
    """Fail here, hours before the stages that read the summary, if a target has no result."""
    empty = sorted(key for key, index in slot_index.items() if results[index] is None)
    if empty:
        raise RuntimeError(f"no result recorded for {len(empty)} target(s): {empty}")


def _schedule_fits(
    queue: list[dict[str, Any]],
    max_running: int,
    record: Callable[[dict[str, Any], dict[str, Any], float], None],
    make_pool: Callable[[], concurrent.futures.Executor],
    fit: Callable[[dict[str, Any]], dict[str, Any]] = _fit_in_own_process,
) -> None:
    """Run fits largest-first within the memory budget, recording each result."""
    running: dict[concurrent.futures.Future, tuple[dict[str, Any], float]] = {}

    def failed(job: dict[str, Any]) -> dict[str, Any]:
        return {"name": job["target"]["name"], "kind": job["target"]["kind"], "error": True}

    with make_pool() as pool:
        oversize_fut: concurrent.futures.Future | None = None

        def submit(job: dict[str, Any]) -> concurrent.futures.Future | None:
            try:
                LOG.info("%s: starting (est %.1f GB)", job["target"]["name"], job["mem_gb"])
                fut = pool.submit(fit, job)
            except concurrent.futures.BrokenExecutor:
                # A worker died (OOM kill) and took the pool down;
                # every remaining fit fails the same way, as it would
                # have had it been submitted up front.
                LOG.error("%s: not started, worker pool is broken", job["target"]["name"])
                record(job, failed(job), 0.0)
                return None
            running[fut] = (job, time.monotonic())
            return fut

        try:
            idle_since = None
            while queue or running:
                running_gb = sum(job["mem_gb"] for job, _ in running.values())
                free_gb = fit_mem_budget_gb()
                # A suite that started during pressure can use recovered RAM.
                budget_gb = None if free_gb is None else running_gb + free_gb
                while job := next_fit(
                    queue, running_gb, len(running), budget_gb, max_running, free_gb,
                ):
                    if submit(job) is not None:
                        running_gb += job["mem_gb"]
                        if free_gb is not None:
                            free_gb -= job["mem_gb"]
                if (not running and queue and oversize_fut is None
                        and admit_oversize_fit(str(queue[0]["target"]["name"]),
                                               queue[0]["mem_gb"], free_gb)):
                    job = queue.pop(0)
                    LOG.info("%s: needs %.1f GiB, more than this suite's %.1f GiB share; "
                             "admitting it against the whole box's free RAM",
                             job["target"]["name"], job["mem_gb"], free_gb or 0)
                    oversize_fut = submit(job)
                    if oversize_fut is None:
                        release_oversize_admission()
                    continue
                if not running and queue:
                    if idle_since is None:
                        idle_since = time.monotonic()
                    elapsed = time.monotonic() - idle_since
                    if elapsed >= fit_wait_seconds():
                        raise MemoryError("specialist fit could not fit within available RAM; "
                                          "reduce overlapping stages or the matrix footprint")
                    LOG.warning("specialist admission waiting: next fit needs %.1f GiB, "
                                "%.1f GiB available; %.0fs elapsed", queue[0]["mem_gb"],
                                free_gb or 0, elapsed)
                    time.sleep(30)
                    continue
                idle_since = None
                done, _ = concurrent.futures.wait(
                    running, timeout=30, return_when=concurrent.futures.FIRST_COMPLETED,
                )
                for fut in done:
                    job, started = running.pop(fut)
                    if fut is oversize_fut:
                        release_oversize_admission()
                        oversize_fut = None
                    try:
                        payload = fut.result()
                    except Exception:
                        LOG.exception("%s: worker raised", job["target"]["name"])
                        payload = failed(job)
                    record(job, payload, time.monotonic() - started)
        finally:
            if oversize_fut is not None:
                release_oversize_admission()


def _load_fit_mem(path: Path) -> dict[str, float]:
    try:
        return {str(k): float(v) for k, v in json.loads(path.read_text()).items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        LOG.warning("ignoring unreadable fit-memory file %s (%s); assuming defaults", path, exc)
        return {}


def _save_fit_mem(path: Path, measured: dict[str, float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(measured, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--output-root", type=Path, default=Path("out/models/azoth"))
    parser.add_argument("--summary", type=Path, default=Path("out/models/azoth/specialists.json"))
    parser.add_argument(
        "--general-dir",
        type=Path,
        default=Path("out/models/azoth/general"),
    )
    parser.add_argument("--max-id", type=int, default=0)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--n-folds", type=int, default=0)
    parser.add_argument("--n-estimators", type=int, default=400)
    parser.add_argument("--max-depth", type=int, default=12)
    parser.add_argument("--learning-rate", type=float, default=0.05)
    parser.add_argument("--early-stopping-rounds", type=int, default=50)
    parser.add_argument("--num-leaves", type=int, default=96)
    parser.add_argument("--min-child-samples", type=int, default=100)
    parser.add_argument("--hard-negative-fraction", type=float, default=0.0)
    parser.add_argument("--hard-negative-weight", type=float, default=1.0)
    parser.add_argument(
        "--train-override",
        action="append",
        default=[],
        help="Per-route TrainConfig override, format route:field=value; repeatable",
    )
    parser.add_argument("--device", default="cpu")
    parser.add_argument(
        "--n-seed-extras",
        type=int,
        default=0,
        help=(
            "Train this many additional seeds per route against the same "
            "extracted matrix. K=0 (default) preserves the legacy single-model "
            "layout (one model.txt per route). K>=1 switches to the multi-seed "
            "layout (models/seed_<S>.txt) so litmus averages predictions across "
            "K+1 trained ensembles, reducing seed-driven variance by ~K+1."
        ),
    )
    parser.add_argument(
        "--seed-health-min-roc-auc",
        type=float,
        default=0.5,
        help=(
            "Reject and retry seed models whose internal evaluation ROC AUC "
            "is below this score-direction floor (default: 0.5). Constant "
            "predictors and malformed metrics are always rejected."
        ),
    )
    parser.add_argument(
        "--seed-retry-budget",
        type=int,
        default=3,
        help=(
            "Maximum extra seed attempts per route after unhealthy members "
            "are quarantined (default: 3). The route is omitted if the "
            "requested healthy ensemble size cannot be reached."
        ),
    )
    parser.add_argument("--min-bad", type=int, default=50)
    parser.add_argument(
        "--min-malware-score", type=int,
        help="Override every route's malware training cutoff, including selected "
             "autocollie settings. 0 = off; evaluation stays unfiltered.",
    )
    parser.add_argument(
        "--default-min-malware-score", type=int, default=0,
        help="Malware training cutoff for routes without a selected autocollie value.",
    )
    parser.add_argument("--min-good", type=int, default=50)
    parser.add_argument("--early-stopping-metric", default="binary_logloss",
                        help="LightGBM metric early stopping watches (TrainConfig.early_stopping_metric)")
    parser.add_argument("--min-boost-rounds", type=int, default=100,
                        help="trees every fit keeps before early stopping may stop it")
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--mask-spec", action="append", default=[])
    parser.add_argument(
        "--feature-env",
        action="append",
        default=[],
        help="Route-specific feature env override, format name:ENV_VAR=value; repeatable",
    )
    parser.add_argument(
        "--autocollie-best-runs-dir",
        type=Path,
        default=None,
        help=(
            "Optional directory of autocollie experiment run JSONs (typically "
            "out/experiments/azoth/runs). When set, the suite picks each "
            "route's best historical run and applies its train_config + "
            "feature_env as automatic per-route overrides. Without this flag, "
            "every retrain reverts to Makefile defaults — autocollie's wins are "
            "lost. Explicit --train-override / --feature-env still take "
            "precedence over auto-discovered values. The picker prefers entries "
            "from --promoted-baselines (operationally-validated) over raw "
            "screen runs when both exist for a route."
        ),
    )
    parser.add_argument(
        "--promoted-baselines",
        type=Path,
        default=None,
        help=(
            "Path to autocollie's promoted_baselines.json. When set together "
            "with --autocollie-best-runs-dir, routes with a promoted entry "
            "pull their config from the verified promote-chain rather than "
            "raw screen runs. Strongly recommended: skipping it makes the "
            "picker brittle for routes where bad screen-only candidates exist."
        ),
    )
    parser.add_argument("--skip-existing", action="store_true")
    parser.add_argument(
        "--filegroup-score-filter",
        action="store_true",
        help="Train filegroup specialists on score-filtered rows instead of the full labeled route corpus.",
    )
    parser.add_argument("--no-filegroup-score-filter", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument(
        "--parallelism",
        type=int,
        default=1,
        help=(
            "Train this many specialists concurrently in worker processes. "
            "Default 1 (sequential). Use 2-3 on CPU hosts; mind that each "
            "route already uses --workers for feature extraction and "
            "LightGBM is multi-threaded, so total CPU load = parallelism * "
            "(extract_workers + lgbm_threads). GPU mode should stay at 1."
        ),
    )
    parser.add_argument(
        "--feature-cache-dir",
        type=Path,
        default=None,
        help=(
            "Directory holding per-route training feature matrices. When "
            "set, _train_one looks up "
            "{cache_dir}/<route_slug>-{max_id}-{spec_hash[:16]}-{rows_hash[:16]}.matrix.npz "
            "before extracting; cache misses save the freshly-extracted "
            "matrix for later runs. Pre-fill via "
            "scripts/azoth_prefill_specialist_features.py to share work "
            "across fold-A / fold-B / retried runs. Format matches "
            "azoth_calibrate_ensemble._score_route's cache so matrices "
            "are interchangeable between training and calibration scoring."
        ),
    )
    parser.add_argument(
        "--fit-mem-file",
        type=Path,
        default=None,
        help=(
            "Per-route peak fit memory measured by earlier runs, used to "
            "schedule fits concurrently (default: "
            "out/cache/fit-mem/<output-root name>.json)."
        ),
    )
    parser.add_argument(
        "--skip-benchmark",
        action="store_true",
        help=(
            "Skip the test-partition extract + score that populates "
            "benchmark.json's metrics for each specialist. Used by the "
            "OOF fold targets where the bundles are never deployed and "
            "the only consumer (write_azoth_readmes) doesn't see them. "
            "Output benchmark.json still gets written with a "
            "``metrics: {skipped: \"benchmark\"}`` sentinel so the "
            "specialists.json summary stays well-formed and so "
            "--skip-existing can detect that the route was already "
            "trained without rerunning."
        ),
    )
    parser.add_argument(
        "--lgbm-threads",
        type=int,
        default=None,
        help=(
            "Hard cap on LightGBM threads per training. Without this, "
            "LightGBM grabs every CPU core (n_jobs=-1), so multiple "
            "concurrent specialist trainings (--parallelism > 1) all try "
            "to claim the full host and thrash on context switches. "
            "Default (None): auto-set to max(1, nproc // parallelism) when "
            "--parallelism > 1, otherwise leave LightGBM uncapped."
        ),
    )
    args = parser.parse_args()

    if args.n_seed_extras < 0:
        parser.error("--n-seed-extras must be non-negative")
    if args.seed_retry_budget < 0:
        parser.error("--seed-retry-budget must be non-negative")
    if not 0.0 <= args.seed_health_min_roc_auc <= 1.0:
        parser.error("--seed-health-min-roc-auc must be between 0 and 1")

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args.max_id = args.max_id or data.snapshot_max_id(args.db)
    LOG.info("snapshot max_id=%d", args.max_id)
    general_spec_path = args.general_dir / "feature_spec.json"
    general_spec = features.FeatureSpec.load(general_spec_path)
    mask_specs = _parse_mask_specs(args.mask_spec)
    feature_envs = _parse_feature_envs(args.feature_env)
    train_overrides = _parse_train_overrides(args.train_override)
    malware_cutoffs: dict[str, int] = {}

    # Resolve targets early so we can scope the autocollie-best scan to
    # routes we'll actually train.
    targets = _targets(args)

    if args.autocollie_best_runs_dir is not None:
        # Fall back to the conventional path if --promoted-baselines wasn't
        # given but the file exists under the output root. Operators who
        # never pass this flag still get the verified-baseline preference.
        baselines_path = args.promoted_baselines
        if baselines_path is None:
            default_baselines = args.output_root / ".autocollie" / "promoted_baselines.json"
            if default_baselines.is_file():
                baselines_path = default_baselines
        auto_train, auto_env, malware_cutoffs = _load_autocollie_best_per_route(
            args.autocollie_best_runs_dir, targets,
            baselines_path=baselines_path,
            selection_report_path=args.output_root / ".autocollie" / "training_selections.json",
        )
        # Operator overrides (CLI --train-override / --feature-env) win on
        # collisions, so the merge order is auto-first then CLI on top.
        train_overrides = _merge_route_overrides(train_overrides, auto_train)
        feature_envs = _merge_route_overrides(feature_envs, auto_env)
        if auto_train or auto_env:
            LOG.info(
                "autocollie-best: applied overrides for %d routes (train) / %d routes (feature_env)",
                len(auto_train), len(auto_env),
            )
        else:
            LOG.info("autocollie-best: no historical runs found in %s for any target route",
                     args.autocollie_best_runs_dir)

    # Current accepted knobs supersede historical selection. Explicit CLI
    # overrides remain the final layer; operational thread caps still apply.
    accepted_train, accepted_env, accepted_seeds = {}, {}, {}
    explicit_train = _parse_train_overrides(args.train_override)
    explicit_env = _parse_feature_envs(args.feature_env)
    scoped_routes = scoped_filegroup_filetypes()
    for target in targets:
        route = _route_key_for_target(target)
        accepted = model_config.load(route)
        if route in scoped_routes and accepted is None:
            raise ValueError(f"{route}: scoped nightly training requires an accepted model configuration")
        if accepted is not None:
            if accepted.get('ensemble_seeds') is not None:
                accepted_seeds[route] = accepted['ensemble_seeds']
            accepted_train[route] = dict(accepted['train_config'])
            accepted_env[route] = dict(accepted['feature_env'])
            for key in _target_override_keys(target):
                accepted_train[route].update(explicit_train.get(key, {}))
                accepted_env[route].update(explicit_env.get(key, {}))
            malware_cutoffs[route] = accepted['min_malware_training_score']
    train_overrides = _merge_route_overrides(_parse_train_overrides(args.train_override),
                        _merge_route_overrides(accepted_train, train_overrides))
    feature_envs = _merge_route_overrides(_parse_feature_envs(args.feature_env),
                      _merge_route_overrides(accepted_env, feature_envs))
    train_overrides = _explicit_overrides_win(targets, train_overrides, explicit_train)
    feature_envs = _explicit_overrides_win(targets, feature_envs, explicit_env)

    # Small-route defaults for COLLIMATOR_MIN_SAMPLE_SCORE.
    #
    # The global default is 3 (data.py:_default_min) — keeps the training
    # pool to rows whose hopper-rule score crossed a meaningful threshold.
    # For abundant routes (PE, ELF, PDF) this is the right filter — there
    # are millions of score≥3 rows, no need to dilute training with
    # low-signal samples.
    #
    # For tiny routes (groovy, makefile, lnk, etc. — where total labeled
    # samples may be in the hundreds), score≥3 strips most of the pool,
    # often leaving a degenerate one-class training set. We saw exactly
    # this in autocollie cycles on pdf: specs proposing min_sample_score=3
    # produced n_ben_holdout=95 → constant-predictor at confirm.
    #
    # When neither an autocollie-best entry nor a CLI override has set
    # COLLIMATOR_MIN_SAMPLE_SCORE for a small route, default it to a
    # value that preserves benign-pool diversity. "Explicit wins": if
    # the operator or a promoted-baseline already chose a value, keep
    # it — the route's verified history said so.
    #
    # Tradeoff: min_sample_score=0 includes rows where cleave found no
    # features. Those rows have near-empty feature vectors and shift
    # the model toward learning label-prior rather than feature
    # distribution. For very small routes this is still better than
    # starving the model entirely.
    small_route_default_applied: list[str] = []
    for target in targets:
        if target.get("kind") not in ("filetype",):
            continue  # filegroups/general always have abundant pools
        route = _route_key_for_target(target)
        # Check both key forms — an operator CLI env under the bare name
        # counts as "explicit" just like a promoted-baseline env under the
        # canonical route key.
        existing_env = _route_feature_env(target, feature_envs)
        if "COLLIMATOR_MIN_SAMPLE_SCORE" in existing_env:
            continue
        n_mal = int(target.get("bad", 0))
        n_ben = int(target.get("good", 0))
        binding = min(n_mal, n_ben)
        if binding < 2000:
            new_min = "0"
        elif binding < 10000:
            new_min = "1"
        else:
            continue
        feature_envs.setdefault(route, {})["COLLIMATOR_MIN_SAMPLE_SCORE"] = new_min
        small_route_default_applied.append(
            f"{route} (min={n_mal}/{n_ben} bad/good → min_sample_score={new_min})"
        )
    if small_route_default_applied:
        LOG.info(
            "small-route min_sample_score defaults applied to %d route(s) "
            "(no explicit override present): %s",
            len(small_route_default_applied),
            ", ".join(small_route_default_applied),
        )

    # Every fit gets the same slice: AZOTH_EXTRACT_WORKERS_MAX extraction
    # workers (DB fetchers), and up to --workers / that many fits run at once,
    # so the suite keeps --workers fetches in flight. Fits spend most of their
    # time waiting on those fetches, so concurrency, not per-fit CPU, is what
    # makes a suite fast. A fixed slice also keeps each fit's measured memory
    # valid for the next run. --workers is already this chain's share of the
    # host (azoth_oof_pipeline.sh splits it between concurrent chains).
    concurrent_suites = max(1, int(os.environ.get("AZOTH_CONCURRENT_SUITES", "1")))
    extract_workers = args.workers
    if args.workers:
        fetchers = min(args.workers, SUITE_MAX_FETCHERS)
        per_fit = max(1, int(os.environ.get("AZOTH_EXTRACT_WORKERS_MAX", "6")))
        extract_workers = min(fetchers, per_fit)
        args.parallelism = max(1, min(args.parallelism, fetchers // extract_workers))
    lgbm_threads = args.lgbm_threads
    if lgbm_threads is None and args.parallelism > 1:
        lgbm_threads = max(1, (os.cpu_count() or 1) // (concurrent_suites * args.parallelism))
    LOG.info(
        "each fit: %d extraction workers, up to %s LightGBM threads; up to %d fits at once",
        extract_workers, lgbm_threads or "all", args.parallelism,
    )
    if args.workers and os.environ.get("AZOTH_ELASTIC_WORKERS", "1") == "1":
        # A fit keeps its slice while siblings run, and takes more once memory, Postgres
        # connections and idle CPU allow it, so the long routes use the whole box when
        # they are the only ones left. Set before any fit process is spawned.
        os.environ["COLLIMATOR_ELASTIC_WORKERS"] = "1"
        os.environ["COLLIMATOR_ELASTIC_WORKERS_DSN"] = args.db
        LOG.info("elastic extraction workers: on (a fit may grow past %d when resources allow)",
                 extract_workers)
    fit_mem_file = args.fit_mem_file or Path("out/cache/fit-mem") / f"{args.output_root.name}.json"
    measured_mem = _load_fit_mem(fit_mem_file)

    config = train.TrainConfig(
        learner="azoth",
        seed=args.seed,
        device=args.device,
        n_folds=args.n_folds,
        n_estimators=args.n_estimators,
        max_depth=args.max_depth,
        learning_rate=args.learning_rate,
        early_stopping_rounds=args.early_stopping_rounds,
        num_leaves=args.num_leaves,
        min_child_samples=args.min_child_samples,
        hard_negative_fraction=args.hard_negative_fraction,
        hard_negative_weight=args.hard_negative_weight,
        beta=1.25,
        num_threads=lgbm_threads,
        # Stop on log-loss after at least 100 trees, not on saturating average precision (TrainConfig).
        early_stopping_metric=args.early_stopping_metric,
        min_boost_rounds=args.min_boost_rounds,
    )
    args.output_root.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = [
        _publish_general(args.general_dir, args.output_root / "general"),
    ]
    LOG.info(
        "training %d specialists (parallelism=%d)",
        len(targets), args.parallelism,
    )
    filegroup_score_filter = args.filegroup_score_filter and not args.no_filegroup_score_filter

    # Build per-target placeholder slots so we can keep summary order stable
    # regardless of completion order from the pool.
    pending: list[dict[str, Any]] = []
    slot_index: dict[tuple[str, str], int] = {}
    for target in targets:
        kind_dir = "filegroups" if target["kind"] == "filegroup" else "filetypes"
        output_dir = args.output_root / kind_dir / str(target["name"])
        # Reserve a slot in `results` (one per target, after the general entry).
        slot_index[_slot_key(target)] = len(results)
        if args.skip_existing and _finished_since(output_dir, general_spec_path):
            LOG.info("%s: using existing benchmark", target["name"])
            with open(output_dir / "benchmark.json") as f:
                results.append(json.load(f))
            continue
        results.append(None)  # placeholder; filled in below
        pending.append(
            {
                "target": target,
                "db_path": args.db,
                "output_dir": output_dir,
                "general_spec_path": general_spec_path,
                "mask_spec_path": mask_specs.get(str(target["name"])),
                "feature_env": _route_feature_env(target, feature_envs),
                "route_config": _route_train_config(config, target, train_overrides),
                "workers": extract_workers,
                "mem_gb": fit_mem_estimate_gb(measured_mem, str(target["name"])),
                "max_id": args.max_id,
                "filegroup_score_filter": filegroup_score_filter,
                "min_malware_score": _route_malware_score(
                    target, malware_cutoffs, args.default_min_malware_score, args.min_malware_score,
                ),
                "n_seed_extras": args.n_seed_extras,
                "requested_seeds": accepted_seeds.get(_route_key_for_target(target)),
                "seed_health_min_roc_auc": args.seed_health_min_roc_auc,
                "seed_retry_budget": args.seed_retry_budget,
                "skip_benchmark": args.skip_benchmark,
                "feature_cache_dir": args.feature_cache_dir,
            },
        )

    # Heaviest first (longest-processing-time-first): the big fits start
    # while the pool is empty instead of running solo at the tail. Results
    # are reassembled via slot_index, so order only affects scheduling.
    pending.sort(key=lambda job: (-job["mem_gb"], -int(job["target"].get("total", 0))))

    def record(job: dict[str, Any], payload: dict[str, Any], seconds: float) -> None:
        name = str(job["target"]["name"])
        results[slot_index[_slot_key(job["target"])]] = payload
        peak = payload.get("peak_mem_gb")
        LOG.info(
            "%s: %s in %.1f min (peak %s, est %.1f GB)",
            name, "failed" if payload.get("error") else "done", seconds / 60,
            f"{peak:.1f} GB" if peak else "unmeasured", job["mem_gb"],
        )
        # A failed fit may have died before its heavy phase; its peak would
        # under-size the next run's slot, so only successes are remembered.
        if peak and not payload.get("error"):
            measured_mem[name] = round(float(peak), 2)
            _save_fit_mem(fit_mem_file, measured_mem)

    if args.parallelism > 1 and len(pending) > 1:
        budget_gb = fit_mem_budget_gb()
        LOG.info(
            "scheduling %d fits (%d with measured memory): up to %d at once within %s of RAM",
            len(pending),
            sum(1 for job in pending if str(job["target"]["name"]) in measured_mem),
            args.parallelism,
            "an unknown amount" if budget_gb is None else f"{budget_gb:.0f} GB",
        )

        # `spawn` start method — see azoth_calibrate_ensemble.py for the
        # rationale. Fork-based workers inherit the parent's OpenMP/BLAS
        # mutex state and silently futex_wait-deadlock when LightGBM warms
        # up its thread pool inside the worker. One fit per process so each
        # measures its own peak memory (and frees it on exit).
        import multiprocessing as _mp  # noqa: PLC0415

        _schedule_fits(
            list(pending), args.parallelism, record,
            lambda: concurrent.futures.ProcessPoolExecutor(
                max_workers=args.parallelism,
                mp_context=_mp.get_context("spawn"),
                initializer=_pool_init,
                initargs=(args.log_level,),
                max_tasks_per_child=1,
            ),
        )
    else:
        for job in pending:
            results[slot_index[_slot_key(job["target"])]] = _train_target_worker(job)
    _require_every_slot_filled(results, slot_index)
    payload = {
        "timestamp": datetime.now(UTC).isoformat(),
        "db": str(args.db),
        "max_id": args.max_id,
        "output_root": str(args.output_root),
        "min_bad": args.min_bad,
        "min_good": args.min_good,
        "results": results,
    }
    if args.only and args.summary.exists():
        with open(args.summary) as f:
            existing = json.load(f)
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        order: list[tuple[str, str]] = []
        for item in existing.get("results", []):
            key = (str(item.get("kind")), str(item.get("name")))
            if key not in merged:
                order.append(key)
            merged[key] = item
        for item in results:
            key = (str(item.get("kind")), str(item.get("name")))
            if key not in merged:
                order.append(key)
            merged[key] = item
        payload["results"] = [merged[key] for key in order]
        payload["partial_update"] = {
            "only": list(args.only),
            "previous_max_id": existing.get("max_id"),
        }
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    with open(args.summary, "w") as f:
        json.dump(_strip_nan(payload), f, indent=2, allow_nan=False)
    print(f"wrote {args.summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
