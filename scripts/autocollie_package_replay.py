#!/usr/bin/env python3
"""Refit and evaluate registered package recipes on pinned TRAIN and DEV inputs."""

from __future__ import annotations

import argparse
import gzip
from hashlib import file_digest
import json
import os
from pathlib import Path

import lightgbm as lgb
import numpy as np
import onnxruntime as ort
from scipy import sparse
from sklearn.feature_extraction import DictVectorizer

from azoth_calibrate_score_agreement import calibrate_fresh_candidate
from azoth_fit_npm_member_pool import fit as fit_npm
from azoth_fit_npm_member_pool import native_matrix, predict_native, read_manifest
from azoth_fit_package_findings import fit as fit_findings
from collimator import bundle, data
from collimator.corpus_snapshot import frozen_corpus
from collimator.thresholds import recall_at_fp_budget, resolution_adjusted_fp_budget
from stage_azoth_runtime_bundle import stage_runtime_bundle


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "experiments/autocollie/package-replay-inputs.json"


def sha256(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def load_recipe(name, route, archive):
    recipes = json.loads(REGISTRY.read_text())
    if name not in RECIPES or name not in recipes or RECIPES[name][0] != route:
        raise ValueError(f"unregistered package replay {name!r} for {route!r}")
    files = recipes[name].get("files", {})
    required = set(RECIPES[name][2])
    if files.keys() != required:
        raise ValueError(f"package replay {name} has an incomplete or unexpected input list")
    result = {}
    for key, artifact in files.items():
        path = archive / artifact["path"]
        if not path.is_file():
            raise ValueError(f"missing captured input {path}")
        if sha256(path) != artifact["sha256"]:
            raise ValueError(f"captured input changed: {path}")
        result[key] = path
    return result


def verify_partition(db, ids, partition):
    ids = [int(row) for row in ids]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate {partition} row IDs")
    labels = {}
    with data._connect(db, repeatable_read=True) as conn:
        for batch in data._chunks(ids, 900):
            clause, params = data._in(conn, "id", batch)
            rows = data._execute(conn, f"SELECT id, sha256, label, label_source FROM samples WHERE {clause}", params)
            for row_id, digest, label, source in rows:
                key = digest if isinstance(digest, str) else bytes(digest).hex()
                if data.partition_of(key) != partition:
                    raise ValueError(f"capture contains rows outside {partition}")
                labels[row_id] = label if label in {"good", "bad"} and source != "conflict" else None
    if len(labels) != len(ids):
        raise ValueError(f"capture contains {len(ids) - len(labels)} missing {partition} rows")
    return labels


def counts(y, before, after):
    positive = np.asarray(y, dtype=bool)
    negative = ~positive
    n = int(negative.sum())
    return {
        "malicious": int(positive.sum()), "benign": n,
        "incumbent_tp": int((before & positive).sum()), "candidate_tp": int((after & positive).sum()),
        "incumbent_fp": int((before & negative).sum()), "candidate_fp": int((after & negative).sum()),
        "gained_tp": int((after & ~before & positive).sum()), "lost_tp": int((before & ~after & positive).sum()),
        "fp_allowance": resolution_adjusted_fp_budget(n, 25),
    }


def npm_inputs(paths):
    source = paths["source"].parent
    proof = json.loads(paths["provenance"].read_text())
    if bundle.npm_member_pool_source_digest(source) != proof["source_sha256"]:
        raise ValueError("npm member-scoring source differs from the captured bundle")
    if not os.access(paths["scanner"], os.X_OK):
        raise ValueError("the pinned npm vector replay binary is not executable")
    train = read_manifest(paths["train"], "train")
    cal = read_manifest(paths["calibration"], "dev")
    held = read_manifest(paths["holdout"], "dev")
    if {row["sha256"] for row in cal} & {row["sha256"] for row in held}:
        raise ValueError("npm calibration and holdout overlap")
    return train, cal, held


def replay_npm(paths, output, _db):
    _, _, held = npm_inputs(paths)
    source = paths["source"].parent
    model = output / "fit"
    fit_npm(paths["scanner"], source, paths["train"], paths["calibration"], model, source_linked=True)
    proof = json.loads((model / "calibration.json").read_text())
    matrix = native_matrix(paths["scanner"], source, held, source_linked=True)
    scores = predict_native(paths["scanner"], model / "model.onnx", matrix)
    before = np.array([row["baseline_blocked"] for row in held])
    y = np.array([row["label"] == "bad" for row in held])
    stage_runtime_bundle(source, output / "runtime", npm_linked_calibration=model / "calibration.json")
    return {"heldout": counts(y, before, before | (scores >= np.float32(proof["cutoff"]))),
            "comparison": "Npm member-pooling predecessor on the same captured scanner reports",
            "cutoff": proof["cutoff"]}


def wheel_scores(path, matrix):
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = 2
    settings.inter_op_num_threads = 1
    model = ort.InferenceSession(str(path), settings, providers=["CPUExecutionProvider"])
    return np.concatenate([model.run(["probabilities"], {"input": matrix[i:i + 128].toarray()})[0][:, 1]
                           for i in range(0, matrix.shape[0], 128)]).astype(np.float32)


def wheel_panel(paths, name, db):
    with np.load(paths[name], allow_pickle=False) as arrays:
        panel = {field: arrays[field] for field in arrays.files}
    verify_partition(db, panel["ids"], "dev")
    matrix = sparse.load_npz(paths[f"{name}_matrix"])
    if matrix.shape[0] != len(panel["ids"]) or panel["labels"].dtype != bool:
        raise ValueError(f"wheel {name} matrix and labeled manifest differ")
    return panel, matrix


def replay_wheel(paths, output, db):
    # Archive training rows retain their order. The shared fitter verifies their
    # current labels, membership, and compatibility with the archived seed.
    model = output / "fit"
    fit_findings(db, paths["train"], model, 3, member_shape_vocab=paths["vocabulary"],
                 init_model=paths["seed"].parent, preserve_manifest_order=True,
                 boost_from_average=False, boosting_rounds=1)
    with frozen_corpus(db):
        stored, old_matrix = wheel_panel(paths, "stored", db)
        cal, cal_matrix = wheel_panel(paths, "calibration", db)
        held, hold_matrix = wheel_panel(paths, "holdout", db)
    if np.intersect1d(cal["ids"], held["ids"]).size:
        raise ValueError("wheel fresh calibration and holdout overlap")
    if np.intersect1d(stored["ids"][stored["groups"] <= 7], held["ids"]).size:
        raise ValueError("wheel stored calibration and fresh holdout overlap")
    model_path = model / "model.onnx"
    p_old = wheel_scores(model_path, old_matrix)
    p_old[~stored["usable"]] = np.nan
    p_cal = wheel_scores(model_path, cal_matrix)
    p_held = wheel_scores(model_path, hold_matrix)
    names = cal["anchor_names"].tolist()
    if names != stored["anchor_names"].tolist() or names != held["anchor_names"].tolist():
        raise ValueError("wheel agreement partners differ between captures")
    old_anchors = np.fmax.reduce(stored["anchors"], axis=0)
    past = dict(zip(names, old_anchors, strict=True), candidate=p_old)
    fresh = dict(zip(names, cal["anchors"], strict=True), candidate=p_cal)
    old_fit = (stored["groups"] >= 0) & (stored["groups"] <= 7)
    old_good = old_fit & ~stored["labels"] & ~stored["before"].all(axis=0)
    cutoff, agreement = calibrate_fresh_candidate(
        past, fresh, old_good, ~cal["labels"] & ~cal["before"],
        cal["labels"] & ~cal["before"], "candidate", names,
    )

    def classify(scores, anchors, before):
        flags = scores >= np.float32(cutoff)
        if agreement:
            (name,) = agreement.keys() - {"candidate"}
            flags |= (scores >= np.float32(agreement["candidate"])) & (anchors[names.index(name)] >= np.float32(agreement[name]))
        return before | flags

    held_after = classify(p_held, held["anchors"], held["before"])
    stored_results = [counts(stored["labels"], before, classify(p_old, anchors, before))
                      for before, anchors in zip(stored["before"], stored["anchors"], strict=True)]
    return {"heldout": counts(held["labels"], held["before"], held_after), "stored": stored_results,
            "cutoff": cutoff, "agreement": agreement,
            "comparison": "Fixed wheel shape-policy predecessor on stored DEV and captured scanner reports"}


def compact_members(outer, members):
    ids, projects, labels, documents = [], [], [], []
    with gzip.open(outer, "rt") as root, gzip.open(members, "rt") as children:
        for line, child in zip(root, children, strict=True):
            row_id, project, label, evidence, _, shape = json.loads(line)
            child_id, member = json.loads(child)
            if row_id != child_id or label not in (0, 1):
                raise ValueError("compact package features have misaligned IDs or labels")
            ids.append(row_id)
            projects.append(int(project[:8], 16) % 10 if project else -1)
            labels.append(label)
            documents.append(evidence | shape | member)
    return np.array(ids), np.array(projects), np.array(labels, dtype=bool), documents


def replay_sdist(paths, output, db):
    sd, projects, labels, rows = compact_members(paths["train"], paths["train_members"])
    whl, donor_projects, donor_labels, donors = compact_members(paths["donor"], paths["donor_members"])
    dev, groups, live_labels, captured = compact_members(paths["dev"], paths["dev_members"])
    with np.load(paths["incumbent"], allow_pickle=False) as base:
        dev_ids, y, before = base["row_id"], base["y"].astype(bool), base["margin"] >= 0
    with frozen_corpus(db):
        current = verify_partition(db, np.r_[sd, whl], "train")
        verify_partition(db, dev_ids, "dev")
        verify_partition(db, dev, "dev")
    target_labels = np.array([current[key] or "" for key in sd])
    wheel_labels = np.array([current[key] or "" for key in whl])
    fit = (0 <= projects) & (projects < 7) & (target_labels != "")
    transfer = (0 <= donor_projects) & (donor_projects < 7) & (wheel_labels != "")
    documents = [row for row, use in zip(rows, fit, strict=True) if use]
    documents.extend(row for row, use in zip(donors, transfer, strict=True) if use)
    targets = np.r_[target_labels[fit], wheel_labels[transfer]] == "bad"
    n, m = int(fit.sum()), int(transfer.sum())
    if n == 0 or m == 0 or np.unique(targets).size != 2:
        raise ValueError("sdist transfer requires a target and donor TRAIN cohort with both labels represented")
    weights = np.r_[np.ones(n), np.full(m, 0.25 * n / m)]
    vocabulary = DictVectorizer(dtype=np.float32)
    model = lgb.LGBMClassifier(n_estimators=300, num_leaves=31, min_child_samples=15,
                              learning_rate=0.05, reg_lambda=2, verbosity=-1, n_jobs=3,
                              random_state=42, deterministic=True, force_col_wise=True)
    model.fit(vocabulary.fit_transform(documents), targets, sample_weight=weights)
    model.booster_.save_model(str(output / "model.txt"))
    bundle.atomic_write_json(output / "vocab.json", vocabulary.feature_names_)
    p = model.booster_.predict(vocabulary.transform(captured), num_threads=3).astype(np.float32)
    lookup = dict(zip(dev, zip(groups, p, live_labels, strict=True), strict=True))
    matched = [lookup.get(key, (-1, np.nan, label)) for key, label in zip(dev_ids, y, strict=True)]
    group = np.array([row[0] for row in matched])
    score = np.array([row[1] for row in matched], dtype=np.float32)
    cal = (group == 7) & ~before & np.isfinite(score)
    remaining = resolution_adjusted_fp_budget(int(((group == 7) & ~y).sum()), 25) - int(((group == 7) & ~y & before).sum())
    if remaining < 0 or not y[cal].any() or not (~y[cal]).any():
        raise ValueError("sdist calibration requires both classes and an available L25 false-positive budget")
    _, cutoff, _ = recall_at_fp_budget(y[cal], score[cal], remaining)
    after = before.copy() if cutoff is None else before | (score >= np.float32(cutoff))
    held = group >= 8
    return {"heldout": counts(y[held], before[held], after[held]), "all_dev": counts(y, before, after),
            "cutoff": cutoff, "training_target_rows": n, "training_donor_rows": m,
            "training_label_changes": int((labels[fit] != (target_labels[fit] == "bad")).sum()
                                          + (donor_labels[transfer] != (wheel_labels[transfer] == "bad")).sum()),
            "captured_dev_label_changes": int(sum(label != captured_label for label, (_, probability, captured_label)
                                                  in zip(y, matched, strict=True) if np.isfinite(probability))),
            "comparison": "Cross-format member overlay and incumbent decisions on the frozen development table"}


RECIPES = {
    "npm-source-linked": (
        "filetypes/npm", replay_npm, ("source", "provenance", "scanner", "train", "calibration", "holdout"),
    ),
    "wheel-shape-continuation": (
        "filetypes/whl", replay_wheel,
        ("train", "vocabulary", "seed", "seed_onnx", "seed_feature_spec", "seed_provenance",
         "stored", "stored_matrix", "calibration", "calibration_matrix", "holdout", "holdout_matrix"),
    ),
    "sdist-member-transfer": (
        "filetypes/python_sdist", replay_sdist,
        ("train", "train_members", "donor", "donor_members", "dev", "dev_members", "incumbent"),
    ),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipe", required=True, choices=RECIPES)
    parser.add_argument("--route", required=True)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--db", default=os.environ.get("DB", "postgres://hopper@localhost:5432/hopper"))
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if not options.check and options.output is None:
        parser.error("--output is required for training")
    archive = Path(os.environ.get("AUTOCOLLIE_PACKAGE_CAPTURE_ROOT", ROOT / "out/experiments"))
    try:
        paths = load_recipe(options.recipe, options.route, archive)
        if options.check:
            if options.recipe == "npm-source-linked":
                npm_inputs(paths)
            return
        options.output.mkdir(parents=True, exist_ok=True)
        if any(options.output.iterdir()):
            raise ValueError(f"output directory is not empty: {options.output}")
        _, fit, _ = RECIPES[options.recipe]
        result = {"recipe": options.recipe, "route": options.route, "partition": "dev", "level": 25,
                  "input_registry_sha256": sha256(REGISTRY),
                  "research_only": True, **fit(paths, options.output, options.db)}
        bundle.atomic_write_json(options.output / "assessment.json", result)
        print(json.dumps(result), flush=True)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
