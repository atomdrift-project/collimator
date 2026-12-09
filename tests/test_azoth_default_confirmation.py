import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from collimator import data
from scripts.azoth_default_confirmation import (
    BOUND_TAIL, PER, RECALL_FLOOR, binomial_bounds, bundle_digest, compare, confirm,
    digest, freeze, minimum_cohort, prepare, sample, score,
)


def test_minimum_cohort_matches_the_actual_confidence_bounds():
    limits = minimum_cohort(0.002, 3000)
    benign = limits["benign_min_if_zero_candidate_fp"]
    perfect = limits["malware_min_if_no_misses"]
    guard = limits["malware_min_for_recall_guard_if_no_disagreements"]
    assert binomial_bounds(0, benign, BOUND_TAIL)[1] * PER <= 3000
    assert binomial_bounds(0, benign - 1, BOUND_TAIL)[1] * PER > 3000
    assert binomial_bounds(perfect, perfect, BOUND_TAIL)[0] >= RECALL_FLOOR
    assert binomial_bounds(perfect - 1, perfect - 1, BOUND_TAIL)[0] < RECALL_FLOOR
    assert binomial_bounds(0, guard, BOUND_TAIL)[1] <= 0.002
    assert binomial_bounds(0, guard - 1, BOUND_TAIL)[1] > 0.002
    assert minimum_cohort(0, 0)["benign_min_if_zero_candidate_fp"] is None
    assert minimum_cohort(0, 0)["malware_min_for_recall_guard_if_no_disagreements"] is None


def test_default_confirmation_gates_paired_outcomes():
    labels = np.r_[np.zeros(100_000, dtype=bool), np.ones(20_000, dtype=bool)]
    incumbent = np.zeros_like(labels)
    incumbent[:200] = True
    incumbent[-17_000:] = True
    candidate = incumbent.copy()
    candidate[:120] = False
    margins = dict(max_recall_loss=0.002, max_fpr_increase_per_100m=0, max_candidate_fpr_per_100m=200_000)
    result = compare(labels, incumbent, candidate, **margins)
    assert result["status"] == "pass"
    assert result["fpr_delta_per_100m"]["losses"] == 120
    assert result["recall_delta"]["estimate"] == 0

    assert compare(labels, incumbent, incumbent, **margins)["status"] == "inconclusive"
    assert compare(labels, candidate, incumbent, **margins)["status"] == "fail"

    higher_recall = incumbent.copy()
    higher_recall[-18_000:] = True
    result = compare(labels, incumbent, higher_recall, **(margins | {
        "max_fpr_increase_per_100m": 10_000,
        "max_candidate_fpr_per_100m": 300_000,
    }))
    assert result["status"] == "pass"
    assert result["more_recall"] and not result["quieter"]

    candidate[-17_000:-14_000] = False
    assert compare(labels, incumbent, candidate, **margins)["status"] == "fail"


def test_confirmation_rejects_changed_bundle_and_duplicate_rows(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "config.json").write_text("{}")
    cohort = tmp_path / "cohort.npz"
    np.savez(cohort, row_ids=[1, 1], labels=[0, 1], incumbent_fired=[0, 1], candidate_fired=[0, 1])
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "schema": "azoth.default_confirmation.v1",
        "incumbent_bundle_sha256": bundle_digest(tmp_path / "a"),
        "candidate_bundle_sha256": bundle_digest(tmp_path / "b"),
        "cohort": cohort.name,
        "cohort_sha256": digest(cohort),
    }))
    with pytest.raises(ValueError, match="unique row ID"):
        confirm(manifest, tmp_path / "b", tmp_path / "a")
    (tmp_path / "b" / "config.json").write_text('{"default_severity_level": 2500}')
    with pytest.raises(ValueError, match="candidate bundle differs"):
        confirm(manifest, tmp_path / "b", tmp_path / "a")


def test_prepare_replays_each_default_and_matches_rows_by_id(tmp_path):
    incumbent, candidate = tmp_path / "incumbent", tmp_path / "candidate"
    curve = {"a_last": 0, "a_max": 8, "l0_t": 6, "knots": [[1, 5], [100, 1]],
             "fallback": {"l0": 0, "sweep": 0}}
    for root, budget in ((incumbent, 100), (candidate, 1)):
        root.mkdir()
        (root / "config.json").write_text(json.dumps({
            "default_severity_level": budget, "level_curve": curve, "levels": [],
        }))
        (root / "route_policies.json").write_text('{"routes": {}}')
    roster = tmp_path / "roster.npz"
    np.savez(roster, row_ids=[17, 4], labels=[1, 0], file_types=["zip", "pdf"])
    frozen = tmp_path / "freeze.json"
    freeze(frozen, roster, incumbent, candidate,
           max_recall_loss=0.002, max_fpr_increase_per_100m=0, max_candidate_fpr_per_100m=2000)
    incumbent_scores, candidate_scores = tmp_path / "i.npz", tmp_path / "c.npz"
    np.savez(incumbent_scores, bundle_sha256=bundle_digest(incumbent),
             row_ids=[17, 4], labels=[1, 0], file_types=["zip", "pdf"],
             route_names=["general"], logits=[[6.0, 2.0]])
    np.savez(candidate_scores, bundle_sha256=bundle_digest(candidate),
             row_ids=[4, 17], labels=[0, 1], file_types=["pdf", "zip"],
             route_names=["general"], logits=[[2.0, 6.0]])
    output = tmp_path / "result.json"
    report = prepare(frozen, output, incumbent, candidate, incumbent_scores, candidate_scores)
    assert report["incumbent_tp"] == report["candidate_tp"] == 1
    assert report["incumbent_fp"] == 1
    assert report["candidate_fp"] == 0
    assert confirm(output, candidate, incumbent) == report

    np.savez(candidate_scores, bundle_sha256=bundle_digest(candidate),
             row_ids=[5, 17], labels=[0, 1], file_types=["pdf", "zip"],
             route_names=["general"], logits=[[2.0, 6.0]])
    with pytest.raises(ValueError, match="missing, extra, or duplicate"):
        prepare(frozen, tmp_path / "wrong.json", incumbent, candidate, incumbent_scores, candidate_scores)


@pytest.mark.parametrize("split_scoring", [False, True])
def test_score_streams_shared_reports_and_records_provenance(tmp_path, monkeypatch, split_scoring):
    incumbent, candidate = tmp_path / "incumbent", tmp_path / "candidate"
    for root in (incumbent, candidate):
        root.mkdir()
        (root / "config.json").write_text("{}")
    if split_scoring:
        (candidate / "config.json").write_text('{"cut_space":"logit"}')
    roster = tmp_path / "roster.npz"
    np.savez(roster, row_ids=[17, 4], labels=[1, 0], file_types=["zip", "pdf"])
    frozen = tmp_path / "freeze.json"
    freeze(frozen, roster, incumbent, candidate,
           max_recall_loss=0.002, max_fpr_increase_per_100m=0, max_candidate_fpr_per_100m=2000)
    metadata = {4: ("sha-4", 0, "pdf"), 17: ("sha-17", 1, "zip")}
    monkeypatch.setattr(data, "selected_sample_metadata", lambda *_: metadata)

    def reports(_db, ids):
        assert ids == [4, 17]
        for row_id in ids:
            sha, _, file_type = metadata[row_id]
            yield row_id, {"cleave_result": {"files": [{"sha": sha, "type": file_type}]}}

    monkeypatch.setattr(data, "iter_cleave_results", reports)
    scorer = tmp_path / "scorer"
    scorer.write_text(f"""#!{sys.executable}
import json
import sys
for line in sys.stdin:
    row = json.loads(line)
    assert row["report"]["files"][0]["sha"] == f"sha-{{row['row_id']}}"
    print(json.dumps({{
        "row_id": row["row_id"],
        "incumbent_fired": True,
        "candidate_fired": row["row_id"] == 17,
    }}))
""")
    scorer.chmod(0o700)
    output = tmp_path / "confirmation.json"
    legacy_scorer = None
    if split_scoring:
        with pytest.raises(ValueError, match="supply --incumbent-scorer"):
            score(frozen, output, incumbent, candidate, db="unused", scorer=scorer)
        legacy_scorer = tmp_path / "legacy-scorer"
        original = scorer.read_text()
        def constrain(path, role):
            stub = original.replace("import sys\n", f"import sys\nassert sys.argv[2] == sys.argv[4] == {str(role)!r}\n")
            path.write_text(stub)
            path.chmod(0o700)
        constrain(legacy_scorer, incumbent)
        constrain(scorer, candidate)
    report = score(frozen, output, incumbent, candidate, db="unused", scorer=scorer, incumbent_scorer=legacy_scorer)
    assert (report["incumbent_fp"], report["candidate_fp"]) == (1, 0)
    assert confirm(output, candidate, incumbent) == report
    manifest = json.loads(output.read_text())
    assert manifest["scorer_sha256"] == digest(scorer)
    if legacy_scorer:
        assert manifest["incumbent_scorer_sha256"] == digest(legacy_scorer)
    assert len(manifest["reports_sha256"]) == 64


def test_sample_selects_deterministic_unique_rows_in_fixed_range(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "SAMPLE_PREDICATE", "")
    monkeypatch.setattr(data, "_connect", lambda _, *, repeatable_read: nullcontext(repeatable_read))
    rows = [
        SimpleNamespace(row_id=i, label=i % 2, sha256=f"{i:064x}", file_type="text")
        for i in range(101, 131)
    ]

    def corpus(conn, *, id_range, scores):
        assert conn and id_range == (100, 130) and scores == "none"
        return iter(rows)

    monkeypatch.setattr(data, "_corpus", corpus)
    settings = dict(db="unused", after_id=100, through_id=130, benign=7, malware=4, seed=42)
    a, b = tmp_path / "a.npz", tmp_path / "b.npz"
    sampling = sample(a, **settings)
    sample(b, **settings)
    assert sampling["eligible_benign"] == sampling["eligible_malware"] == 15
    with np.load(a, allow_pickle=False) as first, np.load(b, allow_pickle=False) as second:
        assert first["row_ids"].tolist() == second["row_ids"].tolist()
        assert len(np.unique(first["row_ids"])) == 11
        assert int(first["labels"].sum()) == 4
        assert len(first["sha256"]) == 11

    with pytest.raises(ValueError, match="eligible benign"):
        sample(tmp_path / "undersized.npz", **(settings | {"benign": 16}))
    assert not (tmp_path / "undersized.npz").exists()
