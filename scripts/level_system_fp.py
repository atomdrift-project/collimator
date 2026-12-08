#!/usr/bin/env python3
"""LEVEL_PLAN.md step 2 (partial): what Scan's trait floor adds to the model's false positives.

The model evaluation scores each file with the routes and policies alone. Scan also applies a trait
floor (../scan/src/engine/verdict.rs `trait_floor`): from cleave's findings, independent of the
model and of the level, it raises a file to Hostile (a reviewed trait, or confident crit-5 evidence
across families) or to Suspicious (confident crit-4s across families). A floor that fires on a
benign file adds a false positive at every level, so it bounds how strict an honest level can be.

This replays the floor, ported line for line, on the stored atomscan report of a random sample of
test-partition files (sha bucket < 32; nothing here selects anything, so reading test is a
measurement, not tuning), and combines it with the model's decision at given levels (shipped
policies, optionally shifted by a shared logit delta as in level_curve.py).

Limits: the stored report carries the findings of the ruleset it was scanned with, not today's;
member roll-up and adopted dependency verdicts are not modelled (each file is judged on its own).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from collimator import data, features, policy  # noqa: E402
from level_curve import swept_logit_margin  # noqa: E402

# ../scan/src/engine/verdict.rs
HOSTILE_CRIT5 = 2
HOSTILE_SEVERE = 3
HOSTILE_FAMILIES = 3
SUSPICIOUS_FAMILIES = 3
FAMILY_DEPTH = 2
MIN_CONFIDENCE = 0.76
REVIEWED_MIN_CONFIDENCE = 0.98
REVIEWED = {
    "objectives/impact/crypto-manipulation/hijack-transfer/address::browser-selected-wallet-copy-override",
    "objectives/exfiltration/stealer/financial/payment-card::payment-input-websocket-value-flow",
    "objectives/exfiltration/stealer/credential/environment/current-process/selected-value::httpx-credential-env-values-concealed-upload",
    "objectives/execution/automation/prompt-agent::chat-template-download-and-run",
    "objectives/exfiltration/llm::chat-template-secret-exfil",
    "objectives/exfiltration/llm::chat-template-conversation-url",
}
KNOWN_SOFTWARE = ("well-known/app/", "well-known/lib/", "well-known/tool/", "well-known/game/",
                  "well-known/dual-use/")
HOSTILE, SUSPICIOUS = 5, 4


def family(trait_id: str) -> str:
    path = trait_id.split("::", 1)[0]
    cuts = [i for i, ch in enumerate(path) if ch == "/"]
    return path[:cuts[FAMILY_DEPTH - 1]] if len(cuts) >= FAMILY_DEPTH else path


def floor(findings: list) -> tuple[str, str] | None:
    """(class, arm) the trait floor raises a file to, before comparing with the model; None if nothing."""
    hostile = suspicious = 0
    severe_fam: set[str] = set()
    susp_fam: set[str] = set()
    known = reviewed = False
    for f in findings:
        if not isinstance(f, dict):
            continue
        # Stored reports use cleave's long keys (id/crit/conf) or the legacy short ones (i/l/c).
        tid = str(f.get("id") or f.get("i") or "")
        conf = float(features.finding_conf(f) or 0.0)
        crit = int(features.finding_crit(f) or 0)
        if crit not in range(6):
            crit = 0
        if crit == HOSTILE and conf >= REVIEWED_MIN_CONFIDENCE and tid in REVIEWED:
            reviewed = True
        if conf < MIN_CONFIDENCE:
            continue
        if tid.startswith(KNOWN_SOFTWARE):
            known = True
        if crit == HOSTILE:
            hostile += 1
            severe_fam.add(family(tid))
        elif crit == SUSPICIOUS:
            suspicious += 1
            fam = family(tid)
            severe_fam.add(fam)
            susp_fam.add(fam)
    if reviewed:
        return "hostile", "reviewed"
    if (hostile >= HOSTILE_CRIT5 + (1 if known else 0) and hostile + suspicious >= HOSTILE_SEVERE
            and len(severe_fam) >= HOSTILE_FAMILIES):
        return "hostile", "crit5"
    if len(susp_fam) >= SUSPICIOUS_FAMILIES:
        return "suspicious", "crit4"
    return None


def fetch_floors(dsn: str, ids: list[int], workers: int) -> dict[int, tuple[str, str] | None]:
    import psycopg  # noqa: PLC0415

    def batch(chunk: list[int]) -> dict[int, tuple[str, str] | None]:
        out: dict[int, tuple[str, str] | None] = {}
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("SET search_path = verdict")
            cur.execute("SELECT sample_id, detail FROM verdicts WHERE scanner_id = 1 AND sample_id = ANY(%s)",
                        (chunk,))
            for sid, detail in cur:
                report = data.decode_report(detail)
                if report is not None:
                    out[int(sid)] = floor(features.file_findings(report))
        return out

    chunks = [ids[i:i + 2000] for i in range(0, len(ids), 2000)]
    result: dict[int, tuple[str, str] | None] = {}
    with ThreadPoolExecutor(workers) as pool:
        for n, part in enumerate(pool.map(batch, chunks), 1):
            result.update(part)
            if n % 20 == 0:
                print(f"  {n}/{len(chunks)} batches", flush=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--azoth-root", type=Path, default=ROOT / "out/models/azoth")
    parser.add_argument("--dsn", default="postgres://hopper@localhost:5432/hopper")
    parser.add_argument("--benign", type=int, default=200_000, help="test benign files to sample")
    parser.add_argument("--malware", type=int, default=40_000, help="test malware files to sample")
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--output", type=Path, default=ROOT / "out/level_plan/system_fp.json")
    args = parser.parse_args()

    with np.load(args.azoth_root / "score_table.npz") as npz:
        table = {k: npz[k] for k in ("row_ids", "labels", "file_types", "sha_bucket", "route_names", policy.SCORE_KEY)}
    config = json.loads((args.azoth_root / "config.json").read_text())
    policies = json.loads((args.azoth_root / "route_policies.json").read_text())
    test = np.flatnonzero(table["sha_bucket"] < data.TEST_BUCKET_MAX)
    rng = np.random.default_rng(args.seed)
    picks = []
    for label, n in ((0, args.benign), (1, args.malware)):
        pool = test[table["labels"][test] == label]
        picks.append(np.sort(rng.choice(pool, size=min(n, len(pool)), replace=False)))
    rows = np.concatenate(picks)
    labels, fts = table["labels"][rows], table["file_types"][rows]
    routes = [str(r) for r in table["route_names"]]

    # Model margins (logit units) for today's L0 and L25 swept decisions.
    m0, m25 = np.full(len(rows), -np.inf), np.full(len(rows), -np.inf)
    for ft in np.unique(fts):
        idx = np.flatnonzero(fts == ft)
        scores = {name: table[policy.SCORE_KEY][j][rows[idx]] for j, name in enumerate(routes)}
        levels = policy.routing_levels(scores, config, policies, str(ft))
        m0[idx] = swept_logit_margin(scores, levels, 0, len(idx))
        m25[idx] = swept_logit_margin(scores, levels, 25, len(idx))
    del table[policy.SCORE_KEY]

    ids = [int(x) for x in table["row_ids"][rows]]
    print(f"fetching {len(ids):,} stored reports", flush=True)
    floors = fetch_floors(args.dsn, ids, args.workers)
    have = np.array([i in floors for i in ids])
    fl = [floors.get(i) for i in ids]
    f_host = np.array([f is not None and f[0] == "hostile" for f in fl])
    f_susp = np.array([f is not None and f[0] == "suspicious" for f in fl])

    decisions = {
        "today L0": m0 >= 0, "today L25": m25 >= 0,
        "new L100 (L0 policies +0.85)": m0 >= 0.85, "new L25 (L0 policies +3.05)": m0 >= 3.05,
    }
    out = {"benign_sampled": int((labels == 0).sum()), "malware_sampled": int((labels == 1).sum()),
           "with_report": {"benign": int((have & (labels == 0)).sum()), "malware": int((have & (labels == 1)).sum())},
           "floor": {}, "levels": {}}
    for name, lab in (("benign", 0), ("malware", 1)):
        m = have & (labels == lab)
        arms = Counter(f[1] for f, keep in zip(fl, m, strict=True) if keep and f is not None)
        out["floor"][name] = {"hostile": int((f_host & m).sum()), "suspicious": int((f_susp & m).sum()),
                              "arms": dict(arms), "n": int(m.sum())}
    b, mal = have & (labels == 0), have & (labels == 1)
    nb, nm = int(b.sum()), int(mal.sum())
    print(f"\nreports: {nb:,} benign, {nm:,} malware (test partition, random)")
    for name, v in out["floor"].items():
        print(f"floor on {name}: hostile {v['hostile']:,}, suspicious {v['suspicious']:,} of {v['n']:,}  arms {v['arms']}")
    print(f"\n{'decision':<30} {'model FP':>9} {'+floor hostile':>15} {'+floor any':>11}   per 100M: model / +hostile / +any   "
          f"recall: model / +hostile")
    for name, fire in decisions.items():
        a, h, s = (fire & b).sum(), ((fire | f_host) & b).sum(), ((fire | f_host | f_susp) & b).sum()
        ra, rh = 100 * (fire & mal).sum() / nm, 100 * ((fire | f_host) & mal).sum() / nm
        out["levels"][name] = {"model_fp": int(a), "with_floor_hostile_fp": int(h), "with_floor_any_fp": int(s),
                               "model_recall": ra, "with_floor_hostile_recall": rh}
        print(f"{name:<30} {a:>9,} {h:>15,} {s:>11,}   {1e8 * a / nb:7.0f} / {1e8 * h / nb:7.0f} / {1e8 * s / nb:7.0f}   "
              f"{ra:5.1f}% / {rh:5.1f}%")
    by_ft = Counter(str(ft) for ft, keep in zip(fts, b & f_host, strict=True) if keep)
    out["floor_hostile_benign_by_filetype"] = dict(by_ft.most_common())
    print("\nfloor-hostile benign files by filetype:", dict(by_ft.most_common(12)))
    args.output.write_text(json.dumps(out, indent=1))
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
