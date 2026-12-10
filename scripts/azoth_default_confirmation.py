"""Compare two frozen defaults on the same fresh, labelled cohort.

The NPZ contains row_ids, labels (0/1), and incumbent_fired and
candidate_fired (Boolean). The sampling plan must represent the target
population within each class. Use a fresh cohort for each confirmatory
comparison. The JSON manifest binds the cohort to the exact bundles and
records the margins agreed before looking at the outcomes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path

import numpy as np
from scipy.stats import beta

PER = 100_000_000
RECALL_FLOOR = 0.77
SCHEMA = "azoth.default_confirmation.v1"
# Simultaneous 95% bounds for four discordant proportions and both candidate rates.
BOUND_TAIL = 0.05 / (2 * 6)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bundle_digest(root: Path) -> str:
    """Fingerprint the shipped policy, model members, and their feature specs."""
    if not (root / "config.json").is_file():
        raise ValueError(f"{root}: missing config.json")
    files = sorted(
        path for path in root.rglob("*")
        if path.is_file() and (
            path.suffix == ".onnx" or path.name in {"config.json", "route_policies.json", "feature_spec.json"}
        )
    )
    inventory = [(path.relative_to(root).as_posix(), digest(path)) for path in files]
    return hashlib.sha256(json.dumps(inventory).encode()).hexdigest()


def binomial_bounds(k: int, n: int, tail: float) -> tuple[float, float]:
    """Clopper–Pearson bounds, including when no event was observed."""
    low = float(beta.ppf(tail, k, n - k + 1)) if k else 0.0
    high = float(beta.ppf(1 - tail, k + 1, n - k)) if k != n else 1.0
    return low, high


def paired_delta(before: np.ndarray, after: np.ndarray, tail: float) -> dict:
    """Bound the difference from paired gains and losses on the same rows."""
    n = len(before)
    gains = int(np.count_nonzero(after & ~before))
    losses = int(np.count_nonzero(before & ~after))
    gain_lo, gain_hi = binomial_bounds(gains, n, tail)
    loss_lo, loss_hi = binomial_bounds(losses, n, tail)
    return {
        "gains": gains, "losses": losses, "estimate": (gains - losses) / n,
        "lo": gain_lo - loss_hi, "hi": gain_hi - loss_lo,
    }


def _validate_margins(max_recall_loss: float, max_fpr_increase_per_100m: float, max_candidate_fpr_per_100m: float):
    for name, value, maximum in (
        ("max_recall_loss", max_recall_loss, 1),
        ("max_fpr_increase_per_100m", max_fpr_increase_per_100m, PER),
        ("max_candidate_fpr_per_100m", max_candidate_fpr_per_100m, PER),
    ):
        if not (math.isfinite(value) and 0 <= value <= maximum):
            raise ValueError(f"{name} must be between 0 and {maximum}")


def minimum_cohort(max_recall_loss: float, max_candidate_fpr_per_100m: float) -> dict:
    """Necessary size checks before sampling, without assuming prospective event rates."""
    _validate_margins(max_recall_loss, 0, max_candidate_fpr_per_100m)

    def zero_event_min(limit: float) -> int | None:
        # At zero events, the upper bound is 1 - tail**(1/n).
        if limit == 0:
            return None
        if limit == 1:
            return 1
        estimate = math.log(BOUND_TAIL) / math.log1p(-limit)
        return math.ceil(estimate) if math.isfinite(estimate) else None

    return {
        "confidence": 0.95,
        "max_candidate_fpr_per_100m": max_candidate_fpr_per_100m,
        "max_recall_loss": max_recall_loss,
        "benign_min_if_zero_candidate_fp": zero_event_min(max_candidate_fpr_per_100m / PER),
        "malware_min_if_no_misses": math.ceil(math.log(BOUND_TAIL) / math.log(RECALL_FLOOR)),
        "malware_min_for_recall_guard_if_no_disagreements": zero_event_min(max_recall_loss),
    }


def compare(
    labels: np.ndarray, incumbent: np.ndarray, candidate: np.ndarray, *,
    max_recall_loss: float, max_fpr_increase_per_100m: float, max_candidate_fpr_per_100m: float,
) -> dict:
    for name, values in (("labels", labels), ("incumbent_fired", incumbent), ("candidate_fired", candidate)):
        if values.ndim != 1 or values.shape != labels.shape or not np.isin(values, [0, 1]).all():
            raise ValueError(f"{name} must be one aligned vector containing only 0 and 1")
    _validate_margins(max_recall_loss, max_fpr_increase_per_100m, max_candidate_fpr_per_100m)

    malware = labels == 1
    n_malware, n_benign = int(malware.sum()), int((~malware).sum())
    if not n_benign or not n_malware:
        raise ValueError("confirmation needs both benign and malware rows")
    incumbent, candidate = incumbent.astype(bool), candidate.astype(bool)
    tail = BOUND_TAIL
    fpr = paired_delta(incumbent[~malware], candidate[~malware], tail)
    recall = paired_delta(incumbent[malware], candidate[malware], tail)
    candidate_hits = int(candidate[malware].sum())
    candidate_fp = int(candidate[~malware].sum())
    floor_lo, floor_hi = binomial_bounds(candidate_hits, n_malware, tail)
    fp_lo, fp_hi = (bound * PER for bound in binomial_bounds(candidate_fp, n_benign, tail))
    limit = max_fpr_increase_per_100m / PER
    quieter = fpr["hi"] < 0 and recall["lo"] >= -max_recall_loss
    more_recall = recall["lo"] > 0 and fpr["hi"] <= limit

    if floor_lo >= RECALL_FLOOR and fp_hi <= max_candidate_fpr_per_100m and (quieter or more_recall):
        status = "pass"
    elif (floor_hi < RECALL_FLOOR or fp_lo > max_candidate_fpr_per_100m
          or fpr["lo"] > limit or recall["hi"] < -max_recall_loss):
        status = "fail"
    else:
        status = "inconclusive"
    return {
        "status": status, "quieter": quieter, "more_recall": more_recall,
        "benign": n_benign, "malware": n_malware,
        "incumbent_fp": int(incumbent[~malware].sum()),
        "candidate_fp": candidate_fp,
        "incumbent_tp": int(incumbent[malware].sum()), "candidate_tp": candidate_hits,
        "fpr_delta_per_100m": {key: val * PER if key in {"lo", "hi", "estimate"} else val for key, val in fpr.items()},
        "recall_delta": recall, "candidate_recall_interval": [floor_lo, floor_hi],
        "candidate_fpr_interval_per_100m": [fp_lo, fp_hi],
    }


def confirm(manifest_path: Path, staged: Path, deployed: Path) -> dict:
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("schema") != SCHEMA:
        raise ValueError("unknown default confirmation manifest schema")
    for role, root in (("candidate", staged), ("incumbent", deployed)):
        if manifest[f"{role}_bundle_sha256"] != bundle_digest(root):
            raise ValueError(f"{role} bundle differs from the frozen comparison")
    cohort = manifest_path.parent / manifest["cohort"]
    if manifest["cohort_sha256"] != digest(cohort):
        raise ValueError("confirmation cohort differs from the recorded paired results")
    with np.load(cohort, allow_pickle=False) as rows:
        ids, labels = rows["row_ids"], rows["labels"]
        if ids.ndim != 1 or ids.shape != labels.shape or len(np.unique(ids)) != len(ids):
            raise ValueError("confirmation needs one unique row ID per labelled artifact")
        return compare(
            labels, rows["incumbent_fired"], rows["candidate_fired"],
            max_recall_loss=manifest["max_recall_loss"],
            max_fpr_increase_per_100m=manifest["max_fpr_increase_per_100m"],
            max_candidate_fpr_per_100m=manifest["max_candidate_fpr_per_100m"],
        )


def _align(ids: np.ndarray, roster_ids: np.ndarray) -> np.ndarray:
    if ids.ndim != 1 or ids.dtype.kind not in "iu" or ids.size != roster_ids.size:
        raise ValueError("score table must contain exactly the frozen roster's integer row IDs")
    order = np.argsort(ids)
    existing = ids[order]
    if not np.array_equal(existing, roster_ids) or np.any(existing[1:] == existing[:-1]):
        raise ValueError("score table has missing, extra, or duplicate roster rows")
    return order


def _sample_by_label(rows, counts: tuple[int, int], seed: int) -> tuple[list, list[int]]:
    """Select a uniform sample without replacement per label using bounded memory."""
    randomizer = random.Random(seed)
    selected: tuple[list, list] = ([], [])
    seen = [0, 0]
    for row in rows:
        label = row.label
        seen[label] += 1
        if len(selected[label]) < counts[label]:
            selected[label].append(row)
        else:
            index = randomizer.randrange(seen[label])
            if index < counts[label]:
                selected[label][index] = row
    for label, name in enumerate(("benign", "malware")):
        if seen[label] < counts[label]:
            raise ValueError(f"only {seen[label]} eligible {name} rows; requested {counts[label]}")
    return sorted(selected[0] + selected[1], key=lambda row: row.row_id), seen


def sample(
    output: Path, *, db: str, after_id: int, through_id: int,
    benign: int, malware: int, seed: int,
) -> dict:
    """Draw from a fixed range in one read-only Hopper snapshot."""
    from collimator import data

    if not 0 < after_id < through_id:
        raise ValueError("require 0 < after_id < through_id")
    if benign < 1 or malware < 1:
        raise ValueError("benign and malware sample sizes must both be positive")
    if data.SAMPLE_PREDICATE:
        raise ValueError("unset COLLIMATOR_SAMPLE_PERCENT before sampling a confirmation cohort")
    with data._connect(db, repeatable_read=True) as conn:
        rows, eligible = _sample_by_label(
            data._corpus(conn, id_range=(after_id, through_id), scores="none"),
            (benign, malware), seed,
        )
    selection = {
        "after_id": after_id, "through_id": through_id, "seed": seed,
        "benign": benign, "malware": malware,
        "eligible_benign": eligible[0], "eligible_malware": eligible[1],
        "population": "usable_labelled_hopper_rows",
    }
    with output.open("xb") as stream:
        np.savez_compressed(
            stream, row_ids=np.array([row.row_id for row in rows], dtype=np.int64),
            labels=np.array([row.label for row in rows], dtype=np.int8),
            file_types=np.array([row.file_type for row in rows]),
            sha256=np.array([row.sha256 for row in rows]),
            selection_json=np.asarray(json.dumps(selection, sort_keys=True)),
        )
    return selection


def _firing_rows(root: Path, scores: Path, bundle_sha: str, roster: dict) -> np.ndarray:
    from collimator import ladder, policy

    config = json.loads((root / "config.json").read_text())
    policies = json.loads((root / "route_policies.json").read_text())
    level = config.get("default_severity_level")
    if type(level) is not int or not 0 <= level <= 32767 or not config.get("level_curve"):
        raise ValueError(f"{root}: paired scorer requires a continuous bundle with a valid default")
    with np.load(scores, allow_pickle=False) as table:
        if str(table["bundle_sha256"].item()) != bundle_sha:
            raise ValueError(f"{scores}: scores do not identify the frozen bundle")
        ids = table["row_ids"]
        order = _align(ids, roster["row_ids"])
        for key in ("labels", "file_types"):
            if table[key].shape != ids.shape or not np.array_equal(table[key][order], roster[key]):
                raise ValueError(f"{scores}: {key} differs from the frozen roster")
        names = table["route_names"]
        logits = policy.table_logits(table)
        if names.ndim != 1 or len(np.unique(names)) != len(names) or logits.shape != (len(names), len(ids)):
            raise ValueError(f"{scores}: malformed routes or logit matrix")
        if not len(names) or not np.isfinite(logits).any(axis=0).all() or np.isinf(logits).any():
            raise ValueError(f"{scores}: every artifact needs a finite score and no infinite logits")
        _, levels = ladder.row_levels(
            {"route_names": names, "file_types": table["file_types"], policy.SCORE_KEY: logits},
            config, policies, order,
        )
    return ladder.wire_levels(levels) <= level


def freeze(
    output: Path, roster: Path, incumbent: Path, candidate: Path, *,
    max_recall_loss: float, max_fpr_increase_per_100m: float, max_candidate_fpr_per_100m: float,
) -> None:
    """Commit the roster, bundles and decision margins before scoring."""
    _validate_margins(max_recall_loss, max_fpr_increase_per_100m, max_candidate_fpr_per_100m)
    frozen = {
        "schema": SCHEMA, "roster": str(roster.resolve()), "roster_sha256": digest(roster),
        "incumbent_bundle_sha256": bundle_digest(incumbent), "candidate_bundle_sha256": bundle_digest(candidate),
        "max_recall_loss": max_recall_loss, "max_fpr_increase_per_100m": max_fpr_increase_per_100m,
        "max_candidate_fpr_per_100m": max_candidate_fpr_per_100m,
    }
    with output.open("x") as stream:
        json.dump(frozen, stream, indent=2, allow_nan=False)
        stream.write("\n")


def _load_freeze(frozen_path: Path) -> tuple[dict, dict]:
    frozen = json.loads(frozen_path.read_text())
    if frozen["schema"] != SCHEMA or "cohort" in frozen:
        raise ValueError("expected a freeze manifest before scoring")
    roster_path = Path(frozen["roster"])
    if digest(roster_path) != frozen["roster_sha256"]:
        raise ValueError("roster differs from the freeze manifest")
    with np.load(roster_path, allow_pickle=False) as rows:
        ids, labels, types = (rows[key] for key in ("row_ids", "labels", "file_types"))
        if ids.ndim != 1 or ids.dtype.kind not in "iu" or len(np.unique(ids)) != len(ids):
            raise ValueError("roster needs unique integer row IDs")
        if labels.shape != ids.shape or types.shape != ids.shape or not np.isin(labels, [0, 1]).all():
            raise ValueError("roster needs a binary label and file type for each row")
        order = np.argsort(ids)
        roster = {"row_ids": ids[order], "labels": labels[order], "file_types": types[order]}
        if "sha256" in rows:
            if rows["sha256"].shape != ids.shape:
                raise ValueError("roster needs one SHA-256 per row")
            roster["sha256"] = rows["sha256"][order]
    return frozen, roster


def _verify_bundles(frozen: dict, incumbent: Path, candidate: Path) -> None:
    for role, root in (("incumbent", incumbent), ("candidate", candidate)):
        if bundle_digest(root) != frozen[f"{role}_bundle_sha256"]:
            raise ValueError(f"{role} bundle differs from the freeze manifest")


def prepare(
    frozen_path: Path, output: Path, incumbent: Path, candidate: Path,
    incumbent_scores: Path, candidate_scores: Path,
) -> dict:
    """Evaluate the frozen cuts and write the paired evidence and publish manifest."""
    frozen, roster = _load_freeze(frozen_path)
    _verify_bundles(frozen, incumbent, candidate)
    fired = {}
    for role, root, scores in (("incumbent", incumbent, incumbent_scores), ("candidate", candidate, candidate_scores)):
        fired[f"{role}_fired"] = _firing_rows(root, scores, frozen[f"{role}_bundle_sha256"], roster)
    return _write_evidence(output, frozen, roster, fired)


def _write_evidence(output: Path, frozen: dict, roster: dict, fired: dict) -> dict:
    result = compare(
        roster["labels"], fired["incumbent_fired"], fired["candidate_fired"],
        max_recall_loss=frozen["max_recall_loss"],
        max_fpr_increase_per_100m=frozen["max_fpr_increase_per_100m"],
        max_candidate_fpr_per_100m=frozen["max_candidate_fpr_per_100m"],
    )
    cohort = output.with_suffix(".npz")
    if cohort == output or output.exists():
        raise ValueError("output must name a new manifest distinct from its NPZ")
    with cohort.open("xb") as stream:
        np.savez_compressed(stream, row_ids=roster["row_ids"], labels=roster["labels"], **fired)
    with output.open("x") as stream:
        json.dump({**frozen, "cohort": cohort.name, "cohort_sha256": digest(cohort)}, stream, indent=2)
        stream.write("\n")
    return result


def score(
    frozen_path: Path, output: Path, incumbent: Path, candidate: Path, *,
    db: str, scorer: Path, incumbent_scorer: Path | None = None,
) -> dict:
    """Read reports once from one DB snapshot and run both frozen models on each report."""
    from collimator import data

    frozen, roster = _load_freeze(frozen_path)
    _verify_bundles(frozen, incumbent, candidate)
    cut_spaces = [json.loads((root / "config.json").read_text()).get("cut_space")
                  for root in (incumbent, candidate)]
    if incumbent_scorer is None and cut_spaces[0] != cut_spaces[1]:
        raise ValueError("bundle cut spaces differ; supply --incumbent-scorer built for the incumbent")
    binaries = {"scorer_sha256": scorer}
    if incumbent_scorer is not None:
        binaries["incumbent_scorer_sha256"] = incumbent_scorer
    fingerprints = {name: digest(path) for name, path in binaries.items()}
    ids = roster["row_ids"].tolist()
    metadata = data.selected_sample_metadata(db, ids)
    for index, (row_id, label, file_type) in enumerate(zip(ids, roster["labels"], roster["file_types"], strict=True)):
        if row_id not in metadata or metadata[row_id][1:] != (label, file_type):
            raise ValueError(f"row {row_id}: label or file type differs from the frozen roster")
        if "sha256" in roster and metadata[row_id][0] != roster["sha256"][index]:
            raise ValueError(f"row {row_id}: digest differs from the frozen roster")

    def command(binary, before, after):
        return [str(binary.resolve()), "--incumbent", str(before.resolve()), "--candidate", str(after.resolve())]

    fields = ("incumbent_fired", "candidate_fired")
    if incumbent_scorer is None:
        jobs = [(command(scorer, incumbent, candidate), fields)]
    else:
        # Let each runtime load only the bundle it understands.
        jobs = [(command(incumbent_scorer, incumbent, incumbent), fields[:1]),
                (command(scorer, candidate, candidate), fields[1:])]
    evidence_hash = hashlib.sha256()
    fired = {f"{role}_fired": np.empty(len(ids), dtype=bool) for role in ("incumbent", "candidate")}
    with ExitStack() as stack:
        active = []
        with ExitStack() as inputs:
            streams = []
            for argv, output_fields in jobs:
                results = stack.enter_context(tempfile.TemporaryFile(mode="w+b"))
                process = stack.enter_context(subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=results))
                assert process.stdin is not None
                streams.append(inputs.enter_context(process.stdin))
                active.append((process, results, output_fields))
            try:
                seen = 0
                for row_id, item in data.iter_cleave_results(db, ids):
                    if seen >= len(ids) or row_id != ids[seen]:
                        raise ValueError(f"row {ids[seen] if seen < len(ids) else row_id}: report missing or out of order")
                    report = item["cleave_result"]
                    file = report["files"][0]
                    if file["sha"] != metadata[row_id][0] or (file["type"] or "unknown") != metadata[row_id][2]:
                        raise ValueError(f"row {row_id}: reconstructed report identity differs from the frozen roster")
                    line = (json.dumps({"row_id": row_id, "report": report}, allow_nan=False) + "\n").encode()
                    for stream in streams:
                        stream.write(line)
                    evidence_hash.update(line)
                    seen += 1
                if seen != len(ids):
                    raise ValueError(f"row {ids[seen]}: report missing")
            except BrokenPipeError as error:
                raise ValueError("Scan confirmation scorer rejected the input") from error
        for process, results, output_fields in active:
            if process.wait():
                raise ValueError(f"Scan confirmation scorer for {', '.join(output_fields)} exited with status {process.returncode}")
            results.seek(0)
            for index, row_id in enumerate(ids):
                row = json.loads(results.readline())
                if row["row_id"] != row_id or any(type(row[key]) is not bool for key in output_fields):
                    raise ValueError(f"Scan confirmation scorer returned invalid evidence for row {row_id}")
                for key in output_fields:
                    fired[key][index] = row[key]
            if results.readline():
                raise ValueError("Scan confirmation scorer returned extra rows")
    _verify_bundles(frozen, incumbent, candidate)
    if any(digest(path) != fingerprints[name] for name, path in binaries.items()):
        raise ValueError("Scan confirmation scorer changed during the run")
    frozen["reports_sha256"] = evidence_hash.hexdigest()
    frozen.update(fingerprints)
    return _write_evidence(output, frozen, roster, fired)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--bundle-digest", type=Path, help="Print the fingerprint of this frozen bundle.")
    mode.add_argument("--freeze", type=Path, help="Write this freeze manifest before scoring.")
    mode.add_argument("--prepare", type=Path, help="Read this freeze manifest and prepare paired confirmation.")
    mode.add_argument("--score", type=Path, help="Stream the frozen roster's reports through Scan.")
    mode.add_argument("--sample", type=Path, help="Write a sampled Hopper roster to this NPZ.")
    mode.add_argument("--size", action="store_true", help="Report best-case sample-size bounds before collecting.")
    for name in ("roster", "incumbent", "candidate", "incumbent-scores", "candidate-scores", "output"):
        parser.add_argument(f"--{name}", type=Path)
    for name in ("max-recall-loss", "max-fpr-increase-per-100m", "max-candidate-fpr-per-100m"):
        parser.add_argument(f"--{name}", type=float)
    parser.add_argument("--db", help="Read-only Hopper corpus DSN for --sample or --score.")
    parser.add_argument("--after-id", type=int, help="Exclude all IDs through the last sample seen by either bundle.")
    parser.add_argument("--through-id", type=int, help="Inclusive upper ID bound of the prospective sampling frame.")
    parser.add_argument("--benign", type=int, help="Number of benign rows to sample.")
    parser.add_argument("--malware", type=int, help="Number of malware rows to sample.")
    parser.add_argument("--seed", type=int, help="Predeclared seed for stratified sampling.")
    parser.add_argument("--scorer", type=Path, help="Path to the scan-confirm-defaults binary.")
    parser.add_argument("--incumbent-scorer", type=Path, help="Scorer built with the incumbent's compatible Scan checkout.")
    args = parser.parse_args()
    try:
        if args.bundle_digest:
            print(bundle_digest(args.bundle_digest))
            return 0
        if args.size:
            if args.max_recall_loss is None or args.max_candidate_fpr_per_100m is None:
                parser.error("--size requires --max-recall-loss and --max-candidate-fpr-per-100m")
            print(json.dumps(minimum_cohort(args.max_recall_loss, args.max_candidate_fpr_per_100m), sort_keys=True))
            return 0
        required = [] if args.sample else ["incumbent", "candidate"]
        if args.sample:
            required += ["db", "after_id", "through_id", "benign", "malware", "seed"]
        elif args.freeze:
            required += ["roster", "max_recall_loss", "max_fpr_increase_per_100m", "max_candidate_fpr_per_100m"]
        elif args.prepare:
            required += ["output", "incumbent_scores", "candidate_scores"]
        else:
            required += ["output", "db", "scorer"]
        for name in required:
            if getattr(args, name) is None:
                parser.error(f"--{name.replace('_', '-')} is required in this mode")
        if args.sample:
            print(json.dumps(sample(
                args.sample, db=args.db, after_id=args.after_id, through_id=args.through_id,
                benign=args.benign, malware=args.malware, seed=args.seed,
            ), sort_keys=True))
        elif args.freeze:
            freeze(
                args.freeze, args.roster, args.incumbent, args.candidate,
                max_recall_loss=args.max_recall_loss,
                max_fpr_increase_per_100m=args.max_fpr_increase_per_100m,
                max_candidate_fpr_per_100m=args.max_candidate_fpr_per_100m,
            )
        elif args.prepare:
            report = prepare(
                args.prepare, args.output, args.incumbent, args.candidate, args.incumbent_scores, args.candidate_scores,
            )
            print(json.dumps(report, sort_keys=True))
        else:
            report = score(args.score, args.output, args.incumbent, args.candidate,
                           db=args.db, scorer=args.scorer, incumbent_scorer=args.incumbent_scorer)
            print(json.dumps(report, sort_keys=True))
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
