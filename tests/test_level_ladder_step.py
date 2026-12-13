"""scripts/azoth_level_ladder.py: kept inputs, and how rungs are written into a bundle."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from collimator import ladder

_spec = importlib.util.spec_from_file_location(
    'level_ladder_step', Path(__file__).parents[1] / 'scripts/azoth_level_ladder.py'
)
step = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = step
_spec.loader.exec_module(step)


def _bundle(tmp_path, marker=False):
    levels = [{'level': lv, 'hostile': {'best': {'policy': 'p', 'thresholds': {'general': 0.99, 'filetypes/pe': t}},
                                        'budget': 1}}
              for lv, t in ((0, 0.999), (1, 0.998), (25, 0.99), (100, 0.98))]
    policies = {'routes': {'filetypes/pe': {'levels': levels}}}
    config = {'levels': [{'level': lv, 'hostile': {'thresholds': {'general': g}}}
                         for lv, g in ((0, 0.9999), (1, 0.9998), (25, 0.999), (100, 0.998))]}
    if marker:
        policies['level_ladder'] = {}
        config['level_semantics'] = 'x'
    (tmp_path / 'route_policies.json').write_text(json.dumps(policies))
    (tmp_path / 'config.json').write_text(json.dumps(config))
    return policies, config


def test_fresh_inputs_become_the_kept_base(tmp_path):
    policies, config = _bundle(tmp_path)
    got = step.load_inputs(tmp_path)
    assert got == (policies, config)
    assert json.loads((tmp_path / 'route_policies.base.json').read_text()) == policies


def test_a_rerun_starts_from_the_kept_base(tmp_path):
    policies, config = _bundle(tmp_path)
    step.load_inputs(tmp_path)
    _bundle(tmp_path, marker=True)  # our own output now sits in route_policies.json / config.json
    assert step.load_inputs(tmp_path) == (policies, config)


def test_a_new_policy_search_replaces_a_stale_base(tmp_path):
    _bundle(tmp_path)
    step.load_inputs(tmp_path)
    fresh, _ = _bundle(tmp_path)
    fresh['routes']['filetypes/pe']['levels'][0]['hostile']['best']['thresholds']['filetypes/pe'] = 0.5
    (tmp_path / 'route_policies.json').write_text(json.dumps(fresh))
    assert step.load_inputs(tmp_path)[0] == fresh


def test_laddered_files_without_a_base_are_refused(tmp_path):
    _bundle(tmp_path, marker=True)
    with pytest.raises(FileNotFoundError):
        step.load_inputs(tmp_path)


def test_rungs_write_shifted_l0_and_l25_entries(tmp_path):
    policies, config = _bundle(tmp_path)
    rungs = [ladder.Rung(0, 1, 3.0, 0, 0, 0.1, 'extrapolated'), ladder.Rung(1, 1, 2.0, 1, 0, 0.2, 'thin'),
             ladder.Rung(25, 1, 0.5, 20, 30, 0.6, 'measured'), ladder.Rung(100, 2, -0.2, 90, 80, 0.8, 'measured')]
    step.apply(policies, config, rungs)
    grid = {item['level']: item['hostile'] for item in policies['routes']['filetypes/pe']['levels']}
    assert grid[0]['best']['thresholds']['filetypes/pe'] == pytest.approx(ladder.shift(0.999, 3.0))
    assert grid[25]['best']['thresholds']['filetypes/pe'] == pytest.approx(ladder.shift(0.999, 0.5))
    assert grid[100]['best']['thresholds']['filetypes/pe'] == pytest.approx(ladder.shift(0.99, -0.2))
    assert grid[100]['target_per_100M'] == 100 and grid[100]['target_per_million'] == 1
    assert 'budget' not in grid[100]
    fallback = {item['level']: item['hostile']['thresholds']['general'] for item in config['levels']}
    assert fallback[1] == pytest.approx(ladder.shift(0.9999, 2.0))
    assert fallback[100] == pytest.approx(ladder.shift(0.999, -0.2))


def test_a_fallback_cut_past_the_models_reach_never_fires(tmp_path):
    policies, config = _bundle(tmp_path)
    rungs = [ladder.Rung(lv, 1, 6.0, 0, 0, 0.0, 'extrapolated') for lv in (0, 1, 25, 100)]
    step.apply(policies, config, rungs, upper={'general': 5.0})
    assert all(item['hostile']['thresholds']['general'] is None for item in config['levels'])


def test_level_curve_records_both_base_decisions_and_the_fallback(tmp_path):
    policies, config = _bundle(tmp_path)
    held = {'pe': ladder.HeldOut(*_synthetic_held())}
    _, curve = ladder.choose_ladder(held, {'pe': 1}, [0, 1, 25, 100], scale=7 / 8)
    block = step.level_curve(policies, config, curve)
    base = policies['routes']['filetypes/pe']['ladder_base']
    assert base['l0']['thresholds']['filetypes/pe'] == 0.999
    assert base['sweep']['thresholds']['filetypes/pe'] == 0.99  # the lowest cut at or below L25
    assert block['fallback'] == {'l0': 0.9999, 'sweep': 0.999}
    assert block['schema'] == step.CURVE_SCHEMA and block['knots'][0][0] == pytest.approx(1.0)
    assert block['l0_t'] > block['knots'][0][1]
    assert block['l0_target_per_100M'] == 0.5
    assert curve.rate(block['l0_t']) == pytest.approx(0.5)


def _synthetic_held():
    import numpy as np
    rng = np.random.default_rng(0)
    labels = np.r_[np.zeros(300_000, int), np.ones(20_000, int)]
    m0 = np.r_[rng.normal(-6, 1.6, 300_000), rng.normal(1.5, 2.0, 20_000)]
    return labels, m0, m0 + 0.7


def _rung(level, recall, rate):
    return ladder.Rung(level, 2, 0.0, rate, 0, recall, 'measured')


# The 2026-12-07 dry run (per 100M, dev recall, fitted rate).
DRY_RUN = [_rung(0, .0, 0), _rung(1000, .621, 1000), _rung(2500, .786, 2508), _rung(3000, .809, 2994),
           _rung(4000, .830, 3978), _rung(5000, .844, 4982), _rung(6000, .855, 6017)]


def test_the_default_steps_stricter_while_each_recall_point_buys_ten_percent():
    choice = step.choose_default(DRY_RUN)
    assert choice['goal_level'] == 5000
    # L5000 -> L4000 (14%/pt) and L4000 -> L3000 (12%/pt) pay; L3000 -> L2500 (7%/pt) does not.
    assert choice['level'] == 3000
    assert [(s['to'], s['pays']) for s in choice['steps']] == [(4000, True), (3000, True), (2500, False)]
    assert choice['steps'][0]['fp_cut_per_point'] > .10 > choice['steps'][2]['fp_cut_per_point']


def test_the_recall_floor_stops_steps_that_would_pay():
    choice = step.choose_default(DRY_RUN, trade=.01)
    assert choice['level'] == 2500 and 'floor' in choice['reason']  # L1000 (62.1%) is below 77%
    assert step.choose_default(DRY_RUN, floor=.82, trade=.01)['level'] == 4000


def test_overrides_and_an_unreachable_goal():
    assert step.choose_default(DRY_RUN, override=5000)['level'] == 5000
    choice = step.choose_default(DRY_RUN, goal=.95)
    assert choice['level'] == 6000 and choice['steps'] == []  # nothing reaches the goal: loosest level


def _by_filetype(**levels):
    """{level: {filetype: (recall, malware)}} from keyword args like L4000={'ruby': (.85, 1000)}."""
    return {int(k[1:]): v for k, v in levels.items()}


def test_a_step_that_collapses_a_filetype_stops_the_walk():
    # L5000 -> L4000 pays in pooled terms, but takes ruby from 85% to 10%.
    by_ft = _by_filetype(L5000={'ruby': (.85, 1000), 'pe': (.9, 50_000)},
                         L4000={'ruby': (.10, 1000), 'pe': (.89, 50_000)})
    choice = step.choose_default(DRY_RUN, by_filetype=by_ft)
    assert choice['level'] == 5000
    assert 'collapses ruby 85% -> 10%' in choice['reason']
    last = choice['steps'][-1]
    assert (last['to'], last['pays']) == (4000, False)
    assert last['collapses'][0]['filetype'] == 'ruby'
    # A collapse step is a full step record: the ladder's summary prints its rate cut (12-11 crash).
    assert {'recall_points', 'fp_cut', 'fp_cut_per_point'} <= set(last)


def test_small_filetypes_and_small_losses_do_not_stop_the_walk():
    by_ft = _by_filetype(L5000={'tiny': (1.0, 49), 'php': (.85, 700)},
                         L4000={'tiny': (0.0, 49), 'php': (.61, 700)},  # 24 points: under the bar
                         L3000={'tiny': (0.0, 49), 'php': (.60, 700)})
    assert step.choose_default(DRY_RUN, by_filetype=by_ft)['level'] == 3000


def test_collapse_bounds_are_configurable():
    by_ft = _by_filetype(L5000={'php': (.85, 700)}, L4000={'php': (.75, 700)})
    assert step.choose_default(DRY_RUN, by_filetype=by_ft)['level'] == 3000
    assert step.choose_default(DRY_RUN, by_filetype=by_ft, collapse_points=.10)['level'] == 5000


def test_filetype_recalls_read_each_rung_on_the_path():
    import numpy as np
    held = {'ruby': ladder.HeldOut(labels=np.array([1, 1, 1, 1, 0]), m0=np.array([2.0, 1.0, .5, -1.0, -3.0]),
                                   m25=np.array([2.0, 1.0, .5, -1.0, -3.0]))}
    rungs = [ladder.Rung(100, 1, 0.0, 100, 0, 0.0, 'measured', t=1.5),
             ladder.Rung(1000, 1, 0.0, 1000, 0, 0.0, 'measured', t=0.4)]
    out = step.filetype_recalls(held, rungs, a_last=0.0)
    assert out[100]['ruby'] == (.25, 4) and out[1000]['ruby'] == (.75, 4)
