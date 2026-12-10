#!/usr/bin/env python3
"""Check the staged model recommendation and the two legacy fallback constants.

Each bundle owns its own operating point. Only the fallback for records
without policy must agree across Collimator and Scan.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from collimator.thresholds import DEFAULT_SEVERITY_LEVEL  # noqa: E402


def _litmus_const(litmus_dir: Path) -> int | None:
    text = (litmus_dir / "src" / "model.rs").read_text()
    m = re.search(r"pub const DEFAULT_SEVERITY_LEVEL:\s*u\d+\s*=\s*([\d_]+)", text)
    return int(m.group(1)) if m else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--staged", type=Path, required=True, help="staged bundle dir (contains config.json)")
    ap.add_argument("--litmus-dir", type=Path, required=True, help="litmus checkout root")
    args = ap.parse_args(argv)

    col = int(DEFAULT_SEVERITY_LEVEL)
    cfg = json.loads((args.staged / "config.json").read_text()).get("default_severity_level")
    lit = _litmus_const(args.litmus_dir)

    print(f"bundle default FPR={cfg}; legacy fallback: collimator={col} scan={lit}")

    problems: list[str] = []
    if type(cfg) is not int or not 0 <= cfg <= 32767:
        problems.append(
            f"staged bundle default_severity_level must be an integer in 0..32767 (got {cfg!r})"
        )
    if lit is None:
        problems.append(f"could not parse litmus DEFAULT_SEVERITY_LEVEL from {args.litmus_dir}/src/model.rs")
    elif lit != col:
        problems.append(
            f"litmus fallback const={lit} != collimator {col} — update "
            "litmus/src/model.rs `pub const DEFAULT_SEVERITY_LEVEL`"
        )

    if problems:
        print("ERROR: invalid bundle policy or legacy fallback:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("ok: the bundle names its default and the legacy fallbacks agree")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
