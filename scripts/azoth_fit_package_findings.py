#!/usr/bin/env python3
"""Fit and export a package-finding specialist from a pinned training manifest."""

import argparse
import hashlib
import json
from pathlib import Path
from typing import Iterator

import lightgbm as lgb
import numpy as np
from scipy import sparse

from collimator import bundle, cache_identity, data, features
from collimator.corpus_snapshot import frozen_corpus
from collimator.export import export_lightgbm_onnx


def write_bundle(booster: lgb.Booster, spec: features.FeatureSpec, output: Path) -> None:
    booster.save_model(str(output / "model.txt"))
    if not export_lightgbm_onnx(booster, spec.total_features, output / "model.onnx"):
        raise RuntimeError("LightGBM ONNX export failed")
    spec.save(output / "feature_spec.json")


def write_package_provenance(output: Path) -> dict:
    provenance = cache_identity.write_training_provenance(output)
    provenance["native_model_sha256"] = hashlib.sha256((output / "model.txt").read_bytes()).hexdigest()
    bundle.atomic_write_json(output / "training_provenance.json", provenance)
    return provenance


def load_training_seed(root: Path, spec: features.FeatureSpec) -> tuple[lgb.Booster, str]:
    cache_identity.require_reserved_dev(root)
    seed_spec = features.FeatureSpec.load(root / "feature_spec.json")
    if (not seed_spec.package_findings_v1 or seed_spec.standardized or seed_spec.version != spec.version
            or seed_spec.abi_version != spec.abi_version or seed_spec.feature_names != spec.feature_names):
        raise ValueError(f"{root}: training seed has a different package feature layout")
    provenance = json.loads((root / "training_provenance.json").read_text())
    raw = (root / "model.txt").read_bytes()
    fingerprint = hashlib.sha256(raw).hexdigest()
    if fingerprint != provenance.get("native_model_sha256"):
        raise ValueError(f"{root}: native seed does not match its recorded digest")
    seed = lgb.Booster(model_str=raw.decode("utf-8"))
    if seed.num_feature() != spec.total_features:
        raise ValueError(f"{root}: native seed width does not match the feature spec")
    return seed, fingerprint


def training_rows(entries: list[dict], benign_limit: int | None, malware_limit: int | None,
                  *, preserve_manifest_order: bool = False) -> list[tuple[int, int]]:
    by_label: dict[int, list[dict]] = {0: [], 1: []}
    for entry in entries:
        label = int(entry["label"])
        if label not in by_label:
            raise ValueError(f"invalid training label {label}")
        by_label[label].append(entry)
    rows = []
    for label, limit in ((0, benign_limit), (1, malware_limit)):
        group = by_label[label]
        if limit is not None:
            group.sort(key=lambda row: row["group_id"])
            group = group[:limit]
        rows.extend((int(row["row_id"]), label) for row in group)
    if preserve_manifest_order:
        selected = set(rows)
        ordered = [(int(row["row_id"]), int(row["label"])) for row in entries]
        return [row for row in ordered if row in selected]
    return sorted(rows)


def augmentation_reports(paths: tuple[Path, ...], labels_by_sha: dict[str, int],
                         input_digests: list[str]) -> Iterator[tuple[dict, int]]:
    seen = set()
    for path in paths:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for line_number, line in enumerate(source, 1):
                digest.update(line)
                record = json.loads(line)
                report = record.get("cleave_result", record) if isinstance(record, dict) else None
                sha = features.primary_file(report).get("sha") if isinstance(report, dict) else None
                if not isinstance(sha, str) or sha not in labels_by_sha:
                    raise ValueError(f"{path}:{line_number}: archive is outside the validated training rows")
                if sha in seen:
                    raise ValueError(f"{path}:{line_number}: duplicate archive augmentation")
                seen.add(sha)
                yield report, labels_by_sha[sha]
        input_digests.append(digest.hexdigest())


def fit(db: str, manifest: Path, output: Path, workers: int, *,
        benign_limit: int | None = None, malware_limit: int | None = None,
        member_shape_vocab: Path | None = None, boost_from_average: bool = True,
        preserve_manifest_order: bool = False, augment_reports: tuple[Path, ...] = (),
        augmentation_weight: float = 1.0, init_model: Path | None = None, boosting_rounds: int = 300) -> None:
    manifest_bytes = manifest.read_bytes()
    entries = json.loads(manifest_bytes)["train"]
    train = training_rows(entries, benign_limit, malware_limit, preserve_manifest_order=preserve_manifest_order)
    ids = [row_id for row_id, _ in train]
    if len(set(ids)) != len(ids) or {label for _, label in train} != {0, 1}:
        raise ValueError("training manifest requires unique row IDs and both binary labels")
    vocabulary_bytes = member_shape_vocab.read_bytes() if member_shape_vocab else None
    names = json.loads(vocabulary_bytes) if vocabulary_bytes is not None else None
    spec = features.FeatureSpec.package_findings(names)
    seed, seed_fingerprint = load_training_seed(init_model, spec) if init_model is not None else (None, None)
    weights_by_id = {int(row["row_id"]): float(row["weight"]) for row in entries if "weight" in row}
    weights = np.array([weights_by_id.get(row_id, 1.0) for row_id in ids], dtype=np.float32)
    if not np.isfinite(weights).all() or not (weights > 0).all():
        raise ValueError("training weights must be positive and finite")
    limits = np.finfo(np.float32)
    if not limits.smallest_subnormal <= augmentation_weight <= limits.max:
        raise ValueError("augmentation weight must be positive and finite in float32")
    matrices, labels, kept_ids = [], [], []
    with frozen_corpus(db):
        keys = data.split_keys(db, ids)
        if len(keys) != len(ids) or any(data.partition_of(key) != "train" for key in keys.values()):
            raise ValueError("training manifest must contain only eligible canonical training rows")
        with data._connect(db, repeatable_read=True) as conn:
            current = {}
            for chunk in data._chunks(ids, 900):
                clause, params = data._in(conn, "id", chunk)
                query = f"SELECT id, label, sha256 FROM samples WHERE {clause}"
                current.update((int(row_id), (label, sha)) for row_id, label, sha in data._execute(conn, query, params))
            if any(row_id not in current or current[row_id][0] != ("bad" if label else "good") for row_id, label in train):
                raise ValueError("training labels changed; regenerate the manifest")
        for block, block_labels in features.extract_labeled_from_db_batches(
            db, train, spec, n_workers=workers, batch_size=192, kept_ids=kept_ids,
        ):
            matrices.append(block)
            labels.append(block_labels)
    if np.concatenate(kept_ids).tolist() != ids:
        raise ValueError("training reports were missing from the pinned manifest")
    capture_digests = []
    if augment_reports:
        sha_labels = {}
        for row_id, label in train:
            sha = current[row_id][1]
            sha_labels[sha if isinstance(sha, str) else bytes(sha).hex()] = label
        stream = augmentation_reports(augment_reports, sha_labels, capture_digests)
        extra = list(features.extract_stream_batches(stream, spec, n_workers=1, batch_size=24))
        if not extra:
            raise ValueError("the augmentation reports contained no training rows")
        for block, block_labels in extra:
            matrices.append(block)
            labels.append(block_labels)
        extra_rows = sum(len(block_labels) for _, block_labels in extra)
        weights = np.r_[weights, np.full(extra_rows, augmentation_weight, dtype=np.float32)]
    matrix = sparse.vstack(matrices, format="csr")
    y = np.concatenate(labels)
    inputs_digest = hashlib.sha256(repr(matrix.shape).encode())
    for array in (matrix.indptr, matrix.indices, matrix.data, y, weights):
        inputs_digest.update(array.tobytes())
    classifier = lgb.LGBMClassifier(
        n_estimators=boosting_rounds, num_leaves=48, max_depth=10, min_child_samples=24,
        learning_rate=0.035, reg_lambda=5.0, colsample_bytree=0.8,
        subsample=0.9, subsample_freq=1, random_state=42, n_jobs=workers,
        deterministic=True, force_col_wise=True, boost_from_average=boost_from_average, verbosity=-1,
    )
    classifier.fit(matrix, y, sample_weight=weights if weights_by_id or augment_reports else None, init_model=seed)
    output.mkdir(parents=True, exist_ok=False)
    write_bundle(classifier.booster_, spec, output)
    write_package_provenance(output)
    bundle.atomic_write_json(output / "fit_inputs.json", {
        "training_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "training_matrix_sha256": inputs_digest.hexdigest(),
        "training_rows": len(ids),
        "training_malicious": sum(label for _, label in train),
        "augmentation_rows": len(y) - len(ids),
        "augmentation_report_sha256": capture_digests,
        "augmentation_weight": augmentation_weight if augment_reports else None,
        "benign_limit": benign_limit,
        "malware_limit": malware_limit,
        "preserve_manifest_order": preserve_manifest_order,
        "member_shape_vocab_sha256": hashlib.sha256(vocabulary_bytes).hexdigest() if vocabulary_bytes is not None else None,
        "feature_spec_version": spec.version,
        "initial_model_sha256": seed_fingerprint,
        "initial_model_iterations": seed.current_iteration() if seed is not None else None,
        "model_params": classifier.get_params(),
    })


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--benign-limit", type=int)
    parser.add_argument("--malware-limit", type=int)
    parser.add_argument("--member-shape-vocab", type=Path)
    parser.add_argument("--boost-from-average", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--preserve-manifest-order", action="store_true",
                        help="Retain the manifest row order after applying any limits")
    parser.add_argument("--augment-report", type=Path, action="append", default=[],
                        help="Add analyzed archive reports from a JSONL capture of validated training rows")
    parser.add_argument("--augmentation-weight", type=float, default=1.0)
    parser.add_argument("--init-model", type=Path, help="Continue from a package bundle with matching train-only provenance.")
    parser.add_argument("--boosting-rounds", type=int, default=300, help="Number of new trees to fit.")
    args = parser.parse_args()
    if any(value is not None and value < 1 for value in (args.workers, args.benign_limit, args.malware_limit, args.boosting_rounds)):
        parser.error("worker count, boosting rounds and class limits must be positive")
    fit(args.db, args.manifest, args.output, args.workers,
        benign_limit=args.benign_limit, malware_limit=args.malware_limit,
        member_shape_vocab=args.member_shape_vocab, boost_from_average=args.boost_from_average,
        preserve_manifest_order=args.preserve_manifest_order, augment_reports=tuple(args.augment_report),
        augmentation_weight=args.augmentation_weight, init_model=args.init_model, boosting_rounds=args.boosting_rounds)


if __name__ == "__main__":
    main()
