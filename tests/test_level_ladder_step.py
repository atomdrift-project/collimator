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


def _synthetic_held():
    import numpy as np
    rng = np.random.default_rng(0)
    labels = np.r_[np.zeros(300_000, int), np.ones(20_000, int)]
    m0 = np.r_[rng.normal(-6, 1.6, 300_000), rng.normal(1.5, 2.0, 20_000)]
    return labels, m0, m0 + 0.7


def _rung(level, recall, rate):
    return ladder.Rung(level, 2, 0.0, rate, 0, recall, 'measured')


def test_the_default_is_the_strictest_level_meeting_the_recall_goal():
    rungs = [_rung(0, .50, 0), _rung(100, .70, 100), _rung(500, .81, 500), _rung(1000, .84, 1000),
             _rung(2500, .88, 2500)]
    choice = step.choose_default(rungs, .84, .80)
    assert choice['level'] == 1000 and 'strictest' in choice['reason']
    # The floor is reported with how much quieter it is, never chosen on its own.
    assert choice['floor']['level'] == 500 and choice['floor']['rate_ratio'] == .5
    assert step.choose_default(rungs, .84, .80, override=500)['level'] == 500
    assert step.choose_default(rungs, .95, .80)['level'] == 2500  # nothing reaches the goal: loosest level
