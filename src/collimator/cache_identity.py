"""Content identities for cached training work.

PostgreSQL's visibility snapshot detects committed inserts, updates and deletes
without scanning samples or relying on delayed statistics. It is deliberately
conservative: unrelated writes can cause a miss, never a stale cache hit.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
from functools import lru_cache
from pathlib import Path

from . import data, mirror, versions


@lru_cache(maxsize=4)
def code_revision(stage: str) -> str:
    """What a stage's cached output depends on in code, as versions (see versions.py).

    Captured once per process, so a running job keeps the identity it started with.
    """
    parts = {
        "corpus": [f"corpus v{versions.CORPUS}"],
        # Features are computed from the rows a pass lists.
        "features": [f"features v{versions.FEATURES}", f"corpus v{versions.CORPUS}", _extractor_identity()],
        "training": [f"training v{versions.TRAINING}"],
    }[stage]
    for package in ("numpy", "scipy", "scikit-learn", "lightgbm", "xgboost"):
        try:
            version = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            version = "absent"
        parts.append(f"{package}={version}")
    return "; ".join(parts)


def _extractor_identity() -> str:
    """Scan's feature ABI as the extractor that extracts training rows reports it."""
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    from . import rust_extract  # noqa: PLC0415

    executable = rust_extract.binary() if os.getenv("COLLIMATOR_RUST_EXTRACTION", "1") != "0" else None
    if executable is None or not Path(executable).is_file():
        return "python extraction"
    answer = subprocess.run([executable, "--version"], capture_output=True, text=True, check=False)
    if answer.returncode != 0:
        # A build from before --version: one that cannot say what it extracts.
        return "collimator-extract-rows without a version"
    version = json.loads(answer.stdout)
    return f"scan model ABI {version['model_abi']}, spec {version['spec_version']}"


def database_revision(db: Path | str) -> str:
    h = hashlib.sha256()
    # Sampled and full-corpus caches must never share an identity.
    h.update(data.SAMPLE_PREDICATE.encode())
    if data._is_pg(db):
        with data._connect(db) as conn:
            row = conn.execute(
                "SELECT current_database(), inet_server_addr()::text, "
                "inet_server_port(), pg_postmaster_start_time()::text, "
                "pg_current_snapshot()::text"
            ).fetchone()
        h.update(json.dumps(row).encode())
    elif (built := mirror.revision(db)) is not None:
        # A mirror never changes once built: its build revision is its content.
        h.update(f"mirror {built}".encode())
    else:
        path = Path(db).resolve()
        h.update(str(path).encode())
        for file in (path, Path(str(path) + "-wal")):
            if file.exists():
                with file.open("rb") as source:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        h.update(block)
    return h.hexdigest()


def pipeline_version() -> str:
    """The operator-controlled number that stands in for 'the scoring code changed'.

    Bump PIPELINE_VERSION (repo root) when a change alters what a cached score would
    be; editing code alone never discards hours of finished scoring.
    """
    try:
        return (Path(__file__).resolve().parents[2] / "PIPELINE_VERSION").read_text().split()[0]
    except (OSError, IndexError):
        return "unversioned"


def pinned_corpus_identity(db: Path | str) -> str:
    """Which corpus a pinned run scores, not which writes the live database has seen.

    database_revision() changes whenever anything commits, so on a replica applying
    changes it is different on every restart and no score cache could survive one.
    A run is pinned to a snapshot max_id that callers compare separately, and rows
    below the pin that change later are tolerated, exactly as they are within a run.
    """
    h = hashlib.sha256(data.SAMPLE_PREDICATE.encode())
    if data._is_pg(db):
        with data._connect(db) as conn:
            h.update(conn.execute("SELECT current_database()").fetchone()[0].encode())
    elif (built := mirror.revision(db)) is not None:
        # A rebuilt mirror of the same pin may carry moved labels: a new build is a new corpus.
        h.update(f"mirror {built}".encode())
    else:
        h.update(str(Path(db).resolve()).encode())
    return h.hexdigest()


def evaluation_hasher(db: Path | str):
    """Combine fixed-size row digests in sorted ID order, across any batch size."""
    h = hashlib.sha256(b"evaluation-v2\n")
    built = None if data._is_pg(db) else mirror.revision(db)
    h.update((f"mirror {built}" if built else str(db if data._is_pg(db) else Path(db).resolve())).encode())
    h.update(b"\n")
    return h


def evaluation_row_digest(row) -> bytes:
    return hashlib.sha256(
        json.dumps(list(row), default=str, separators=(",", ":")).encode()
    ).digest()


def evaluation_revision(db: Path | str, row_ids: list[int], labels=None) -> str:
    """Fingerprint live evaluated rows, for comparisons against captured inputs."""
    h = evaluation_hasher(db)
    expected = dict(zip(row_ids, labels, strict=True)) if labels is not None else None
    found = 0
    with data._connect(db, repeatable_read=True) as conn:
        for row_id, label, version in data.evaluation_versions(conn, row_ids):
            found += 1
            if expected is not None and {"bad": 1, "good": 0}.get(label) != expected[row_id]:
                raise ValueError("evaluation labels changed; rerun screening")
            h.update(evaluation_row_digest(version))
    if found != len(row_ids):
        raise ValueError("evaluation rows were deleted; rerun screening")
    return h.hexdigest()


def model_revision(root: Path) -> str:
    """Hash the exact ensemble used for prediction, independent of its location."""
    from . import bundle
    h = hashlib.sha256()
    paths = bundle.model_files(root)
    if not paths:
        raise ValueError(f"no models in {root}")
    for path in paths:
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def write_training_provenance(root: Path, *, feature_env: dict[str, str] | None = None) -> dict:
    from . import bundle
    record = {"training_partitions": ["train"], "model_revision": model_revision(root)}
    spec = root / "feature_spec.json"
    if spec.is_file():
        record["spec_revision"] = hashlib.sha256(spec.read_bytes()).hexdigest()
    if feature_env is not None:
        record["feature_env"] = feature_env
    bundle.atomic_write_json(root / "training_provenance.json", record)
    return record


def require_reserved_dev(root: Path) -> None:
    """Do not claim held-out calibration for legacy or replaced models."""
    path = root / "training_provenance.json"
    record = json.loads(path.read_text()) if path.is_file() else {}
    if (record.get("training_partitions") != ["train"]
            or record.get("model_revision") != model_revision(root)
            or not (root / "feature_spec.json").is_file()
            or record.get("spec_revision") != hashlib.sha256((root / "feature_spec.json").read_bytes()).hexdigest()):
        raise ValueError(f"{root}: no matching train-only provenance; retrain before dev calibration")
