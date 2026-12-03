#!/usr/bin/env python3
"""Fit and export a package-finding specialist from a pinned training manifest."""

import argparse
import hashlib
import json
from pathlib import Path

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


def training_rows(entries: list[dict], benign_limit: int | None, malware_limit: int | None) -> list[tuple[int, int]]:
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
    return sorted(rows)


def fit(db: str, manifest: Path, output: Path, workers: int, *,
        benign_limit: int | None = None, malware_limit: int | None = None,
        member_shape_vocab: Path | None = None, boost_from_average: bool = True) -> None:
    manifest_bytes = manifest.read_bytes()
    entries = json.loads(manifest_bytes)["train"]
    train = training_rows(entries, benign_limit, malware_limit)
    ids = [row_id for row_id, _ in train]
    if len(set(ids)) != len(ids) or {label for _, label in train} != {0, 1}:
        raise ValueError("training manifest requires unique row IDs and both binary labels")
    names = json.loads(member_shape_vocab.read_text()) if member_shape_vocab else None
    spec = features.FeatureSpec.package_findings(names)
    weights_by_id = {int(row["row_id"]): float(row["weight"]) for row in entries if "weight" in row}
    weights = np.array([weights_by_id.get(row_id, 1.0) for row_id in ids], dtype=np.float32)
    if not np.isfinite(weights).all() or not (weights > 0).all():
        raise ValueError("training weights must be positive and finite")
    matrices, labels, kept_ids = [], [], []
    with frozen_corpus(db):
        keys = data.split_keys(db, ids)
        if len(keys) != len(ids) or any(data.partition_of(key) != "train" for key in keys.values()):
            raise ValueError("training manifest must contain only eligible canonical training rows")
        with data._connect(db, repeatable_read=True) as conn:
            current = {}
            for chunk in data._chunks(ids, 900):
                clause, params = data._in(conn, "id", chunk)
                query = f"SELECT id, label FROM samples WHERE {clause}"
                current.update((int(row_id), label) for row_id, label in data._execute(conn, query, params))
            if any(current.get(row_id) != ("bad" if label else "good") for row_id, label in train):
                raise ValueError("training labels changed; regenerate the manifest")
        for block, block_labels in features.extract_labeled_from_db_batches(
            db, train, spec, n_workers=workers, batch_size=192, kept_ids=kept_ids,
        ):
            matrices.append(block)
            labels.append(block_labels)
    if np.concatenate(kept_ids).tolist() != ids:
        raise ValueError("training reports were missing from the pinned manifest")
    matrix = sparse.vstack(matrices, format="csr")
    y = np.concatenate(labels)
    inputs_digest = hashlib.sha256(repr(matrix.shape).encode())
    for array in (matrix.indptr, matrix.indices, matrix.data, y, weights):
        inputs_digest.update(array.tobytes())
    classifier = lgb.LGBMClassifier(
        n_estimators=300, num_leaves=48, max_depth=10, min_child_samples=24,
        learning_rate=0.035, reg_lambda=5.0, colsample_bytree=0.8,
        subsample=0.9, subsample_freq=1, random_state=42, n_jobs=workers,
        deterministic=True, force_col_wise=True, boost_from_average=boost_from_average, verbosity=-1,
    )
    classifier.fit(matrix, y, sample_weight=weights if weights_by_id else None)
    output.mkdir(parents=True, exist_ok=False)
    write_bundle(classifier.booster_, spec, output)
    cache_identity.write_training_provenance(output)
    bundle.atomic_write_json(output / "fit_inputs.json", {
        "training_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "training_matrix_sha256": inputs_digest.hexdigest(),
        "training_rows": len(ids),
        "training_malicious": sum(label for _, label in train),
        "benign_limit": benign_limit,
        "malware_limit": malware_limit,
        "member_shape_vocab_sha256": hashlib.sha256(member_shape_vocab.read_bytes()).hexdigest() if member_shape_vocab else None,
        "feature_spec_version": spec.version,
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
    args = parser.parse_args()
    if any(value is not None and value < 1 for value in (args.workers, args.benign_limit, args.malware_limit)):
        parser.error("worker count and class limits must be positive")
    fit(args.db, args.manifest, args.output, args.workers,
        benign_limit=args.benign_limit, malware_limit=args.malware_limit,
        member_shape_vocab=args.member_shape_vocab, boost_from_average=args.boost_from_average)


if __name__ == "__main__":
    main()
