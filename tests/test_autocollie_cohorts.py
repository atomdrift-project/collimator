"""Route cohorts: built from a bundle's score table and held-out margins, read back by experiments."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

from collimator import cohort, data, experiment, ladder

_SPEC = importlib.util.spec_from_file_location(
    "autocollie_cohorts", Path(__file__).resolve().parents[1] / "scripts" / "autocollie_cohorts.py")
cohorts = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cohorts)

DEV = data.TEST_BUCKET_MAX  # a dev sha bucket


def _held(seed, benign, malware):
    rng = np.random.default_rng(seed)
    labels = np.r_[np.zeros(benign, int), np.ones(malware, int)]
    m0 = np.r_[rng.normal(-6, 1.6, benign), rng.normal(1.5, 2.0, malware)]
    return ladder.HeldOut(labels, m0, m0 + 0.7, np.arange(labels.size))


def _bundle(tmp_path):
    """A two-filetype bundle: config with a fitted curve and grid, a score table, held-out margins."""
    held = {"ruby": _held(0, 200_000, 2000), "php": _held(1, 100_000, 800)}
    curve = ladder.fit_curve(held, {"ruby": 2.0, "php": 1.0}, scale=1.0)
    root = tmp_path / "azoth"
    root.mkdir()
    config = {"level_semantics": "population_rate_per_100M_v1", "default_severity_level": 1500,
              "levels": [{"level": lv} for lv in (0, 500, 1000, 1250, 1500, 2000)],
              "score_table_hash": "abc",
              "level_curve": {"a_last": 0.0, "a_max": ladder.A_MAX, "l0_t": curve.l0_t,
                              "knots": [list(k) for k in curve.knots()]}}
    (root / "config.json").write_text(json.dumps(config))
    rows, fts, labels, logit = [], [], [], []
    for ft, h in held.items():
        rows.append(h.row_ids + (0 if ft == "ruby" else 1_000_000))
        fts += [ft] * h.labels.size
        labels.append(h.labels)
        logit.append(h.m0)
    rows, labels, logit = np.concatenate(rows), np.concatenate(labels), np.concatenate(logit)
    ruby = np.array(fts) == "ruby"
    np.savez(root / "score_table.npz", row_ids=rows, labels=labels, file_types=np.array(fts),
             sha_bucket=np.full(rows.size, DEV), route_names=np.array(["general", "filetypes/ruby"]),
             logits=np.vstack([logit, np.where(ruby, logit, np.nan)]).astype(np.float32))
    npz = {}
    for ft, h in held.items():
        for name in ("labels", "m0", "m25", "row_ids"):
            npz[f"{name}/{ft}"] = getattr(h, name)
    np.savez(tmp_path / "held_out.npz", **npz)
    return root, held


def test_cohorts_carry_the_shipped_decisions_allowances_and_reweight_samples(tmp_path):
    root, held = _bundle(tmp_path)
    out = tmp_path / "cohorts"
    written = cohorts.build(root, tmp_path / "held_out.npz", out, top_min=500, sample=5000)
    assert {m["route"] for m in written} == {"general", "filetypes/ruby"}
    ruby = cohort.load(out, "filetypes/ruby")
    meta = ruby["meta"]
    grid = (1500, 1250, 1000, 500, 0)
    flagged = cohorts.flagged_rates(held, json.loads((root / "config.json").read_text())["level_curve"], grid)["ruby"]
    # The target is the first stricter grid level where the route spends fewer false positives.
    inc, target = meta["levels"]
    assert inc == 1500 and target < inc
    between = [k for level, k in zip(grid, flagged) if target < level < inc]
    assert all(k == flagged[0] for k in between)
    assert flagged[grid.index(target)] < flagged[0] or (flagged[0] == 0 and target == 1250)
    assert meta["rates"] == pytest.approx([flagged[0] / 200_000, flagged[grid.index(target)] / 200_000])
    assert meta["flagged"] == [flagged[0], flagged[grid.index(target)]]
    caught = cohorts.malware_caught(held, json.loads((root / "config.json").read_text())["level_curve"], grid)["ruby"]
    assert meta["dev_malware_measured"] == caught[-1] == 2000
    assert meta["malware_missed_at_target"] == 2000 - caught[grid.index(target)]
    assert all(a >= b for a, b in zip(caught, caught[1:-1]))       # stricter levels catch no more
    # Every malware file; the benign weights add back up to the route's benign count.
    y, w = ruby["labels"], ruby["weights"]
    assert (y == 1).sum() == 2000 and w[y == 1].sum() == pytest.approx(2000)
    assert w[y == 0].sum() == pytest.approx(200_000)
    # The hardest benign files are all kept at weight one.
    top = np.sort(held["ruby"].m0[held["ruby"].labels == 0])[::-1][:500]
    assert np.isin(top.astype(np.float32), ruby["baseline"][(y == 0) & (w == 1)]).all()
    # The general route spans both filetypes.
    assert cohort.load(out, "general")["meta"]["dev_benign_measured"] == 300_000
    assert cohort.load(out, "filetypes/php") is None


def test_a_route_that_spends_the_same_at_the_next_level_is_judged_where_it_first_spends_less(tmp_path, monkeypatch):
    root, _ = _bundle(tmp_path)
    # ruby flags 3 at 1500 and 1250, 2 at 1000; php flags none anywhere.
    spends = {"ruby": (3, 3, 2, 1, 0, 200_000), "php": (0, 0, 0, 0, 0, 100_000)}
    monkeypatch.setattr(cohorts, "flagged_rates", lambda held, curve, grid: (
        assert_grid(grid) or spends))
    monkeypatch.setattr(cohorts, "malware_caught", lambda held, curve, grid: {
        "ruby": (90, 80, 70, 60, 50, 100), "php": (40, 30, 20, 10, 0, 50)})
    out = tmp_path / "cohorts"
    cohorts.build(root, tmp_path / "held_out.npz", out, top_min=500, sample=2000)
    ruby = cohort.load(out, "filetypes/ruby")["meta"]
    assert ruby["levels"] == [1500, 1000] and ruby["flagged"] == [3, 2]
    assert ruby["rates"] == pytest.approx([3 / 200_000, 2 / 200_000])
    assert ruby["malware_missed_at_target"] == 100 - 70            # missed at L1000
    general = cohort.load(out, "general")["meta"]                  # both filetypes: 3,3,2,... summed
    assert general["levels"] == [1500, 1000] and general["flagged"] == [3, 2]
    spends["ruby"] = (0, 0, 0, 0, 0, 200_000)                       # nothing spent: the next grid level
    cohorts.build(root, tmp_path / "held_out.npz", out, top_min=500, sample=2000)
    assert cohort.load(out, "filetypes/ruby")["meta"]["levels"] == [1500, 1250]


def assert_grid(grid):
    assert grid == (1500, 1250, 1000, 500, 0)


def test_rebuilding_replaces_the_whole_directory(tmp_path):
    root, _ = _bundle(tmp_path)
    out = tmp_path / "cohorts"
    (out / "filetypes").mkdir(parents=True)
    (out / "filetypes" / "stale.npz").write_bytes(b"x")
    cohorts.build(root, tmp_path / "held_out.npz", out, top_min=500, sample=2000)
    assert not (out / "filetypes" / "stale.npz").exists()
    assert json.loads((out / "index.json").read_text())["levels"] == [1500, 1250]   # the grid's next level


def test_the_experiment_reads_its_cohort_and_compares_with_the_build(tmp_path, monkeypatch):
    root, _ = _bundle(tmp_path)
    out = tmp_path / "cohorts"
    cohorts.build(root, tmp_path / "held_out.npz", out, top_min=500, sample=2000)
    monkeypatch.setenv(cohort.ENV, str(out))
    c = cohort.for_route("filetypes/ruby")
    assert c is not None and cohort.identity(c) == cohort.identity(cohort.for_route("filetypes/ruby"))
    monkeypatch.setenv(cohort.ENV, "none")
    assert cohort.for_route("filetypes/ruby") is None
    # A candidate that ranks malware higher than the build, on the cohort rows less one dropped row.
    rows, labels = c["row_ids"][1:], c["labels"][1:].astype(int)
    better = c["baseline"][1:].astype(float) + 3.0 * labels
    cmp = experiment._cohort_comparison(c, rows, labels, better, "rev", "filetypes/ruby")
    op = cmp["candidate_operating_objective"]
    assert (op["incumbent_fpr"], op["target_fpr"], op["source"], op["resolved"]) == (1500, 1250, "cohort", True)
    deployed = cmp["deployed_on_same_data"]
    assert deployed["held_out"] is True and deployed["evaluation_revision"] == "rev"
    assert deployed["cohort_rows_missing"] == 1
    paired = deployed["paired_tail_band"]["operating_objective"]
    assert paired["incumbent_fpr"] == 1500 and paired["target"]["lo95"] > 0
    assert paired["target"]["delta"] == pytest.approx(op["target_recall"] - deployed["baseline_target_recall"])


def test_a_cohort_replaces_the_dev_sample(monkeypatch):
    class Row:
        def __init__(self, row_id, label, partition):
            self.row_id, self.label, self.partition = row_id, label, partition
            self.score, self.canonical_sha256, self.file_type = 9, f"{row_id:064x}", "ruby"

    rows = [Row(i, i % 2, "dev" if i < 100 else "train") for i in range(200)]
    monkeypatch.setattr(experiment.data, "stream_corpus", lambda *a, **k: iter(rows))
    corpus = experiment.sample_partitioned_reports("db", train_samples=0, max_test_samples=10,
                                                   eval_row_ids=frozenset({3, 4, 50, 150}))
    assert sorted(s.row_id for s in corpus.test_samples) == [3, 4, 50]  # 150 is a train row
    assert len(corpus.train_samples) == 100
