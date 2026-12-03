"""Fast, deterministic subsampled experiments for feature/model iteration."""

from __future__ import annotations

from .profiling import timed

import base64
import fcntl
import hashlib
import json
import logging
import math
import os
import shutil
import tempfile
import time
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import scipy.sparse as sp

log = logging.getLogger(__name__)
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

from . import bundle, cache_identity, data, export, features, train
from . import thresholds as _severity  # aliased: a local `thresholds` var shadows the name in recall_at_per_100M
from .filegroups import TRAINED_GROUPS
from .model import predict_proba


def _restore_run_artifacts(output_dir: Path, key: str) -> bool:
    """Reuse a result only when its own model, spec and provenance are complete."""
    runs = output_dir / "runs"
    spec = runs / f"{key}_feature_spec.json"
    proof = runs / f"{key}_training_provenance.json"
    if not spec.is_file() or not proof.is_file():
        return False
    with tempfile.TemporaryDirectory(dir=output_dir) as temporary:
        staged = Path(temporary)
        models = runs / f"{key}_models"
        if models.is_dir():
            shutil.copytree(models, staged / "models")
        else:
            for ext in ("txt", "onnx", "json"):
                source = runs / f"{key}_model.{ext}"
                if source.is_file():
                    shutil.copy2(source, staged / f"model.{ext}")
        if not bundle.has_model(staged):
            return False
        record = json.loads(proof.read_text())
        if record.get("model_revision") != cache_identity.model_revision(staged):
            return False
        shutil.copy2(spec, staged / "feature_spec.json")
        shutil.copy2(proof, staged / "training_provenance.json")
        # Concurrent screens share this compatibility directory. Their durable
        # artifacts remain keyed; serialize only the short shared installation.
        with (output_dir / ".artifacts.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for path in output_dir.glob("model.*"):
                if path.suffix in {".txt", ".onnx", ".json"}:
                    path.unlink()
            if (output_dir / "models").is_dir():
                shutil.rmtree(output_dir / "models")
            for source in staged.iterdir():
                os.replace(source, output_dir / source.name)
    return True


# ---------------------------------------------------------------------------
# Experiment data cache
# ---------------------------------------------------------------------------
# Two-level cache stored under --cache-dir:
#
# Level 1 — Row selections (corpus_<hash>.json):
#   Keyed by (seed, train_samples, max_test_samples, min_malware_training_score,
#   max_id, MIN_SAMPLE_SCORE).  Saves the sampled row IDs + labels so the
#   expensive full-table metadata scan (≈1m45s for 10K) is done once.
#
# Level 2 — Extracted matrices (matrix_<hash>.npz + spec):
#   Keyed by corpus hash + FeatureConfig + COLLIMATOR_* feature env.  Saves
#   X_train, y_train, X_test, y_test, FeatureSpec.  When only model
#   hyperparameters change, the entire data pipeline is skipped.
#
# When n-gram config changes, level 2 misses but level 1 still hits — saving
# the metadata scan while re-running vocab + extraction.


# Filegroup routes are filefacts' groups, so a `filegroups/<name>` model is
# trained on exactly the files filefacts puts in that group at runtime. Labels
# are canonical; old rows in the catalog still match because `data.py`'s
# `expand_filetype_aliases` widens each label to its stored spellings at query
# time.
EXPERIMENT_FILEGROUPS: dict[str, tuple[str, ...]] = TRAINED_GROUPS


def _corpus_revision(db_path: Path | str, live_revision: str) -> str:
    """Nightly resumes its selected cohort; ordinary experiments track live data.

    This identifies saved row IDs/labels, not immutable report contents. Matrix
    caches must continue to include the live database revision.
    """
    checkpoint = os.getenv("AZOTH_CHECKPOINT_DIR", "").strip()
    if not checkpoint:
        return live_revision
    scope = ("nightly-selected-cohort-v1", str(Path(checkpoint).resolve()),
             str(db_path), data.SAMPLE_PREDICATE)
    return hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def _corpus_cache_key(
    seed: int,
    train_samples: int,
    max_test_samples: int,
    min_malware_training_score: int,
    max_id: int,
    route: str,
    route_file_types: tuple[str, ...],
    total_limit: int,
    test_natural_prevalence: bool = False,
    oof_fold_exclude: int | None = None,
    database_revision: str = "",
    evaluation_seed: int = 42,
) -> str:
    """Deterministic hash for the row-selection parameters.

    ``oof_fold_exclude`` mirrors ``EXP_OOF_FOLD_EXCLUDE``: when set to 0
    or 1, that OOF half is dropped from the corpus snapshot. The two
    fold variants produce DIFFERENT row sets at the same seed, so the
    cache key must distinguish them. Otherwise fold-A and fold-B share
    the same snapshot cache and the second fold gets the first fold's
    rows back.
    """
    blob = json.dumps({
        "code_revision": cache_identity.code_revision("corpus"),
        "database_revision": database_revision,
        "evaluation_seed": evaluation_seed,
        "seed": seed,
        "train_samples": train_samples,
        "max_test_samples": max_test_samples,
        "min_malware_training_score": min_malware_training_score,
        "max_id": max_id,
        "min_sample_score": data.MIN_SAMPLE_SCORE,
        "route": route,
        "route_file_types": sorted(route_file_types),
        "total_limit": total_limit,
        "test_natural_prevalence": bool(test_natural_prevalence),
        "oof_fold_exclude": oof_fold_exclude,
        # v2: eval slice streams unfiltered (MIN_SAMPLE_SCORE is train-only).
        # Distinct key space from pre-2026-08-03 caches, whose eval rows were
        # score-filtered — those corpora must not be reused.
        "eval_unfiltered": True,
    }, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _route_file_types(route: str) -> tuple[str, ...]:
    """Return the file types covered by an experiment route."""
    normalized = str(route or "general").strip().lower()
    if normalized in {"", "general"}:
        return ()
    if normalized.startswith("filetypes/"):
        name = normalized.split("/", 1)[1].strip()
        if not name:
            raise ValueError(f"invalid experiment route: {route!r}")
        return (name,)
    if normalized.startswith("filegroups/"):
        name = normalized.split("/", 1)[1].strip()
        try:
            return EXPERIMENT_FILEGROUPS[name]
        except KeyError as exc:
            known = ", ".join(sorted(EXPERIMENT_FILEGROUPS))
            raise ValueError(f"unknown experiment filegroup {name!r}; known groups: {known}") from exc
    raise ValueError(
        f"invalid experiment route {route!r}; expected general, filetypes/<name>, or filegroups/<name>",
    )


def _allowlist_content_hash(feature_env: dict[str, str]) -> str:
    """sha256 of the explicit name filter (empty if unset).

    ``feature_env`` carries only the allowlist file *path*. Keying the matrix
    cache on the path alone means overwriting a fixed path with new content —
    exactly what an automated allowlist tuner does — silently reuses a stale
    matrix. Folding the content hash into the key invalidates the cache on a
    real content change even when the path is unchanged.
    """
    path = feature_env.get("COLLIMATOR_ALLOWED_FEATURES_FILE", "")
    if not path:
        return ""
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


def _matrix_cache_key(
    corpus_hash: str,
    feature_cfg: features.FeatureConfig,
    feature_env: dict[str, str],
) -> str:
    """Deterministic hash for corpus + feature configuration."""
    cfg_dict = _feature_config_dict(feature_cfg)
    key_dict: dict[str, object] = {
        "code_revision": cache_identity.code_revision("features"),
        "corpus": corpus_hash,
        "feature_config": cfg_dict,
        "feature_env": {key: value for key, value in feature_env.items()
                        if key != features.FEATURE_DROP_PREFIXES_ENV},
    }
    # Only add the allowlist content hash when an allowlist is actually set, so
    # configs without one keep their existing cache keys (no needless rebuild).
    content_hash = _allowlist_content_hash(feature_env)
    if content_hash:
        key_dict["allowlist_content"] = content_hash
    from .model_config import feature_spec_digest
    pinned_digest = feature_spec_digest(feature_env)
    if pinned_digest:
        key_dict['feature_spec_content'] = pinned_digest
    blob = json.dumps(key_dict, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _feature_config_dict(feature_cfg: features.FeatureConfig) -> dict[str, object]:
    """Return JSON-friendly feature config for summaries and cache keys."""
    cfg_dict = {f.name: getattr(feature_cfg, f.name) for f in feature_cfg.__dataclass_fields__.values()}
    cfg_dict["enabled_groups"] = sorted(cfg_dict["enabled_groups"])
    return cfg_dict


def _experiment_key(spec: dict[str, object]) -> str:
    blob = json.dumps(spec, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _collimator_env() -> dict[str, str]:
    prefixes = (
        "COLLIMATOR_",
    )
    return {
        key: value
        for key, value in sorted(os.environ.items())
        if key.startswith(prefixes) and key not in {
            "COLLIMATOR_EXPERIMENT_TAG", "COLLIMATOR_FIT_RESOURCE_DIR",
            "COLLIMATOR_MATRIX_DISK_DIR", "COLLIMATOR_FIT_WAIT_SECONDS",
            "COLLIMATOR_FIT_POLL_SECONDS", "COLLIMATOR_FIT_BOUNDED_CGROUPS",
            "COLLIMATOR_PG_SNAPSHOT", "COLLIMATOR_PG_SNAPSHOT_DATABASE",
        }
    }


def _cached_snapshot_max_id(
    db_path: Path | str,
    cache_dir: Path | None,
    requested_max_id: int,
    *,
    refresh: bool = False,
) -> int:
    """Use the active MVCC snapshot, or the legacy cached row boundary."""
    if requested_max_id > 0 or cache_dir is None:
        return int(requested_max_id) if requested_max_id > 0 else data.snapshot_max_id(db_path)
    from .corpus_snapshot import SNAPSHOT_ENV
    if data._is_pg(db_path) and os.getenv(SNAPSHOT_ENV):
        # The exported snapshot already freezes this entire comparison. A
        # cache-wide max_id from an older pass would silently exclude ongoing
        # ingestion forever. Read the boundary through the active snapshot;
        # all commands in this pass see the same value, the next pass refreshes.
        value = data.snapshot_max_id(db_path)
        log.info("using active PostgreSQL snapshot boundary: max_id=%d", value)
        return value
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / "snapshot_max_id.txt"
    if not refresh and path.exists():
        try:
            value = int(path.read_text().strip())
            if value > 0:
                log.info("using cached experiment snapshot: max_id=%d", value)
                return value
        except ValueError:
            log.warning("ignoring invalid cached experiment snapshot: %s", path)
    value = data.snapshot_max_id(db_path)
    path.write_text(f"{value}\n")
    log.info("pinned experiment snapshot: max_id=%d (%s)", value, path)
    return value


def _save_corpus_cache(
    cache_dir: Path,
    corpus_hash: str,
    corpus: "ExperimentCorpus",
    train_file_types: np.ndarray,
) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"corpus_{corpus_hash}.json"
    sorted_train = sorted(corpus.train_samples, key=lambda s: s.row_id)
    obj = {
        "train": [{"row_id": s.row_id, "label": s.label, "is_test": s.is_test,
                    "group_id": s.group_id, "score": s.score, "file_type": s.file_type}
                   for s in corpus.train_samples],
        "test": [{"row_id": s.row_id, "label": s.label, "is_test": s.is_test,
                   "group_id": s.group_id, "score": s.score, "file_type": s.file_type}
                  for s in corpus.test_samples],
        "train_file_types": [
            {"row_id": s.row_id, "file_type": ft}
            for s, ft in zip(sorted_train, train_file_types)
        ],
    }
    bundle.atomic_write_json(path, obj, indent=None)
    log.info("cached corpus selections: %s", path)


def _load_corpus_cache(
    cache_dir: Path, corpus_hash: str,
) -> "tuple[ExperimentCorpus, np.ndarray] | None":
    path = cache_dir / f"corpus_{corpus_hash}.json"
    if not path.exists():
        return None
    with open(path) as f:
        obj = json.load(f)
    train = [ExperimentSample(**s) for s in obj["train"]]
    test = [ExperimentSample(**s) for s in obj["test"]]
    # Rebuild file_types array in sorted row_id order (matching how it's used).
    ft_entries = obj.get("train_file_types", [])
    if ft_entries:
        ft_by_id = {e["row_id"]: e["file_type"] for e in ft_entries}
        sorted_train = sorted(train, key=lambda s: s.row_id)
        file_types = np.asarray(
            [ft_by_id.get(s.row_id, "unknown") for s in sorted_train], dtype=object,
        )
    else:
        file_types = np.asarray([], dtype=object)
    log.info("loaded cached corpus: %d train, %d test from %s", len(train), len(test), path)
    return ExperimentCorpus(train_samples=train, test_samples=test), file_types


def _shared_nightly_corpus(cache_dir, key, db_path, selection, excluded_fold):
    """Capture one unlimited cohort; derive both folds without another DB scan.

    Only IDs, selected labels and row metadata are frozen here. This does not
    claim that live reports are immutable or allow matrix-cache reuse.
    """
    if any(selection.get(name, 0) != 0 for name in ('train_samples', 'max_test_samples', 'total_limit')):
        raise ValueError('shared nightly cohort requires unlimited row selection')
    cache_dir.mkdir(parents=True, exist_ok=True)
    with (cache_dir / f'corpus_{key}.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.info('waiting for the common pinned cohort; production and folds share one selection')
            fcntl.flock(lock, fcntl.LOCK_EX)
        captured = _load_corpus_cache(cache_dir, key)
        if captured is None:
            corpus = sample_partitioned_reports(db_path, **selection, apply_oof_exclusion=False)
            file_types = _selected_train_file_types(
                sorted(corpus.train_samples, key=lambda sample: sample.row_id))
            _save_corpus_cache(cache_dir, key, corpus, file_types)
        else:
            corpus, file_types = captured
    if excluded_fold is None:
        return corpus, file_types
    # Both train and historical external-test/dev rows obey the existing OOF
    # hash exclusion. Each fold builds its own feature vocabulary afterwards.
    keep = lambda sample: data.oof_fold_of(sample.group_id) != excluded_fold
    mask = np.fromiter((keep(sample) for sample in sorted(corpus.train_samples, key=lambda s: s.row_id)),
                       dtype=bool, count=len(corpus.train_samples))
    result = ExperimentCorpus([s for s in corpus.train_samples if keep(s)],
                              [s for s in corpus.test_samples if keep(s)])
    log.info('derived OOF cohort excluding fold %d: %d train, %d dev; no database rescan',
             excluded_fold, len(result.train_samples), len(result.test_samples))
    return result, file_types[mask]


@timed('cache.matrix_write')
def _save_matrix_cache(
    cache_dir: Path,
    matrix_hash: str,
    spec: features.FeatureSpec,
    X_train: sp.csr_matrix,
    y_train: np.ndarray,
    X_test: sp.csr_matrix,
    y_test: np.ndarray,
    train_file_types: np.ndarray,
    test_row_ids: np.ndarray | None = None,
    evaluation_revision: str = "",
    test_row_digests: np.ndarray | None = None,
) -> None:
    """Persist matrices with aligned evaluation IDs and their captured revision."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    npz_path = cache_dir / f"matrix_{matrix_hash}.npz"
    sp.save_npz(str(cache_dir / f"matrix_{matrix_hash}_Xtrain.npz"), X_train, compressed=False)
    sp.save_npz(str(cache_dir / f"matrix_{matrix_hash}_Xtest.npz"), X_test, compressed=False)
    extras: dict[str, np.ndarray] = {
        "y_train": y_train,
        "y_test": y_test,
        "train_file_types": train_file_types,
        "evaluation_revision": np.asarray(evaluation_revision),
    }
    if test_row_ids is not None:
        extras["test_row_ids"] = np.asarray(test_row_ids, dtype=np.int64)
    if test_row_digests is not None:
        extras["test_row_digests"] = np.asarray(test_row_digests, dtype="<u8")
    np.savez_compressed(str(npz_path), **extras)
    spec.save(cache_dir / f"matrix_{matrix_hash}_spec.json")
    log.info("cached matrices: %s (%d train, %d test, %d features)",
             npz_path, X_train.shape[0], X_test.shape[0], spec.total_features)


def _load_test_row_digests(cache_dir: Path, matrix_hash: str) -> np.ndarray | None:
    """Per-row digests saved beside a cached matrix; None for caches written before they existed."""
    try:
        with np.load(str(cache_dir / f"matrix_{matrix_hash}.npz"), allow_pickle=False) as arrays:
            return arrays["test_row_digests"] if "test_row_digests" in arrays.files else None
    except (OSError, ValueError):
        return None


def _digests_for_json(digests: np.ndarray | None, rows: int) -> str:
    """The run JSON's compact form: base64 of the packed little-endian digests, or empty."""
    if digests is None or len(digests) != rows:
        return ""
    return base64.b64encode(np.asarray(digests, dtype="<u8").tobytes()).decode("ascii")


def _load_matrix_cache(
    cache_dir: Path,
    matrix_hash: str,
) -> "tuple[features.FeatureSpec, sp.csr_matrix, np.ndarray, sp.csr_matrix, np.ndarray, np.ndarray, np.ndarray, str] | None":
    npz_path = cache_dir / f"matrix_{matrix_hash}.npz"
    spec_path = cache_dir / f"matrix_{matrix_hash}_spec.json"
    xtrain_path = cache_dir / f"matrix_{matrix_hash}_Xtrain.npz"
    xtest_path = cache_dir / f"matrix_{matrix_hash}_Xtest.npz"
    if not all(p.exists() for p in (npz_path, spec_path, xtrain_path, xtest_path)):
        return None
    with np.load(str(npz_path), allow_pickle=True) as arrays:
        # Never assign today's database identity to previously extracted data.
        if "evaluation_revision" not in arrays.files or "test_row_ids" not in arrays.files:
            return None
        evaluation_revision = str(arrays["evaluation_revision"].item())
        if not evaluation_revision:
            return None
        y_train = arrays["y_train"]
        y_test = arrays["y_test"]
        train_file_types = arrays["train_file_types"]
        test_row_ids = arrays["test_row_ids"]
    spec = features.FeatureSpec.load(spec_path)
    X_train = sp.load_npz(str(xtrain_path))
    X_test = sp.load_npz(str(xtest_path))
    if len(test_row_ids) != len(y_test) or X_test.shape[0] != len(y_test):
        raise ValueError("cached evaluation rows are misaligned")
    log.info("loaded cached matrices: %d train, %d test, %d features",
             X_train.shape[0], X_test.shape[0], spec.total_features)
    # Refresh mtime so azoth-prune-experiment-cache evicts by last use, not by
    # creation time; a matrix still being reused must not age out.
    for p in (npz_path, spec_path, xtrain_path, xtest_path):
        try:
            os.utime(p)
        except OSError:
            pass
    return spec, X_train, y_train, X_test, y_test, train_file_types, test_row_ids, evaluation_revision


@dataclass(frozen=True, slots=True)
class ExperimentSample:
    """One sampled report retained for a fast experiment."""

    row_id: int
    label: int
    is_test: bool
    group_id: str
    score: int
    file_type: str = "unknown"


@dataclass(frozen=True, slots=True)
class ExperimentCorpus:
    """Deterministic train/test subsets used for a fast experiment."""

    train_samples: list[ExperimentSample]
    test_samples: list[ExperimentSample]


def _reservoir_update(
    bucket: list[ExperimentSample],
    sample: ExperimentSample,
    limit: int,
    seen: int,
    rng: np.random.Generator,
) -> int:
    """Add one sample to a bounded reservoir."""
    if limit <= 0:
        return seen
    seen += 1
    if len(bucket) < limit:
        bucket.append(sample)
        return seen
    j = int(rng.integers(seen))
    if j < limit:
        bucket[j] = sample
    return seen


@timed('corpus.selection')
def sample_partitioned_reports(
    db_path: Path | str,
    *,
    train_samples: int,
    max_test_samples: int = 0,
    seed: int = 42,
    total_limit: int = 0,
    min_malware_training_score: int = 0,
    max_id: int = 0,
    route_file_types: tuple[str, ...] = (),
    test_natural_prevalence: bool = False,
    evaluation_seed: int = 42,
    apply_oof_exclusion: bool = True,
) -> ExperimentCorpus:
    """Reservoir-sample train rows and optionally cap the external test bucket.

    If train_samples > 0, we reservoir-sample train rows to that target,
    balancing malware/benign 50/50.
    If train_samples == 0, we take ALL non-test rows from the stream (natural distribution).

    If max_test_samples > 0, we reservoir-sample test rows to that target.
    Default behavior balances malware/benign 50/50 (preserves F1/AUC semantics).
    Setting ``test_natural_prevalence=True`` removes the per-class cap so the
    test set carries the route's true class ratio — important for resolving
    recall@k FP/M, since the metric needs as many benigns as the holdout can
    provide (route benign counts dominate the FP/M denominator).
    If max_test_samples == 0, we take ALL test rows from the stream (natural distribution).
    """
    # Each class/partition owns its RNG. Training budgets, score filters and
    # fit seeds must not move the evaluation cohort (or the benign reservoir).
    train_rng = {label: np.random.default_rng(np.random.SeedSequence([seed, label]))
                 for label in (0, 1)}
    eval_rng = {label: np.random.default_rng(np.random.SeedSequence([evaluation_seed, label]))
                for label in (0, 1, 2)}

    train_malware_target = max(train_samples // 2, 1) if train_samples > 1 else train_samples
    train_benign_target = max(train_samples - train_malware_target, 0)

    if test_natural_prevalence:
        # Single pooled cap; class ratio falls out of the natural stream order
        # (which preserves SHA256-bucket determinism).
        test_total_target = max_test_samples
    else:
        test_malware_target = max(max_test_samples // 2, 1) if max_test_samples > 1 else max_test_samples
        test_benign_target = max(max_test_samples - test_malware_target, 0) if max_test_samples > 0 else 0

    train_malware: list[ExperimentSample] = []
    train_benign: list[ExperimentSample] = []
    test_malware: list[ExperimentSample] = []
    test_benign: list[ExperimentSample] = []
    test_pool: list[ExperimentSample] = []  # only used when test_natural_prevalence=True
    test_seen = 0  # only used when test_natural_prevalence=True
    seen = {
        (False, 1): 0,
        (False, 0): 0,
        (True, 1): 0,
        (True, 0): 0,
    }

    # Optional OOF fold exclusion. When EXP_OOF_FOLD_EXCLUDE is set to "0"
    # or "1", drop rows whose canonical-hash-derived oof_fold matches the
    # value. Used for k=2 out-of-fold training: a single training run that
    # excludes one of the two halves of train+dev becomes one of the two
    # fold models; the held-out half then gets OOF predictions from this
    # model for downstream calibration. Test partition is excluded as
    # always; OOF fold logic only affects train+dev rows.
    oof_exclude_str = os.getenv("EXP_OOF_FOLD_EXCLUDE", "").strip() if apply_oof_exclusion else ""
    oof_exclude: int | None = None
    if oof_exclude_str:
        try:
            value = int(oof_exclude_str)
        except ValueError:
            log.warning("ignoring invalid EXP_OOF_FOLD_EXCLUDE=%r (need 0 or 1)", oof_exclude_str)
        else:
            if value in (0, 1):
                oof_exclude = value
                log.info("OOF k=2: excluding fold %d from training", value)
            else:
                log.warning("ignoring EXP_OOF_FOLD_EXCLUDE=%d (need 0 or 1)", value)

    # Stream the full labeled population. MIN_SAMPLE_SCORE is
    # a train-side hygiene floor, applied below to train rows only — baked
    # into the stream it also shrank the EVAL benign pool, which changes the
    # FP denominator and can flip the 25k operating-point regime (PE: 24,776
    # vs 25,376 benign = ~10pp of reported L25 recall, pure measurement).
    # Screens must measure the same benign universe deploy calibrates on.
    for row in data.stream_corpus(
        db_path,
        limit=total_limit,
        max_id=max_id,
        file_types=route_file_types or None,
        scores="all" if data.MIN_SAMPLE_SCORE > 0 else "bad",
    ):
        row_id, label, score = row.row_id, row.label, row.score
        partition, group_id = row.partition, row.canonical_sha256
        # Locked test partition is reserved for final headline evaluation
        # (azoth-deploy / calibration). Screen experiments operate on
        # train + dev only — dev fills the historical "is_test" eval-slice
        # role for autocollie's selection.
        if partition == "test":
            continue
        if oof_exclude is not None and data.oof_fold_of(group_id) == oof_exclude:
            continue
        is_test = partition == "dev"
        sample = ExperimentSample(
            row_id=row_id, label=label, is_test=is_test, group_id=group_id,
            score=score, file_type=row.file_type,
        )
        key = (is_test, label)

        if not is_test:
            # Train-side floors ONLY (the stream is unfiltered so the eval
            # slice keeps the deploy benign population):
            # MIN_SAMPLE_SCORE prunes low-signal rows from training...
            if score < data.MIN_SAMPLE_SCORE:
                continue
            # ...and the malware floor prunes weakly-corroborated positives.
            if label == 1 and score < min_malware_training_score:
                continue

            if train_samples > 0:
                if label == 1:
                    seen[key] = _reservoir_update(train_malware, sample, train_malware_target, seen[key], train_rng[1])
                else:
                    seen[key] = _reservoir_update(train_benign, sample, train_benign_target, seen[key], train_rng[0])
            else:
                if label == 1:
                    train_malware.append(sample)
                else:
                    train_benign.append(sample)
                seen[key] += 1
        else:
            if test_natural_prevalence and max_test_samples > 0:
                # Single pooled reservoir across both classes — natural prevalence.
                test_seen = _reservoir_update(test_pool, sample, test_total_target, test_seen, eval_rng[2])
            elif max_test_samples > 0:
                if label == 1:
                    seen[key] = _reservoir_update(test_malware, sample, test_malware_target, seen[key], eval_rng[1])
                else:
                    seen[key] = _reservoir_update(test_benign, sample, test_benign_target, seen[key], eval_rng[0])
            else:
                if label == 1:
                    test_malware.append(sample)
                else:
                    test_benign.append(sample)
                seen[key] += 1

    if test_natural_prevalence and max_test_samples > 0:
        # Split the pooled samples back into class buckets so downstream code
        # (which still concatenates benigns then malware) works unchanged.
        for s in test_pool:
            if s.label == 1:
                test_malware.append(s)
            else:
                test_benign.append(s)

    return ExperimentCorpus(
        train_samples=train_benign + train_malware,
        test_samples=test_benign + test_malware,
    )


def _print_dataset_summary(corpus: ExperimentCorpus) -> None:
    train_malware = sum(sample.label == 1 for sample in corpus.train_samples)
    test_malware = sum(sample.label == 1 for sample in corpus.test_samples)
    print("\nEXPERIMENT")
    print("=" * 60)
    print(
        f"Sampled train: {len(corpus.train_samples)} "
        f"({train_malware} malware, {len(corpus.train_samples) - train_malware} benign)"
    )
    print(
        f"External test: {len(corpus.test_samples)} "
        f"({test_malware} malware, {len(corpus.test_samples) - test_malware} benign)"
    )


def _print_test_metrics(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    threshold: float,
) -> None:
    y_pred = (y_prob >= threshold).astype(int)
    print(f"\n{'EXTERNAL TEST':=^60}")
    print(f"  Threshold: {threshold:.3f}")
    print(f"  Precision: {precision_score(y_true, y_pred, zero_division=0):.4f}")
    print(f"  Recall:    {recall_score(y_true, y_pred, zero_division=0):.4f}")
    print(f"  F1:        {f1_score(y_true, y_pred, zero_division=0):.4f}")
    if len(np.unique(y_true)) > 1:
        print(f"  ROC AUC:   {roc_auc_score(y_true, y_prob):.4f}")
        print(f"  Avg Prec:  {average_precision_score(y_true, y_prob):.4f}")
        print(f"  Brier:     {brier_score_loss(y_true, y_prob):.4f}")
        rec_fp = recall_at_per_100M(y_true, y_prob)
        _L = _severity.DEFAULT_SEVERITY_LEVEL
        print(f"  Measured L{_L}: recall={rec_fp['level_budget_recall']:.4f}, "
              f"FP={rec_fp['level_budget_fp']}/{rec_fp['level_budget_fp_budget']} allowed "
              f"among {rec_fp['n_benign_holdout']} benigns")
        print(
            f"  Recall@FP/100M: L{_L}(deploy)={rec_fp[f'recall_at_{_L}_per_100M']:.4f} "
            f"50={rec_fp['recall_at_50_per_100M']:.4f} "
            f"100={rec_fp['recall_at_100_per_100M']:.4f} "
            f"300={rec_fp['recall_at_300_per_100M']:.4f} "
            f"500={rec_fp['recall_at_500_per_100M']:.4f} "
            f"(n_benign={rec_fp['n_benign_holdout']}, "
            f"min_resolvable={_format_min_observable(rec_fp['min_observable_per_100M'])})"
        )


def _format_min_observable(value: float | None) -> str:
    """Format the min_observable_per_100M metric for the human-readable summary
    log line. Handles the `None` (n_benign=0, FP/100M unmeasurable) case
    explicitly — see recall_at_per_100M for context.
    """
    if value is None:
        return "unmeasurable (n_ben=0)"
    return f"{value:.1f}/100M"


# k values reported by `recall_at_per_100M` on the canonical per-100M scale.
# As the benign corpus grows toward 100M, FP/M loses resolution in the strict
# region; per-100M lets us express finer-grained operating points. The new
# shared severity grid is L0..L100 (0, 1, 2, 3, 5, 10, 20, 30, 40, 50, 60, 70,
# 80, 90, 100); legacy L300/L500/L900 are gone from the deploy grid. L50 is
# the current default and autocollie's selection axis. Numbers here literally
# are FPs per 100M benigns — lower = stricter. The 500/900 entries below are
# retained as reporting-only views into the loose-tier ranking tail, not as
# deployable operating points.
# Emit recall/threshold at the FULL shared per-100M grid so every downstream
# consumer (autocollie screen/promote gates, check_azoth_regression, charts)
# can read the deploy-default operating point. Sourcing from the shared grid
# keeps this in lockstep with DEFAULT_SEVERITY_LEVEL instead of drifting: the
# old hardcoded (50,100,300,500,900) never emitted recall_at_4_per_100M (the L4
# default) — and 900 isn't even a grid level — so every recall-at-level gate
# silently fell back to PR_AUC.
RECALL_AT_PER_100M_KS: tuple[int, ...] = tuple(_severity._LEVELS_PER_100M)

# Hard invariant: the deploy operating point MUST be emitted, else recall-at-
# level gates compare against a missing field and degrade silently. Fail loud at
# import so a future DEFAULT_SEVERITY_LEVEL / grid edit can't drift them apart.
if _severity.DEFAULT_SEVERITY_LEVEL not in RECALL_AT_PER_100M_KS:
    raise RuntimeError(
        f"DEFAULT_SEVERITY_LEVEL={_severity.DEFAULT_SEVERITY_LEVEL} is not in the "
        f"emitted recall grid {RECALL_AT_PER_100M_KS}; "
        f"recall_at_{_severity.DEFAULT_SEVERITY_LEVEL}_per_100M would never be "
        "produced and recall-at-level gates would fall back silently. Add it to "
        "thresholds._LEVELS_PER_100M."
    )


def recall_at_per_100M(
    y_true: np.ndarray, y_prob: np.ndarray,
) -> dict[str, float | int]:
    """Recall at the shared resolution-adjusted level thresholds.

    L1 anchors the first observed benign FP; L25 is approximately one FP plus
    25 per hundred million samples, not a literal population-rate promise.
    The historical metric key names are retained for run-record compatibility.
    Separate recall_at_0fp / recall_at_1fp anchors expose the small-pool tradeoff.
    """
    n_benign = int(np.sum(y_true == 0))
    n_malware = int(np.sum(y_true == 1))
    # `min_observable_per_100M` is 1e8 / n_benign — the smallest non-zero FPR
    # resolvable with this holdout (one false positive over the benign pool).
    # Below this nominal rate floor, nearby levels usually resolve the same
    # first FP. Reporting the floor makes that limited resolution explicit.
    #
    # When n_benign == 0 the floor is mathematically infinite (no FP is
    # resolvable), but `float("inf")` isn't JSON-compliant — Python's encoder
    # emits the literal `Infinity` token, which crashes strict downstream
    # readers (autocollie run JSON writer + Go's strict parser). Emit `None`
    # (=> JSON null), documenting "FP/100M is unmeasurable here." Downstream
    # code that uses this metric must handle the None case.
    min_observable: float | None = (100_000_000.0 / n_benign) if n_benign > 0 else None
    out: dict[str, float | int] = {
        "n_benign_holdout": n_benign,
        "n_malware_holdout": n_malware,
        "min_observable_per_100M": min_observable,
    }
    if n_benign == 0 or n_malware == 0:
        for k in RECALL_AT_PER_100M_KS:
            out[f"recall_at_{int(k)}_per_100M"] = 0.0
            out[f"threshold_at_{int(k)}_per_100M"] = 1.0
        return out

    # Per-level recall via the SHARED operating-point threshold
    # (`_severity.quantile_severity_threshold`) — the EXACT definition deploy /
    # policy-search uses, so a candidate is screened at the operating point it
    # will ship at. The max(1, floor) rule means a small holdout reports recall@1FP
    # (a real *measured* ceiling) instead of collapsing to recall@0FP; the metric
    # is still coarse below ~2M benigns (the effective FP rate is ≥1/n_benign,
    # above the L50 target), but the *method* now matches deploy. `_severity` is
    # the aliased thresholds module (a local `thresholds` var would shadow it).
    benign_probs = y_prob[y_true == 0]
    malware_probs = y_prob[y_true == 1]
    # Below the shared method's 50-benign floor (returns None) there's no
    # measurable ceiling — and deploy can't operate there either, so these
    # routes are filtered upstream (autocollie --min-route-benign). Report
    # recall@0FP (malware outscoring every benign) as the honest coarse floor so
    # the metric stays well-defined and a perfectly-separable tiny holdout still
    # reads 1.0.
    zero_fp_threshold = float(np.nextafter(float(np.max(benign_probs)), np.inf))
    recall_at_0fp = float(np.mean(malware_probs >= zero_fp_threshold))
    # MEASURED anchors, in FP COUNTS rather than rates. Every per-100M level
    # below `min_observable_per_100M` prices a rate the holdout cannot resolve,
    # so on a small screen holdout these are the strictest points that are
    # actually observed — the like-for-like comparison to make between two
    # models there. Same key names, same convention, and now the same function
    # as the deploy-scale `route_policy_eval_oof.json` slice metrics, so a
    # screen anchor and a deploy anchor mean the same thing.
    for budget in (0, 1, 3):
        rec, thr, fp = _severity.recall_at_fp_budget(y_true, y_prob, budget)
        out[f"recall_at_{budget}fp"] = rec
        out[f"threshold_at_{budget}fp"] = thr
        out[f"fp_at_{budget}fp"] = fp
    # Explicit count-budget objective. Keep the historical interpolated grid
    # below for compatibility, but never confuse it with this measured target.
    level = _severity.DEFAULT_SEVERITY_LEVEL
    budget = _severity.resolution_adjusted_fp_budget(n_benign, level)
    rec, thr, fp = _severity.recall_at_fp_budget(y_true, y_prob, budget)
    out.update(level_budget_contract=1, level_budget_level=level,
               level_budget_fp_budget=budget, level_budget_fp=fp,
               level_budget_recall=rec, level_budget_threshold=thr)
    for k in RECALL_AT_PER_100M_KS:
        suffix = f"{int(k)}_per_100M"
        thr, _method = _severity.quantile_severity_threshold(
            benign_probs, target_per_million=k / 100.0,
        )
        if thr is None:
            out[f"recall_at_{suffix}"] = recall_at_0fp
            out[f"threshold_at_{suffix}"] = zero_fp_threshold
        else:
            out[f"recall_at_{suffix}"] = float(np.mean(malware_probs >= thr))
            out[f"threshold_at_{suffix}"] = float(thr)
    return out


def _selected_train_file_types(sorted_train: list[ExperimentSample]) -> np.ndarray:
    """Canonical training types in matrix order, from the corpus selection pass."""
    return np.asarray(
        [data.canonicalize_filetype(sample.file_type or "unknown") for sample in sorted_train],
        dtype=object,
    )


from .corpus_snapshot import stable_experiment


@stable_experiment
def run_experiment(
    db_path: Path | str,
    *,
    output_dir: Path | None = None,
    cache_dir: Path | None = None,
    n_workers: int = 0,
    seed: int = 42,
    train_samples: int = 10_000,
    max_test_samples: int = 0,
    n_folds: int = 2,
    holdout_fraction: float = 0.0,
    device: str | None = None,
    n_estimators: int = 220,
    max_depth: int = 6,
    learning_rate: float = 0.03,
    early_stopping_rounds: int = 25,
    min_child_weight: float = 5,
    min_child_samples: int | None = None,
    num_leaves: int | None = None,
    colsample_bytree: float = 0.8,
    subsample: float = 0.8,
    gamma: float = 0.0,
    reg_alpha: float = 0.0,
    reg_lambda: float = 1.0,
    beta: float = 1.0,
    learner: str = "litmus-xg",
    model_name: str = "litmus-xg",
    threshold_mode: str = "fbeta",
    threshold_fpr_target: float | None = None,
    hard_negative_fraction: float = 0.0,
    hard_negative_weight: float = 1.0,
    benign_filetype_weights: dict[str, float] | None = None,
    scale_pos_weight_mult: float = 1.0,
    max_delta_step: float = 0.0,
    boosting_type: str = "gbdt",
    extra_trees: bool = False,
    seed_search_k: int = 1,
    save_all_seeds: bool = False,
    test_natural_prevalence: bool = False,
    total_limit: int = 0,
    max_id: int = 0,
    drop_feature_prefixes: list[str] | None = None,
    monotone_constraints: dict[str, int] | None = None,
    min_malware_training_score: int = 0,
    refresh_cache_snapshot: bool = False,
    experiment_idea: str = "adhoc",
    route: str = "general",
    rerun_existing: bool = False,
) -> dict[str, object]:
    """Run a fast subsampled train cycle evaluated on the full external test bucket."""
    started = time.perf_counter()
    from .model_config import parse_ensemble_seeds, feature_spec_digest, pinned_feature_spec
    requested_seeds = parse_ensemble_seeds(os.getenv('COLLIMATOR_ENSEMBLE_SEEDS', ''))
    if requested_seeds is not None:
        seed_search_k = len(requested_seeds)
        save_all_seeds = len(requested_seeds) > 1
    # Capture all source identities before long-running work. Later edits must
    # not change a running process's checkpoint keys halfway through a fold.
    for stage in ("corpus", "features", "training"):
        cache_identity.code_revision(stage)
    # Pin the dataset to a single max(id) snapshot so concurrent inserts to the
    # hopper DB don't cause drift between this run and any others.
    pinned_max_id = _cached_snapshot_max_id(
        db_path,
        cache_dir,
        int(max_id),
        refresh=refresh_cache_snapshot,
    )
    log.info("dataset snapshot: max_id=%d", pinned_max_id)
    db_revision = cache_identity.database_revision(db_path)
    corpus_revision = _corpus_revision(db_path, db_revision)
    pinned_cohort = bool(os.getenv("AZOTH_CHECKPOINT_DIR", "").strip())
    evaluation_seed = int(os.getenv("EXP_EVAL_SEED", "42"))

    feature_cfg = features.feature_config_from_env()
    feature_env = _collimator_env()
    if drop_feature_prefixes is None:
        drop_feature_prefixes = features.configured_feature_drop_prefixes(feature_env)
    if drop_feature_prefixes:
        feature_env[features.FEATURE_DROP_PREFIXES_ENV] = ",".join(drop_feature_prefixes)
    else:
        feature_env.pop(features.FEATURE_DROP_PREFIXES_ENV, None)
    route_file_types = _route_file_types(route)
    train_config = {
        "n_folds": int(n_folds),
        "holdout_fraction": float(holdout_fraction),
        "device": device,
        "n_estimators": int(n_estimators),
        "max_depth": int(max_depth),
        "learning_rate": float(learning_rate),
        "early_stopping_rounds": int(early_stopping_rounds),
        "min_child_weight": float(min_child_weight),
        "min_child_samples": min_child_samples,
        "num_leaves": num_leaves,
        "colsample_bytree": float(colsample_bytree),
        "subsample": float(subsample),
        "gamma": float(gamma),
        "reg_alpha": float(reg_alpha),
        "reg_lambda": float(reg_lambda),
        "beta": float(beta),
        "threshold_mode": threshold_mode,
        "threshold_fpr_target": threshold_fpr_target,
        "hard_negative_fraction": float(hard_negative_fraction),
        "hard_negative_weight": float(hard_negative_weight),
        "benign_filetype_weights": benign_filetype_weights or {},
        "scale_pos_weight_mult": float(scale_pos_weight_mult),
        "max_delta_step": float(max_delta_step),
        "boosting_type": str(boosting_type),
        "extra_trees": bool(extra_trees),
    }
    # EXP_OOF_FOLD_EXCLUDE controls which OOF fold is held out from
    # training (see the row-selection branch below). It MUST participate
    # in the experiment_key — fold-A and fold-B select different rows
    # but share every other parameter, so without this they collide on
    # the same cached run and the second fold reuses the first fold's
    # bundle (the bug that broke azoth-oof-pipeline.sh's stage 2).
    _oof_fold_exclude_str = os.getenv("EXP_OOF_FOLD_EXCLUDE", "").strip()
    _oof_fold_exclude: int | None = None
    if _oof_fold_exclude_str in {"0", "1"}:
        _oof_fold_exclude = int(_oof_fold_exclude_str)
    experiment_spec: dict[str, object] = {
        "database_revision": db_revision,
        "code_revision": cache_identity.code_revision("training"),
        "feature_revision": cache_identity.code_revision("features"),
        "allowlist_revision": _allowlist_content_hash(feature_env),
        "evaluation_seed": evaluation_seed,
        "training_partitions": ["train"],
        "route": route,
        "route_file_types": list(route_file_types),
        "snapshot_max_id": int(pinned_max_id),
        "seed": int(seed),
        "seed_search_k": max(int(seed_search_k), 1),
        # save_all_seeds participates in the experiment_key so toggling between
        # picking-best (legacy) and averaged-ensemble (item A) deploy modes
        # produces distinct cached runs — they share training compute but
        # differ in shipped artifact and reported metrics, so reusing one for
        # the other would mask the contract change.
        "save_all_seeds": bool(save_all_seeds) and max(int(seed_search_k), 1) > 1,
        "oof_fold_exclude": _oof_fold_exclude,
        "train_samples": int(train_samples),
        "max_test_samples": int(max_test_samples),
        "test_natural_prevalence": bool(test_natural_prevalence),
        "total_limit": int(total_limit),
        "learner": learner,
        "model_name": model_name,
        "feature_config": _feature_config_dict(feature_cfg),
        "feature_env": feature_env,
        "train_config": train_config,
        "filters": {
            "min_sample_score": data.MIN_SAMPLE_SCORE,
            "min_malware_training_score": int(min_malware_training_score),
            "drop_feature_prefixes": list(drop_feature_prefixes or []),
            "monotone_constraints": monotone_constraints or {},
        },
    }
    if requested_seeds is not None:
        experiment_spec['ensemble_seeds'] = requested_seeds
    pinned_digest = feature_spec_digest(feature_env)
    if pinned_digest:
        experiment_spec['pinned_feature_spec_revision'] = pinned_digest
    exp_key = _experiment_key(experiment_spec)
    keyed_result_path = output_dir / "runs" / f"{exp_key}.json" if output_dir is not None else None
    if (keyed_result_path is not None and keyed_result_path.exists()
            and not rerun_existing and _restore_run_artifacts(output_dir, exp_key)):
        with open(keyed_result_path) as f:
            existing = json.load(f)
        payload = existing.get("experiment", existing)
        metrics = payload.get("sampled_test_metrics") or {}
        print(
            f"experiment already exists: {exp_key} "
            f"(route={payload.get('route', route)} idea={payload.get('idea', experiment_idea)})"
        )
        if metrics:
            print(
                "  previous metrics: "
                f"F1={float(metrics.get('f1', 0.0)):.6f} "
                f"P={float(metrics.get('precision', 0.0)):.6f} "
                f"R={float(metrics.get('recall', 0.0)):.6f} "
                f"AUC={float(metrics.get('roc_auc', 0.0)):.6f}"
            )
        print("  set EXP_RERUN=1 or --rerun-existing to force a replicate")
        return payload

    # --- Cache level 2: full matrices (corpus + feature config match) --------
    corpus_hash = (
        _corpus_cache_key(
            seed,
            train_samples,
            max_test_samples,
            min_malware_training_score,
            pinned_max_id,
            route,
            route_file_types,
            total_limit,
            test_natural_prevalence=test_natural_prevalence,
            oof_fold_exclude=_oof_fold_exclude,
            database_revision=corpus_revision,
            evaluation_seed=evaluation_seed,
        )
        if cache_dir
        else ""
    )
    # A saved selection survives ingestion; cached report-derived matrices do
    # not acquire that permission merely by sharing its corpus key.
    matrix_corpus_hash = (
        hashlib.sha256(f"{corpus_hash}:{db_revision}".encode()).hexdigest()
        if pinned_cohort else corpus_hash
    )
    matrix_hash = _matrix_cache_key(matrix_corpus_hash, feature_cfg, feature_env) if cache_dir else ""

    # Evaluation IDs/revisions describe the extracted inputs, even if the live
    # database changes later. Old caches without this evidence are rebuilt.
    test_row_ids: np.ndarray | None = None
    test_row_digests: np.ndarray | None = None
    cached_matrices = _load_matrix_cache(cache_dir, matrix_hash) if cache_dir else None
    if cached_matrices is not None:
        spec, X_train, y_train, X_test, y_test, train_file_types, test_row_ids, eval_revision = cached_matrices
        test_row_digests = _load_test_row_digests(cache_dir, matrix_hash)
        spec.bind_metric_contract()
        print(f"\nEXPERIMENT (cached matrices: {X_train.shape[0]} train, {X_test.shape[0]} test)")
    else:
        # --- Cache level 1: corpus row selections + file types ----------------
        if cache_dir and pinned_cohort and train_samples == max_test_samples == total_limit == 0:
            common_key = _corpus_cache_key(
                seed, 0, 0, min_malware_training_score, pinned_max_id, route, route_file_types, 0,
                test_natural_prevalence=test_natural_prevalence, oof_fold_exclude=None,
                database_revision=corpus_revision, evaluation_seed=evaluation_seed,
            )
            selection = dict(train_samples=0, max_test_samples=0, total_limit=0, seed=seed,
                             min_malware_training_score=min_malware_training_score,
                             max_id=pinned_max_id, route_file_types=route_file_types,
                             test_natural_prevalence=test_natural_prevalence,
                             evaluation_seed=evaluation_seed)
            cached_corpus = _shared_nightly_corpus(cache_dir, common_key, db_path, selection,
                                                  _oof_fold_exclude)
        else:
            cached_corpus = _load_corpus_cache(cache_dir, corpus_hash) if cache_dir else None
        if cached_corpus is not None:
            corpus, train_file_types = cached_corpus
        else:
            corpus = sample_partitioned_reports(
                db_path,
                train_samples=train_samples,
                max_test_samples=max_test_samples,
                seed=seed,
                total_limit=total_limit,
                min_malware_training_score=min_malware_training_score,
                max_id=pinned_max_id,
                route_file_types=route_file_types,
                test_natural_prevalence=test_natural_prevalence,
                evaluation_seed=evaluation_seed,
            )
            sorted_train = sorted(corpus.train_samples, key=lambda s: s.row_id)
            train_file_types = _selected_train_file_types(sorted_train)
            if cache_dir and (pinned_cohort or cache_identity.database_revision(db_path) == db_revision):
                _save_corpus_cache(cache_dir, corpus_hash, corpus, train_file_types)
        _print_dataset_summary(corpus)

        if len(corpus.train_samples) < 10:
            raise ValueError(f"only {len(corpus.train_samples)} sampled training rows, need at least 10")

        # Sort corpus to match DB extraction order (by row_id).
        sorted_train = sorted(corpus.train_samples, key=lambda s: s.row_id)
        sorted_test = sorted(corpus.test_samples, key=lambda s: s.row_id)

        log.info("pass 1: building vocabulary (worker-local DB fetching)")
        train_ids_labels = [(s.row_id, s.label) for s in sorted_train]
        vocab_options = {}
        shared_vocab_dir = os.getenv("COLLIMATOR_SHARED_VOCAB_DIR", "").strip()
        if shared_vocab_dir:
            vocab_options["shared_cache_dir"] = Path(shared_vocab_dir)
            vocab_options["row_folds"] = (data.oof_fold_of(s.group_id) for s in sorted_train)
        if cache_dir is not None:
            # Use the same selected labels as counting/extraction. Rechecking
            # live labels races ingestion and adds a scan of every training row.
            log.info("keying vocabulary recovery from %s selected IDs and labels (no database scan)",
                     f"{len(train_ids_labels):,}")
            vocab_key = features.vocabulary_identity(db_path, train_ids_labels)
            prefix = "vocabulary_shared" if shared_vocab_dir else "vocabulary"
            vocab_options["checkpoint_dir"] = cache_dir / f"{prefix}_{vocab_key}"
        spec = pinned_feature_spec(feature_env)
        if spec is None:
            spec = features.build_vocab_from_db(
                db_path,
                train_ids_labels,
                n_workers=n_workers,
                **vocab_options,
            )
        else:
            log.info('replaying accepted vocabulary (%d features)', spec.total_features)

        spec.bind_metric_contract()

        log.info("pass 2: extracting all features (worker-local DB fetching)")
        # Keep the requested maximum intact: vocabulary admission can recover
        # from temporary pressure, and extraction gets its own current budget.
        extraction_workers = features.clamp_workers_to_available_ram(n_workers)
        extracted_identity = {}
        X_train, y_train, X_test, y_test = features.extract_partitioned_from_db(
            db_path,
            train_ids_labels,
            [(s.row_id, s.label) for s in sorted_test],
            spec,
            n_workers=extraction_workers,
            identity=extracted_identity,
        )
        test_row_ids = extracted_identity["test_row_ids"]
        test_row_digests = extracted_identity.get("test_row_digests")
        eval_revision = extracted_identity["evaluation_revision"]
        # Deleted/invalid reports are dropped by extraction. Keep training
        # file-type weights aligned with the actual matrix rows as well.
        if len(extracted_identity["train_row_ids"]) != len(train_ids_labels):
            selected_ids = np.fromiter((rid for rid, _ in train_ids_labels), dtype=np.int64)
            train_file_types = train_file_types[np.searchsorted(selected_ids, extracted_identity["train_row_ids"])]
            del selected_ids
        del extracted_identity
        del train_ids_labels
        # Captured IDs/labels now live in aligned arrays and the on-disk cohort.
        # Millions of Python sample objects and two sorted lists are otherwise
        # retained throughout every seed's fit for no further use.
        del corpus, cached_corpus, sorted_train, sorted_test, vocab_options

        if cache_dir and cache_identity.database_revision(db_path) == db_revision:
            _save_matrix_cache(
                cache_dir, matrix_hash, spec, X_train, y_train, X_test, y_test,
                train_file_types, test_row_ids=test_row_ids,
                evaluation_revision=eval_revision, test_row_digests=test_row_digests,
            )

    # Experiment 38: Semantic Clustering.
    if "clusters" in features.feature_config_from_env().enabled_groups:
        log.info("clustering benign training samples...")
        from sklearn.cluster import KMeans
        benign_indices = np.where(y_train == 0)[0]
        if len(benign_indices) >= 50:
            kmeans = KMeans(n_clusters=50, random_state=seed, n_init=10).fit(X_train[benign_indices])
            train_clusters = kmeans.predict(X_train)
            train_dists = kmeans.transform(X_train).min(axis=1)
            test_clusters = kmeans.predict(X_test)
            test_dists = kmeans.transform(X_test).min(axis=1)

            # Find the start index of Group 21: Semantic Clusters.
            cluster_start_idx = -1
            for i, name in enumerate(spec.feature_names):
                if name == "cluster:0":
                    cluster_start_idx = i
                    break

            if cluster_start_idx != -1:
                log.info("applying cluster IDs and distances to feature matrices...")
                # Convert to LIL for efficient row-wise modification of specific columns.
                X_train_lil = X_train.tolil()
                for i, (c_id, dist) in enumerate(zip(train_clusters, train_dists)):
                    if 0 <= c_id < 50:
                        X_train_lil[i, cluster_start_idx + c_id] = 1.0
                    X_train_lil[i, cluster_start_idx + 50] = float(dist)
                X_train = X_train_lil.tocsr()

                X_test_lil = X_test.tolil()
                for i, (c_id, dist) in enumerate(zip(test_clusters, test_dists)):
                    if 0 <= c_id < 50:
                        X_test_lil[i, cluster_start_idx + c_id] = 1.0
                    X_test_lil[i, cluster_start_idx + 50] = float(dist)
                X_test = X_test_lil.tocsr()
            else:
                log.warning("clustering enabled but 'cluster:0' feature not found in spec")
    if drop_feature_prefixes:
        X_train, pruned_spec = features.drop_feature_prefixes(X_train, spec, drop_feature_prefixes)
        X_test, _ = features.drop_feature_prefixes(X_test, spec, drop_feature_prefixes)
        spec = pruned_spec
        log.info(
            "dropped feature prefixes for experiment: %s (%d features remain)",
            drop_feature_prefixes, spec.total_features,
        )
    # Constraints must be explicit: presence includes benign evidence too.
    constraints = monotone_constraints or None

    # Best-of-K seed search: train K models with seeds [seed, seed+1, ..., seed+K-1],
    # ship the one with highest holdout recall@L50 (= 50 FP/100M = 0.5 FP/M, the
    # deployed operating point) with F1 fallback when recall@L50 is unresolvable
    # on tiny holdouts.  K=1 (default) is
    # the single-fit current behavior.  Corpus + matrix are reused across attempts
    # — only the model fit varies — so wall clock is K × model_fit, not K × full_pipeline.
    seed_search_k = max(int(seed_search_k), 1)
    seed_search_results: list[dict[str, float | int]] = []
    result = None
    sampled_test_metrics: dict[str, float] = {}
    winning_seed = int(seed)
    winning_idx = 0
    best_score = -math.inf
    # When `save_all_seeds=True` and seed_search_k>1, we deploy the *averaged*
    # ensemble across all K seeds rather than the best single seed. We keep
    # every trained model and its test-time probabilities here so we can both
    # (a) recompute sampled_test_metrics on the averaged scores below, and
    # (b) write each member to the multi-seed bundle layout.
    all_attempt_models: list[Any] = []
    all_attempt_seeds: list[int] = []
    all_attempt_probs: list[np.ndarray] = []

    seed_sequence = requested_seeds if requested_seeds is not None else list(range(int(seed), int(seed)+seed_search_k))
    for k_idx, attempt_seed in enumerate(seed_sequence):
        if seed_search_k > 1:
            log.info("seed-search attempt %d/%d (seed=%d)", k_idx + 1, seed_search_k, attempt_seed)
        attempt_started = time.perf_counter()
        attempt_result = train.train(
            X_train,
            y_train,
            train.TrainConfig(
                learner=learner,
                seed=attempt_seed,
                device=device,
                n_folds=n_folds,
                n_estimators=n_estimators,
                max_depth=max_depth,
                learning_rate=learning_rate,
                early_stopping_rounds=early_stopping_rounds,
                min_child_weight=min_child_weight,
                min_child_samples=min_child_samples,
                num_leaves=num_leaves,
                colsample_bytree=colsample_bytree,
                subsample=subsample,
                gamma=gamma,
                reg_alpha=reg_alpha,
                reg_lambda=reg_lambda,
                beta=beta,
                threshold_mode=threshold_mode,
                threshold_fpr_target=threshold_fpr_target,
                hard_negative_fraction=hard_negative_fraction,
                hard_negative_weight=hard_negative_weight,
                benign_filetype_weights=benign_filetype_weights or {},
                scale_pos_weight_mult=scale_pos_weight_mult,
                max_delta_step=max_delta_step,
                boosting_type=boosting_type,
                extra_trees=extra_trees,
                monotone_constraints=constraints,
                holdout_fraction=holdout_fraction,
            ),
            feature_names=spec.feature_names,
            sample_file_types=train_file_types,
        )

        attempt_metrics: dict[str, float] = {}
        attempt_probs: np.ndarray | None = None
        if X_test.shape[0] > 0:
            attempt_probs = predict_proba(attempt_result.model, X_test)
            if k_idx == 0:
                _print_test_metrics(y_test, attempt_probs, attempt_result.optimal_threshold)
            y_pred = (attempt_probs >= attempt_result.optimal_threshold).astype(int)
            attempt_metrics = {
                "precision": float(precision_score(y_test, y_pred, zero_division=0)),
                "recall": float(recall_score(y_test, y_pred, zero_division=0)),
                "f1": float(f1_score(y_test, y_pred, zero_division=0)),
                "roc_auc": float(roc_auc_score(y_test, attempt_probs)) if len(np.unique(y_test)) > 1 else 0.0,
                "avg_precision": (
                    float(average_precision_score(y_test, attempt_probs)) if len(np.unique(y_test)) > 1 else 0.0
                ),
                "brier": float(brier_score_loss(y_test, attempt_probs)) if len(np.unique(y_test)) > 1 else 0.0,
            }
            attempt_metrics.update(recall_at_per_100M(y_test, attempt_probs))
        elif k_idx == 0:
            print("\nNo external test rows available.")
        all_attempt_models.append(attempt_result.model)
        all_attempt_seeds.append(int(attempt_seed))
        if attempt_probs is not None:
            all_attempt_probs.append(attempt_probs)

        # Select seeds by measured recall at the configured level's FP count
        # allowance. F1 is only a fallback when class coverage is unavailable.
        attempt_score = float(attempt_metrics.get("level_budget_recall",
                              attempt_metrics.get("f1", 0.0)))
        seed_search_results.append({
            "seed": attempt_seed,
            "f1": float(attempt_metrics.get("f1", 0.0)),
            "roc_auc": float(attempt_metrics.get("roc_auc", 0.0)),
            "avg_precision": float(attempt_metrics.get("avg_precision", 0.0)),
            "level_budget_recall": float(attempt_metrics.get("level_budget_recall", 0.0)),
            "recall_at_50_per_100M": float(attempt_metrics.get("recall_at_50_per_100M", 0.0)),
            "wall_s": float(time.perf_counter() - attempt_started),
            "keyword_selection": getattr(attempt_result, "keyword_selection", {}),
        })
        if seed_search_k > 1:
            log.info(
                "seed-search attempt %d/%d done: F1=%.4f AUC=%.4f recall@L50/100M=%.4f (%.1fs)",
                k_idx + 1, seed_search_k,
                attempt_metrics.get("f1", 0.0), attempt_metrics.get("roc_auc", 0.0),
                attempt_metrics.get("recall_at_50_per_100M", 0.0),
                seed_search_results[-1]["wall_s"],
            )

        if attempt_score > best_score:
            best_score = attempt_score
            result = attempt_result
            sampled_test_metrics = attempt_metrics
            winning_seed = attempt_seed
            winning_idx = k_idx

    if seed_search_k > 1:
        log.info(
            "seed-search winner: attempt %d/%d (seed=%d, score=%.4f)",
            winning_idx + 1, seed_search_k, winning_seed, best_score,
        )

    # Multi-seed averaging (item A): when save_all_seeds=True with K>1, the
    # deployed bundle ships every member, and at predict time litmus averages
    # their probabilities. The reported sampled_test_metrics should reflect
    # *that* averaged ensemble — not the best single seed — so the metric
    # autocollie compares against the baseline matches what the runtime
    # actually emits.
    deploy_averaged = bool(save_all_seeds) and len(all_attempt_models) > 1 \
        and len(all_attempt_probs) == len(all_attempt_models)
    averaged_threshold: float | None = None
    if deploy_averaged:
        # Mean of K seed probabilities, in f64 for summation stability then
        # cast back to f32 (matches what litmus emits on the same files).
        ensemble_probs = (
            np.mean([p.astype(np.float64) for p in all_attempt_probs], axis=0)
            .astype(np.float32)
        )
        # Re-pick the threshold on the AVERAGED probabilities. Reusing the
        # winning single-seed threshold is wrong: averaging compresses the
        # variance of the score distribution (~K reduction), so the same
        # numeric cutoff falls at a materially different quantile. The
        # deployed score-to-class mapping must correspond to a threshold
        # the trainer would actually pick on the averaged distribution.
        try:
            averaged_threshold = float(train._select_threshold(
                y_test.astype(int), ensemble_probs,
                mode=threshold_mode, beta=float(beta), max_fpr=threshold_fpr_target,
            ))
        except (ValueError, IndexError) as exc:
            # Degenerate test set (single class, all-zero probs, etc.) —
            # fall back to the winner's threshold and surface the reason
            # rather than silently shipping a 0.5 default.
            averaged_threshold = float(result.optimal_threshold)
            log.warning(
                "averaged-ensemble threshold selection failed (%s); "
                "falling back to winner's threshold %.4f",
                exc, averaged_threshold,
            )
        y_pred = (ensemble_probs >= averaged_threshold).astype(int)
        multi_class = len(np.unique(y_test)) > 1
        sampled_test_metrics = {
            "precision": float(precision_score(y_test, y_pred, zero_division=0)),
            "recall": float(recall_score(y_test, y_pred, zero_division=0)),
            "f1": float(f1_score(y_test, y_pred, zero_division=0)),
            "roc_auc": float(roc_auc_score(y_test, ensemble_probs)) if multi_class else 0.0,
            "avg_precision": float(average_precision_score(y_test, ensemble_probs)) if multi_class else 0.0,
            "brier": float(brier_score_loss(y_test, ensemble_probs)) if multi_class else 0.0,
            "threshold": averaged_threshold,
            **recall_at_per_100M(y_test, ensemble_probs),
        }
        log.info(
            "seed-search averaged ensemble (K=%d): "
            "F1=%.4f AUC=%.4f recall@L50/100M=%.4f threshold=%.4f (re-picked on averaged probs)",
            len(all_attempt_models),
            sampled_test_metrics["f1"],
            sampled_test_metrics["roc_auc"],
            sampled_test_metrics.get("recall_at_50_per_100M", 0.0),
            averaged_threshold,
        )

    results = {
        "evaluation_revision": eval_revision,
        "training_partitions": ["train"],
        "score_space": "raw",
        "model_name": model_name,
        "experiment_key": exp_key,
        "idea": experiment_idea,
        "route": route,
        "experiment_spec": experiment_spec,
        "experiment_tag": os.getenv("COLLIMATOR_EXPERIMENT_TAG", ""),
        "learner": learner,
        "device": device or "auto",
        "train_rows": int(X_train.shape[0]),
        "test_rows": int(X_test.shape[0]),
        "n_features": int(spec.total_features),
        "keyword_vocab_sizes": {source: len(words) for source, words in spec.keyword_vocabs.items()},
        "keyword_selection": [
            {"seed": member_seed, "sources": getattr(member, "_keyword_selection_stats", {})}
            for member_seed, member in zip(all_attempt_seeds, all_attempt_models, strict=True)
        ],
        "drop_feature_prefixes": list(drop_feature_prefixes or []),
        "feature_config": _feature_config_dict(feature_cfg),
        "feature_env": feature_env,
        "train_config": train_config,
        "train_metrics": result.metrics,
        "sampled_test_metrics": sampled_test_metrics,
        # Row IDs that produced `sampled_test_metrics` above. autocollie
        # uses this to score the *deployed* bundle on the same rows
        # (azoth_score_deployed.py --row-ids-file), so promote decisions
        # compare apples-to-apples instead of comparing the candidate's
        # screen holdout against the deployed model's larger test
        # partition slice. Falls back to [] when the matrix cache is
        # pre-row_ids schema (autocollie will degrade to legacy
        # baseline rather than crash).
        "test_sample_row_ids": (
            [int(x) for x in test_row_ids.tolist()]
            if test_row_ids is not None else []
        ),
        # One 8-byte digest per row above (base64, little-endian): lets a later run measure
        # how much of this evaluation cohort has changed instead of only whether it has.
        "test_sample_row_digests": _digests_for_json(
            test_row_digests, 0 if test_row_ids is None else len(test_row_ids)),
        # When deploy_averaged, this is the threshold re-picked on the
        # AVERAGED ensemble's probabilities (matches what the deployment
        # would actually classify at). Otherwise it's the single trained
        # model's optimal threshold.
        "threshold": (
            averaged_threshold if (deploy_averaged and averaged_threshold is not None)
            else float(result.optimal_threshold)
        ),
        "split_summary": result.split_summary,
        "db_path": str(db_path),
        # `seed` is the seed of the SHIPPED model (the seed-search winner). The
        # operator-supplied seed is in experiment_spec.seed.  When seed_search_k=1
        # they're identical.
        "seed": int(winning_seed),
        "seed_search_k": seed_search_k,
        "seed_search_winner_index": winning_idx,
        "seed_search_results": seed_search_results,
        "save_all_seeds": bool(deploy_averaged),
        "n_seed_models_shipped": len(all_attempt_models) if deploy_averaged else 1,
        "ensemble_seeds": all_attempt_seeds if deploy_averaged else [int(winning_seed)],
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "elapsed_seconds": float(time.perf_counter() - started),
        "snapshot_max_id": int(pinned_max_id),
    }
    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        runs_dir = output_dir / "runs"
        runs_dir.mkdir(exist_ok=True)
        # Export once in a private directory. Concurrent routes must never copy
        # models or provenance from each other's shared output files.
        with tempfile.TemporaryDirectory(dir=output_dir) as temporary:
            staged = Path(temporary)
            spec.save(staged / "feature_spec.json")
            ext = "txt" if learner == "azoth" else "json"
            if deploy_averaged:
                for member_seed, member in zip(all_attempt_seeds, all_attempt_models, strict=True):
                    export.save_model(member, staged / "models" / f"seed_{member_seed}.{ext}")
            else:
                export.save_model(result.model, staged / f"model.{ext}")
            cache_identity.write_training_provenance(staged)
            # Publish the result last: it is the marker that all artifacts exist.
            keyed_result_path.unlink(missing_ok=True)
            for name in ("model.txt", "model.json", "model.onnx", "models"):
                previous = runs_dir / f"{exp_key}_{name}"
                if previous.is_dir():
                    shutil.rmtree(previous)
                else:
                    previous.unlink(missing_ok=True)
            for source in staged.iterdir():
                destination = runs_dir / f"{exp_key}_{source.name}"
                os.replace(source, destination)
            bundle.atomic_write_json(keyed_result_path, results)
        if not _restore_run_artifacts(output_dir, exp_key):
            raise RuntimeError(f"incomplete artifacts for experiment {exp_key}")
        export.save_run_summary(kind="experiment", payload=results, output_dir=output_dir)
        log.info("saved keyed experiment summary to %s", keyed_result_path)
    return results
