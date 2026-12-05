"""Favorites replay handles old history and respects explicit resource limits."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("record_replay", ROOT / "scripts/autocollie_record_replay.py")
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


@pytest.mark.parametrize("line,outcome", [
    ('level=ERROR msg="autocollie failed" error="fresh screening: broken"', 'error'),
    ('=== confirm fresh on route filetypes/ole: FAIL ===', 'confirm-failed'),
    ('SKIP-PROMOTE: refreshed favorite predicts regression', 'rejected'),
    ('=== promote fresh on route filetypes/ole: PASS ===', 'promoted'),
    ('=== promote fresh on route filetypes/ole: REJECTED ===', 'rejected'),
    ('PACKAGE-REPLAY: original_key=7a1403a65c90500e assessment=/tmp/assessment.json', 'screened'),
])
def test_single_replay_log_records_real_outcome(tmp_path, line, outcome):
    log = tmp_path / 'replay.log'
    log.write_text(line + '\nmake: error 1\n--make-args DB=local\n')
    actual, reason = replay.detect_outcome_from_logs(log, log)
    assert actual == outcome
    if outcome == 'error':
        assert 'fresh screening: broken' in reason


@pytest.mark.parametrize('target', ['autocollie-confirm', 'autocollie-promote', 'autocollie-replay', 'autocollie'])
@pytest.mark.parametrize('override,expected', [(None, None), ('WORKERS=3', 'EXP_WORKERS=3'), ('EXP_WORKERS=5', 'EXP_WORKERS=5')])
def test_make_uses_per_job_workers_unless_explicit(target, override, expected):
    env = dict(os.environ)
    for key in ('WORKERS', 'EXP_WORKERS', 'MAKEFLAGS', 'MAKEOVERRIDES'):
        env.pop(key, None)
    command = ['make', '-n', target, 'KEY=aaaaaaaaaaaaaaaa', 'ROUTES=filetypes/ole', 'MAX_CPU_THREADS=24']
    if override:
        command.append(override)
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    if expected:
        assert expected in result.stdout
    else:
        assert 'EXP_WORKERS=' not in result.stdout


def test_favorites_recipe_runs_one_snapshot_replay_per_candidate():
    text = (ROOT / 'Makefile').read_text().split('autocollie-replay-favorites: venv autocollie-build ', 1)[1].split('\nautocollie-confirm:', 1)[0]
    assert 'scripts/autocollie_run_replay_plan.py' in text
    assert '--concurrency $(ROUTE_CONCURRENCY)' in text
    assert '$(MAKE) --no-print-directory _autocollie-replay' in text
    assert '$(MAKE) --no-print-directory autocollie-confirm' not in text
    assert '$(MAKE) --no-print-directory autocollie-promote' not in text
    assert '--last-hours $(LAST_HOURS)' in text
    assert 'AUTOCOLLIE_STRICT_REPLAY=1' in text


def test_replay_plan_runs_distinct_routes_concurrently_and_records_every_candidate(tmp_path):
    plan = tmp_path / 'plan.tsv'
    plan.write_text('0000000000000001\tfiletypes/a\tfirst\n'
                    '0000000000000002\tfiletypes/a\tsecond\n'
                    '0000000000000003\tfiletypes/b\tthird\n')
    worker = tmp_path / 'replay.py'
    worker.write_text('''
import sys
import time
from pathlib import Path

key = sys.argv[-1].split('=')[1][-1]
Path('started-' + key).touch(exist_ok=False)
if key in ('1', '3'):
    other = Path('started-' + ('3' if key == '1' else '1'))
    deadline = time.monotonic() + 5
    while not other.exists() and time.monotonic() < deadline:
        time.sleep(.02)
    assert other.exists(), 'the two routes should overlap'
else:
    assert Path('finished-1').exists(), 'the first candidate in this route must finish'
Path('finished-' + key).touch()
print(f'=== promote {key}: PASS ===')
''')
    command = [sys.executable, str(ROOT / 'scripts/autocollie_run_replay_plan.py'),
               '--plan', str(plan), '--concurrency', '2', '--', sys.executable, str(worker)]
    subprocess.run(command, cwd=tmp_path, check=True)
    history = json.loads((tmp_path / 'out/autocollie/replay_history.json').read_text())['attempts']
    assert set(history) == {f'{key:016x}' for key in range(1, 4)}
    assert all(record['last_outcome'] == 'promoted' for record in history.values())


def test_recent_replay_selects_two_compatible_l25_recipes_within_route_budget(tmp_path):
    now = datetime.now(timezone.utc)
    runs = tmp_path / 'runs'
    runs.mkdir()

    def record(number, route, recall, hours=0, fp=1):
        key = f'{number:016x}'
        payload = {
            'experiment_key': key, 'route': route, 'idea': f'idea_{number}',
            'research_only': True,
            'timestamp': (now - timedelta(hours=hours, seconds=1)).isoformat(),
            'sampled_test_metrics': {
                'avg_precision': .98, 'n_malware_holdout': 300, 'n_benign_holdout': 6000,
                'level_budget_level': 25, 'level_budget_contract': 1, 'level_budget_recall': recall,
                'level_budget_fp_budget': 1, 'level_budget_fp': fp,
            },
        }
        (runs / f'{key}.json').write_text(json.dumps(payload))
        return key

    route = 'filetypes/jar'
    old = record(1, route, .99, hours=25)
    unsupported = record(2, route, .98)
    best = record(3, route, .95)
    second = record(4, route, .91)
    record(5, route, .88)
    record(6, route, .97, fp=2)
    record(7, 'filegroups/historical_jsp_frozen', .97)
    validator = tmp_path / 'validator'
    validator.write_text(f'#!/bin/sh\n[ "$4" != "{unsupported}" ] || {{ echo unsupported >&2; exit 1; }}\n')
    validator.chmod(0o755)
    command = [sys.executable, str(ROOT / 'scripts/autocollie_favorites.py'), '--runs-dir', str(runs),
               '--baselines', str(tmp_path / 'no-baseline'), '--history', str(tmp_path / 'no-history'),
               '--last-hours', '24', '--top', '2', '--replay-plan', '--replay-validator', str(validator),
               '--max-route-experiments']
    two = subprocess.run([*command, '11'], check=True, capture_output=True, text=True)
    assert [line.split('\t')[0] for line in two.stdout.splitlines()] == [best, second]
    assert unsupported in two.stderr and old not in two.stdout
    one = subprocess.run([*command, '10'], check=True, capture_output=True, text=True)
    assert [line.split('\t')[0] for line in one.stdout.splitlines()] == [best]


def test_custom_recipe_ranks_from_routed_evidence_without_native_scorecard(tmp_path):
    key = '7a1403a65c90500e'
    runs = tmp_path / 'runs'
    runs.mkdir()
    (runs / f'{key}.json').write_text(json.dumps({
        'experiment_key': key,
        'timestamp': (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
        'route': 'filetypes/npm',
        'idea': 'linked scores',
        'package_replay': 'npm-source-linked',
        'research_evaluations': [{
            'partition': 'dev', 'level_budget_level': 25, 'level_budget_contract': 1,
            'level_budget_recall': .72, 'level_budget_fp_budget': 1, 'level_budget_fp': 0,
            'n_malware_holdout': 159, 'n_benign_holdout': 359,
            'deployed_level_budget_recall': .69, 'deployed_level_budget_fp': 0,
        }],
    }))
    validator = tmp_path / 'validator'
    validator.write_text(f'#!/bin/sh\n[ "$4" = "{key}" ]\n')
    validator.chmod(0o755)
    command = [sys.executable, str(ROOT / 'scripts/autocollie_favorites.py'), '--runs-dir', str(runs),
               '--baselines', str(tmp_path / 'no-baseline'), '--history', str(tmp_path / 'no-history'),
               '--last-hours', '24', '--replay-plan', '--replay-validator', str(validator)]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    assert result.stdout.split('\t')[:2] == [key, 'filetypes/npm']
