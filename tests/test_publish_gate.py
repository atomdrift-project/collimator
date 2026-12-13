"""The publish gate ships a bundle whose chosen default is no worse than the deployed bundle's."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    'publish_gate', Path(__file__).parents[1] / 'scripts/check_azoth_regression.py'
)
gate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gate  # dataclasses resolve their module by name
_spec.loader.exec_module(gate)

MAL, BEN = 100_000, 1_000_000


def report(filetypes, default, benign=BEN):
    """filetypes: {name: {level: (tp, fp)}}; pooled over MAL malware and ``benign`` benign."""
    n = len(filetypes)
    return {
        'malware': MAL, 'benign': benign, 'default_level': default,
        'filetypes': {
            name: {
                'malware': MAL // n, 'benign': benign // n,
                'deployed_or_by_level': {
                    f'L{level}_hostile': {'tp': tp, 'fp': fp, 'recall': tp / (MAL // n)}
                    for level, (tp, fp) in levels.items()
                },
            }
            for name, levels in filetypes.items()
        },
    }


def run_gate(tmp_path, monkeypatch, staged, deployed, *extra):
    monkeypatch.delenv('AZOTH_ALLOW_REGRESSION', raising=False)
    for name, value in [('staged', staged), ('deployed', deployed)]:
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        if value is not None:
            (folder / 'route_policy_eval_oof.json').write_text(json.dumps(value))
    return gate.main(['--staged', str(tmp_path / 'staged'), '--deployed', str(tmp_path / 'deployed'), *extra])


# Deployed default FPR 6000: 79,000 of 100,000 caught, 60 FPs in 1M benign (6,000 per 100M).
DEPLOYED = {'pe': {500: (50_000, 5), 6000: (49_000, 40)}, 'zip': {500: (25_000, 3), 6000: (30_000, 20)}}


def staged_at(default, pe, zip_=(30_000, 20), benign=BEN):
    """A staged bundle whose default is ``default``, with pe's and zip's (tp, fp) there."""
    return report({'pe': {default: pe}, 'zip': {default: zip_}}, default, benign)


def test_a_quieter_default_with_recall_held_ships(tmp_path, monkeypatch, capsys):
    # Default moves 6000 -> 500: 60 -> 20 FPs, recall 79.00% -> 79.10%.
    assert run_gate(tmp_path, monkeypatch, staged_at(500, (49_100, 10), (30_000, 10)), report(DEPLOYED, 6000)) == 0
    out = capsys.readouterr().out
    assert 'chosen default: FPR 6,000 → FPR 500' in out
    assert 'FP/100M at default: 6,000 → 2,000 (0.33x)' in out
    assert 'PASS: FP rate at the default improved' in out


def test_more_false_positives_at_the_default_block(tmp_path, monkeypatch, capsys):
    # 60 -> 90 FPs on the same benign count; noise allows 60 + 2*sqrt(60) ~ 75.
    assert run_gate(tmp_path, monkeypatch, staged_at(500, (49_500, 60), (30_000, 30)), report(DEPLOYED, 6000)) == 1
    out = capsys.readouterr().out
    assert 'FP/100M at the default rose 6,000 → 9,000' in out
    assert 'FP rate worsened' in out


def test_fp_noise_at_the_default_is_tolerated(tmp_path, monkeypatch, capsys):
    assert run_gate(tmp_path, monkeypatch, staged_at(500, (49_000, 50), (30_000, 20)), report(DEPLOYED, 6000)) == 0
    assert 'FP rate at the default held' in capsys.readouterr().out


def test_fps_compare_as_rates_across_benign_counts(tmp_path, monkeypatch, capsys):
    # 150 FPs in 3M benign is 5,000 per 100M: fewer per file than the deployed 60 in 1M.
    staged = staged_at(500, (49_000, 100), (30_000, 50), benign=3 * BEN)
    assert run_gate(tmp_path, monkeypatch, staged, report(DEPLOYED, 6000)) == 0
    assert 'FP/100M at default: 6,000 → 5,000' in capsys.readouterr().out


def test_recall_traded_for_fewer_fps_ships_above_the_floor(tmp_path, monkeypatch, capsys):
    # 79.00% -> 78.00% (beyond noise), but 60 -> 10 FPs: an improvement above the 77% floor.
    assert run_gate(tmp_path, monkeypatch, staged_at(500, (48_000, 5), (30_000, 5)), report(DEPLOYED, 6000)) == 0
    assert 'recall traded down to 78.00% (floor 77.00%)' in capsys.readouterr().out


def test_recall_traded_below_the_floor_blocks(tmp_path, monkeypatch, capsys):
    assert run_gate(tmp_path, monkeypatch, staged_at(500, (46_900, 5), (30_000, 5)), report(DEPLOYED, 6000)) == 1
    out = capsys.readouterr().out
    assert 'recall at the default fell to 76.90%' in out and 'below the 77.00% floor' in out
    assert 'FP rate improved' in out


def test_min_recall_moves_the_floor(tmp_path, monkeypatch):
    staged = staged_at(500, (48_000, 5), (30_000, 5))
    assert run_gate(tmp_path, monkeypatch, staged, report(DEPLOYED, 6000), '--min-recall', '0.785') == 1


def test_recall_lost_without_fewer_fps_blocks(tmp_path, monkeypatch, capsys):
    # 79.00% -> 78.00% while FPs only hold (60 -> 55): no trade, so the noise bound applies.
    assert run_gate(tmp_path, monkeypatch, staged_at(500, (48_000, 35), (30_000, 20)), report(DEPLOYED, 6000)) == 1
    out = capsys.readouterr().out
    assert 'recall at the default fell 1.00pp' in out
    assert 'while the FP rate held' in out


def test_recall_noise_is_tolerated(tmp_path, monkeypatch):
    assert run_gate(tmp_path, monkeypatch, staged_at(500, (48_800, 5), (30_000, 5)), report(DEPLOYED, 6000)) == 0


def test_max_recall_loss_widens_the_allowance(tmp_path, monkeypatch):
    staged = staged_at(500, (48_000, 35), (30_000, 20))
    assert run_gate(tmp_path, monkeypatch, staged, report(DEPLOYED, 6000), '--max-recall-loss', '0.01') == 0


def test_documented_fprs_are_listed_with_their_change(tmp_path, monkeypatch, capsys):
    from collimator import ladder
    staged = report({'pe': {500: (49_000, 10), 6000: (60_000, 70)}, 'zip': {500: (30_000, 10), 6000: (30_000, 20)}}, 500)
    run_gate(tmp_path, monkeypatch, staged, report(DEPLOYED, 6000))
    out = capsys.readouterr().out
    table = out.split('documented FPRs')[1].split('\n\n')[0]
    expected = gate._documented_fprs(500)
    assert f'recall at the {len(expected)} documented FPRs' in out
    assert set(ladder.REFERENCE_FPRS) <= set(expected) and {16, 31, 63, 125, 250, 1000, 2000, 4000, 8000} <= set(expected)
    rows = [line for line in table.splitlines()[2:] if line.strip()]
    assert len(rows) == len(expected)
    assert any('500' in r and 'L5' in r and '+4.00pp' in r and 'staged default' in r for r in rows)
    assert any('6,000' in r and '+11.00pp' in r and 'deployed default' in r for r in rows)
    assert any(r.split()[0] == '10' and 'n/a' in r for r in rows)


def test_override_skips_the_gate(tmp_path, monkeypatch):
    monkeypatch.setenv('AZOTH_ALLOW_REGRESSION', '1')
    assert gate.main(['--staged', str(tmp_path), '--deployed', str(tmp_path)]) == 0


def test_no_deployed_eval_ships(tmp_path, monkeypatch):
    assert run_gate(tmp_path, monkeypatch, staged_at(500, (49_000, 5)), None) == 0


def test_missing_staged_default_rows_are_an_error(tmp_path, monkeypatch):
    staged = report({'pe': {6000: (49_000, 40)}, 'zip': {6000: (30_000, 20)}}, 500)
    assert run_gate(tmp_path, monkeypatch, staged, report(DEPLOYED, 6000)) == 2


def test_a_bundle_without_a_default_is_an_error(tmp_path, monkeypatch):
    staged = staged_at(500, (49_000, 5))
    del staged['default_level']
    assert run_gate(tmp_path, monkeypatch, staged, report(DEPLOYED, 6000)) == 2


def test_missing_staged_eval_is_an_error(tmp_path, monkeypatch):
    assert run_gate(tmp_path, monkeypatch, None, report(DEPLOYED, 6000)) == 2


def test_models_that_moved_are_listed_but_do_not_decide(tmp_path, monkeypatch, capsys):
    def with_routes(rep, aucs):
        for entry in rep['filetypes'].values():
            entry['slice_metrics'] = {'routes': {
                route: {'pr_auc': auc, 'recall_at_0fp': .5} for route, auc in aucs.items()
            }}
        return rep
    deployed = with_routes(report(DEPLOYED, 6000), {'general': .90, 'filetypes/pe': .95, 'filetypes/zip': .80})
    staged = with_routes(staged_at(500, (49_100, 10), (30_000, 10)),
                         {'general': .90, 'filetypes/pe': .97, 'filetypes/zip': .70})
    assert run_gate(tmp_path, monkeypatch, staged, deployed) == 0
    out = capsys.readouterr().out
    better, worse = out.split('models that got worse')
    assert 'filetypes/pe' in better.split('models that got better')[1]
    assert 'filetypes/zip' in worse
    assert 'general' not in out.split('models that got better')[1]  # unmoved


def test_filetype_moves_compare_the_two_defaults(tmp_path, monkeypatch, capsys):
    run_gate(tmp_path, monkeypatch, staged_at(500, (49_100, 10), (29_000, 10)), report(DEPLOYED, 6000))
    out = capsys.readouterr().out
    assert 'deployed default FPR 6,000 → staged default FPR 500' in out
    assert '+100 caught' in out and '-1,000 caught' in out


def default_gate(tmp_path, monkeypatch, ladder):
    staged = staged_at(1000, (49_100, 10), (30_000, 10))
    (tmp_path / 'staged').mkdir()
    (tmp_path / 'staged' / 'level_ladder.json').write_text(json.dumps(ladder))
    return run_gate(tmp_path, monkeypatch, staged, report(DEPLOYED, 6000))


@pytest.mark.parametrize('rate,per,expected', [(970.0, 100_000_000, 0), (600.0, 100_000_000, 1),
                                              (1400.0, 100_000_000, 1), (97.0, 10_000_000, 1)])
def test_the_default_level_estimate_must_match_its_label(tmp_path, monkeypatch, rate, per, expected):
    ladder = {'per': per, 'default_level': 1000, 'rungs': [{'level': 1000, 'rate': rate, 'basis': 'measured'}]}
    assert default_gate(tmp_path, monkeypatch, ladder) == expected


def test_filetypes_that_collapse_at_the_default_are_listed(tmp_path, monkeypatch, capsys):
    # zip's recall at the default falls from 60% to 20% (30,000 -> 10,000 of 50,000); pe holds.
    run_gate(tmp_path, monkeypatch, staged_at(500, (49_000, 5), (10_000, 5)), report(DEPLOYED, 6000))
    out = capsys.readouterr().out
    section = out.split('fell ≥ 25 points')[1].split('\n\n')[0]
    assert 'zip' in section and '60.00% →  20.00%' in section and 'pe ' not in section
