#!/usr/bin/env python3
"""Fit an npm L25 add-on using one bundle's native member scores.

Each manifest is a JSON list with sha256, label (bad or good), and report
paths. DEV calibration rows also need the pinned bundle's L25 decision as
baseline_blocked. Paths may be relative to the manifest.

With --source-linked, the baseline bundle includes the member pooling model.
"""

import argparse
import json
import re
import subprocess
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryFile

import lightgbm as lgb
import numpy as np
from scipy import sparse

from collimator import bundle, data
from collimator.export import export_lightgbm_onnx


WIDTH = 4096  # Scan's azoth.npm_member_pooling.v1 input width.


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def read_manifest(path: Path, partition: str) -> list[dict]:
    rows = json.loads(path.read_text())
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path}: expected a nonempty manifest")
    seen = set()
    for row in rows:
        key = row["sha256"]
        if (
            not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key)
            or data.partition_of(key) != partition or key in seen
        ):
            raise ValueError(f"{path}: invalid or repeated {partition} archive digest {key!r}")
        seen.add(key)
        if row["label"] not in {"good", "bad"}:
            raise ValueError(f"{path}: invalid label for {key}")
        if partition == "dev" and type(row.get("baseline_blocked")) is not bool:
            raise ValueError(f"{path}: missing L25 baseline decision for {key}")
        report = (path.parent / row["report"]).resolve()
        if "\n" in str(report) or "\r" in str(report) or not report.is_file():
            raise ValueError(f"{path}: invalid capture path for {key}")
        row["report"] = str(report)
    return rows


def native_matrix(
    replay: Path, source: Path, rows: list[dict], *, source_linked: bool = False,
) -> sparse.csr_matrix:
    values, columns, offsets = [], [], [0]
    command = [str(replay), str(source), "--pool-vector"]
    field = "pool_vector"
    if source_linked:
        command.append("--source-linked")
        field = "source_linked_vector"
    with TemporaryFile(mode="w+t") as report_paths:
        report_paths.writelines(row["report"] + "\n" for row in rows)
        report_paths.seek(0)
        with subprocess.Popen(
            command, stdin=report_paths, stdout=subprocess.PIPE, text=True,
        ) as worker:
            try:
                for row, line in zip(rows, worker.stdout, strict=True):
                    native = json.loads(line)
                    if field not in native:
                        raise ValueError(f"Scan replay does not emit {field}")
                    vector = np.asarray(native[field], dtype=np.float32)
                    if (
                        native["sha256"] != row["sha256"] or vector.shape != (WIDTH,)
                        or not np.isfinite(vector).all()
                    ):
                        raise ValueError(f"native vector does not match capture {row['sha256']}")
                    indices = vector.nonzero()[0]
                    columns.extend(indices)
                    values.extend(vector[indices])
                    offsets.append(len(values))
                if worker.wait() != 0:
                    raise RuntimeError("Scan failed to emit npm member vectors")
            except BaseException:
                worker.kill()
                raise
    return sparse.csr_matrix(
        (np.asarray(values, dtype=np.float32), columns, offsets), shape=(len(rows), WIDTH),
    )


def predict_native(replay: Path, model: Path, matrix: sparse.csr_matrix) -> np.ndarray:
    with TemporaryFile(mode="w+t") as vectors:
        for start, stop in zip(matrix.indptr[:-1], matrix.indptr[1:], strict=True):
            columns = matrix.indices[start:stop].tolist()
            values = matrix.data[start:stop].tolist()
            vectors.write(json.dumps(list(zip(columns, values, strict=True))) + "\n")
        vectors.seek(0)
        result = subprocess.run(
            [str(replay), str(model), "--onnx-only"], stdin=vectors, stdout=subprocess.PIPE,
            text=True, check=True,
        )
    scores = np.array(result.stdout.splitlines(), dtype=np.float32)
    if len(scores) != matrix.shape[0] or not np.all((scores >= 0) & (scores <= 1)):
        raise RuntimeError("Scan returned invalid package probabilities")
    return scores


def fit(
    replay: Path, source: Path, train: Path, calibration: Path, output: Path,
    *, source_linked: bool = False,
) -> None:
    training = read_manifest(train, "train")
    calibrating = read_manifest(calibration, "dev")
    y_train = np.array([row["label"] == "bad" for row in training])
    y_cal = np.array([row["label"] == "bad" for row in calibrating])
    blocked = np.array([row["baseline_blocked"] for row in calibrating])
    if not y_train.any() or y_train.all() or not y_cal.any() or not (~y_cal & ~blocked).any():
        raise ValueError(
            "need both classes in TRAIN and malicious and incumbent-allowed benign cases in DEV"
        )
    provenance = {
        "source_sha256": bundle.npm_member_pool_source_digest(source),
        "replay_sha256": digest(replay),
        "train_manifest_sha256": digest(train),
        "calibration_manifest_sha256": digest(calibration),
    }
    if source_linked:
        source_config = json.loads((source / "config.json").read_text())
        pool = bundle.npm_member_pool_files(source, source_config)
        if not pool or bundle.npm_source_linked_files(source, source_config):
            raise ValueError("fit source-linked scores against a standalone npm pooling bundle")
        provenance["pool_descriptor_sha256"] = digest(pool[0])
    train_matrix = native_matrix(replay, source, training, source_linked=source_linked)
    cal_matrix = native_matrix(replay, source, calibrating, source_linked=source_linked)
    params = {
        "objective": "binary", "verbosity": -1, "num_threads": 3,
        "num_leaves": 15, "max_depth": 6, "min_data_in_leaf": 16, "learning_rate": 0.04,
        "lambda_l2": 5.0, "feature_fraction": 0.65, "seed": 42, "deterministic": True,
        "force_col_wise": True,
    }
    booster = lgb.train(params, lgb.Dataset(train_matrix, label=y_train), num_boost_round=160)
    output.mkdir(parents=True, exist_ok=False)
    model = output / "model.onnx"
    if not export_lightgbm_onnx(booster, WIDTH, model):
        raise RuntimeError("npm member pooling ONNX export failed")
    scores = predict_native(replay, model, cal_matrix)
    cutoff = np.nextafter(scores[~y_cal & ~blocked].max(), np.float32(np.inf))
    if cutoff > 1:
        raise ValueError("no cutoff in [0, 1] keeps the current calibration FP count")
    if provenance["source_sha256"] != bundle.npm_member_pool_source_digest(source):
        raise RuntimeError("source bundle changed during fitting")
    if source_linked and provenance["pool_descriptor_sha256"] != digest(pool[0]):
        raise RuntimeError("npm pooling descriptor changed during fitting")
    bundle.atomic_write_json(output / "calibration.json", {
        **provenance, "cutoff": float(cutoff), "model_sha256": digest(model),
        "training_rows": len(training), "calibration_rows": len(calibrating),
        "calibration_added_detections": int((y_cal & ~blocked & (scores >= cutoff)).sum()),
        "calibration_added_false_positives": int((~y_cal & ~blocked & (scores >= cutoff)).sum()),
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("replay", "source", "train", "calibration", "output"):
        parser.add_argument(f"--{argument}", required=True, type=Path)
    parser.add_argument("--source-linked", action="store_true", help="Fit the source-linked model")
    args = parser.parse_args()
    fit(args.replay.resolve(), args.source.resolve(), args.train, args.calibration, args.output,
        source_linked=args.source_linked)
