#!/usr/bin/env python3
"""Measure false positives on a frozen benign-package roster from Scan captures.

Read one SHA-256 per line, a baseline `json-full --all-members` capture, and
two compact captures at the same model default, with and without dependency
following. No scans, network requests or sample downloads are performed here.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from itertools import islice
from pathlib import Path


def _objects(path: Path):
    with path.open() as stream:
        for number, line in enumerate(stream, 1):
            if line.strip():
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise ValueError(f"{path}:{number}: expected an object")
                yield value


def _files(path: Path):
    records = iter(_objects(path))
    for obj in records:
        if "decision" in obj:  # a failed or filtered scan has no full body
            continue
        if obj.get("v") != 8 or type(obj.get("files")) is not int or not 1 <= obj["files"]:
            raise ValueError(f"{path}: expected a v8 header")
        files = list(islice(records, obj["files"]))
        if len(files) != obj["files"] or any(not isinstance(f.get("sha256"), str) for f in files):
            raise ValueError(f"{path}: incomplete file lines")
        # Scan emits a report line after the file lines for each file naming one.
        for _ in range(sum(bool(f.get("report")) for f in files)):
            report = next(records, None)
            if report is None or "v" in report or "decision" in report:
                raise ValueError(f"{path}: incomplete report lines")
        root = files[0]
        members: Counter = Counter(listed=len(files) - 1)
        for file in files[1:]:
            own = file.get("verdict") or {}
            if _class(own) and not own.get("in"):
                members["directly_observed"] += 1
                members["hostile"] += _class(own) == "hostile"
            else:
                members["missing_or_inherited"] += 1
        yield root["sha256"], (obj.get("scan") or {}, root.get("verdict") or {},
                              (root.get("ml") or {}).get("model"), members)


def _index(rows, roster: set[str]) -> dict:
    result = {}
    for key, row in rows:
        if key is None:  # a scan may fail before hashing the artifact
            continue
        if key not in roster or key in result:
            raise ValueError(f"unexpected or repeated artifact: {key}")
        result[key] = row
    return result


def _stamp(row: dict, *, full: bool = False) -> tuple:
    return (row.get("engine" if full else "engine_version"), row.get("ruleset" if full else "traits_version"),
            row.get("default_fpr"), row.get("max_fpr"))


def _class(obj: dict) -> str | None:
    value = obj.get("class")
    return value if value in {"hostile", "suspicious", "benign", "dual-use"} else None


def _bucket(n: int) -> str:
    return "0" if not n else "1–10" if n <= 10 else "11–100" if n <= 100 else "101–1000" if n <= 1000 else ">1000"


def summarize(roster: set[str], full: Path, baseline: Path, with_dependencies: Path) -> dict:
    docs = _index(_files(full), roster)
    before, after = (_index(((row.get("sha256"), row) for row in _objects(path)), roster)
                     for path in (baseline, with_dependencies))
    packages: dict[str, Counter] = {}
    member_counts: Counter = Counter()
    excluded: Counter = Counter()
    stamps = set()
    models = set()
    classes = {"hostile", "suspicious", "benign", "dual-use"}
    for sha in sorted(roster):
        if sha not in docs or sha not in before or sha not in after:
            excluded["incomplete_capture"] += 1
            continue
        scan, verdict, model, members = docs[sha]
        off, on = before[sha], after[sha]
        if any(r.get("decision") not in {"allow", "block"} or r.get("source") or r.get("severity") not in classes
               for r in (off, on)):
            excluded["not_analyzed"] += 1
            continue
        stamp = _stamp(scan, full=True)
        if (any(x is None or x == "" for x in stamp) or stamp != _stamp(off) or stamp != _stamp(on) or
                any(r.get("effective_fpr") != stamp[2] for r in (off, on))):
            raise ValueError(f"{sha}: captures must use the same identified policy at its default")
        if _class(verdict) != off["severity"]:
            raise ValueError(f"{sha}: baseline compact and full classes differ")
        if not model:
            raise ValueError(f"{sha}: full capture does not identify the model bundle")
        stamps.add(stamp)
        models.add(model)
        counts = packages.setdefault(_bucket(members["listed"]), Counter())
        counts["packages"] += 1
        counts["baseline_hostile"] += off["severity"] == "hostile"
        counts["with_dependencies_hostile"] += on["severity"] == "hostile"
        counts["member_decided_hostile"] += _class(verdict) == "hostile" and bool(verdict.get("in"))
        counts["newly_hostile_with_dependencies"] += off["severity"] != "hostile" and on["severity"] == "hostile"
        counts["no_longer_hostile_with_dependencies"] += off["severity"] == "hostile" and on["severity"] != "hostile"
        member_counts.update(members)
    if len(stamps) > 1 or len(models) > 1:
        raise ValueError("captures mix release policies or model bundles")
    def package_counts(counts: Counter) -> dict:
        n = counts["packages"]
        return {**counts, "baseline_hostile_fraction": counts["baseline_hostile"] / n if n else None,
                "with_dependencies_hostile_fraction": counts["with_dependencies_hostile"] / n if n else None}

    totals: Counter = Counter()
    for counts in packages.values():
        totals.update(counts)
    by_size = {size: package_counts(counts) for size, counts in packages.items()}
    n_members = member_counts["directly_observed"]
    engine, ruleset, default, maximum = next(iter(stamps), (None, None, None, None))
    return {
        "packages_in_roster": len(roster), "excluded": dict(excluded), "packages": package_counts(totals),
        "packages_by_listed_member_count": by_size,
        "model": next(iter(models), None), "engine": engine, "ruleset": ruleset,
        "default_fpr": default, "max_fpr": maximum,
        "members": {**member_counts, "observed_hostile_fraction": member_counts["hostile"] / n_members if n_members else None},
        "scope": "observed benign-package outcomes; member counts are from emitted file records; dependency differences are paired",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("roster", "full", "baseline", "with-dependencies", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    roster = [line.strip().lower() for line in args.roster.read_text().splitlines() if line.strip()]
    if not roster or len(set(roster)) != len(roster) or any(not re.fullmatch(r"[0-9a-f]{64}", sha) for sha in roster):
        parser.error("roster must contain one unique SHA-256 per line")
    try:
        result = summarize(set(roster), args.full, args.baseline, args.with_dependencies)
        with args.output.open("x") as output:
            json.dump(result, output, indent=2)
            output.write("\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
