#!/usr/bin/env python3
"""Assemble stage 6's out-of-fold route scores into a score_table.npz.

Stage 3 and stage 6 already score every labeled row with models that never trained on it
(train and dev rows from the opposite fold's bundle, test rows from the production bundle).
This script lays those per-route files out in the format ``azoth_calibrate_ensemble`` writes,
so tools that read a full-corpus table (``mislabeled_by_scope.py`` and so ``make triage``)
can use it without a separate scoring pass over the train partition.

The table covers every route that has an OOF score file and appears in the summary; routes
without one are reported and left out, so policies that reference them lose those components.
Scores come from different models than the deployed bundle, so they are not interchangeable
with its calibration or thresholds.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from azoth_calibrate_ensemble import (  # noqa: E402
    _fetch_file_types,
    _filetype_to_group,
    _sha_bucket,
    _write_score_table,
)

LOG = logging.getLogger("azoth_oof_score_table")


def summary_routes(summary_path: Path) -> list[tuple[str, str]]:
    """``(route, kind)`` for every filegroup and filetype route in a specialists summary."""
    rows = json.loads(summary_path.read_text())["results"]
    routes = []
    for row in rows:
        kind = row.get("kind")
        if kind in ("filegroup", "filetype"):
            routes.append((f"{kind}s/{row['name']}", kind))
    return routes


def _positions(corpus_ids: np.ndarray, route_ids: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Indices into the corpus for each route row, and a mask of rows the corpus contains."""
    order = np.argsort(corpus_ids, kind="stable")
    found = np.searchsorted(corpus_ids[order], route_ids)
    found[found == len(corpus_ids)] = 0
    present = corpus_ids[order][found] == route_ids
    return order[found], present


def assemble(oof_dir: Path, summary_path: Path, db_path: str, output: Path) -> dict:
    general = np.load(oof_dir / "general" / "threshold_scores.npz")
    row_ids = general["row_ids"].astype(np.int64)
    labels = general["labels"].astype(np.int8)
    probs = general["logits"].astype(np.float32)
    shas = general["canonical_shas"]
    route_scores = [{"name": "general", "kind": "general",
                     "indices": np.arange(len(row_ids), dtype=np.int64), "logits": probs}]
    included, missing = [], []
    for route, kind in summary_routes(summary_path):
        path = oof_dir / route / "threshold_scores.npz"
        if not path.is_file():
            missing.append(route)
            continue
        with np.load(path) as scores:
            indices, present = _positions(row_ids, scores["row_ids"].astype(np.int64))
            route_scores.append({"name": route, "kind": kind, "indices": indices[present],
                                 "logits": scores["logits"].astype(np.float32)[present]})
        included.append(route)
    LOG.info("%d routes with OOF scores; %d without: %s", len(included), len(missing), missing)

    by_row = _fetch_file_types(db_path, row_ids)
    file_types = np.asarray([by_row.get(int(r), "unknown") for r in row_ids])
    del by_row
    to_group = _filetype_to_group()
    file_groups = np.asarray([to_group.get(ft, "") for ft in file_types])
    buckets = np.fromiter(map(_sha_bucket, shas), dtype=np.uint8, count=len(shas))
    digest = _write_score_table(
        output, row_ids=row_ids, labels=labels, file_types=file_types,
        file_groups=file_groups, route_scores=route_scores, sha_buckets=buckets,
    )
    return {"rows": len(row_ids), "routes": len(route_scores), "missing": missing, "sha256": digest}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--oof-dir", type=Path, required=True,
                        help="stage 6 output (contains general/ and one directory per route)")
    parser.add_argument("--summary", type=Path, required=True, help="specialists.json of the bundle")
    parser.add_argument("--db", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    result = assemble(args.oof_dir, args.summary, args.db, args.output)
    print(f"wrote {args.output}: {result['rows']} rows, {result['routes']} routes "
          f"({len(result['missing'])} summary routes have no OOF scores)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
