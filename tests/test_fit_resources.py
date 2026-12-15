import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from collimator import fit_resources as resources


def test_unspent_reservation_accounts_for_growth_and_stale_pids(monkeypatch):
    processes = {1: ('start', 15), 2: ('reused', 20)}
    monkeypatch.setattr(resources, '_process', processes.get)
    entries = [dict(pid=1, start='start', base_anon=10, need=8),
               dict(pid=2, start='old', base_anon=10, need=100),
               dict(pid=3, start='gone', base_anon=0, need=100)]
    assert resources._unspent(entries) == 3
    assert resources._live(entries) == entries[:1]


def test_fit_reservation_releases_on_exception(tmp_path, monkeypatch):
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setattr(resources, '_available', lambda: 10)
    with pytest.raises(RuntimeError):
        with resources.fit_reservation(3):
            assert resources.reserved_headroom_gb() > 2.9
            raise RuntimeError('fit failed')
    assert json.loads((tmp_path / 'fits.json').read_text()) == []


def test_idle_fit_cannot_force_allocation_beyond_budget(tmp_path, monkeypatch):
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setenv('COLLIMATOR_FIT_WAIT_SECONDS', '.001')
    monkeypatch.setattr(resources, '_available', lambda: 1)
    with pytest.raises(MemoryError, match='needs 3.0 GiB'):
        with resources.fit_reservation(3):
            pytest.fail('oversized fit admitted')
    assert json.loads((tmp_path / 'fits.json').read_text()) == []


def test_default_wait_survives_old_deadline_then_admits(tmp_path, monkeypatch):
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.delenv('COLLIMATOR_FIT_WAIT_SECONDS', raising=False)
    monkeypatch.setenv('COLLIMATOR_FIT_STALL_SECONDS', '0')  # this test is about the soft limit alone
    clock = [0.0]
    monkeypatch.setattr(resources.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(resources.time, 'sleep', lambda _: clock.__setitem__(0, clock[0] + 1900))
    monkeypatch.setattr(resources, '_available', lambda: 1 if clock[0] < 3800 else 10)
    with resources.fit_reservation(3):
        assert clock[0] == 3800
    assert json.loads((tmp_path / 'fits.json').read_text()) == []


def test_admission_timeout_can_be_disabled_while_waiting(tmp_path, monkeypatch):
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setenv('COLLIMATOR_FIT_WAIT_SECONDS', '1')
    clock = [0.0]
    monkeypatch.setattr(resources.time, 'monotonic', lambda: clock[0])
    def tick(_):
        clock[0] += 10
        monkeypatch.setenv('COLLIMATOR_FIT_WAIT_SECONDS', '0')
    monkeypatch.setattr(resources.time, 'sleep', tick)
    monkeypatch.setattr(resources, '_available', lambda: 1 if clock[0] < 20 else 10)
    with resources.fit_reservation(3):
        assert clock[0] == 20


@pytest.mark.parametrize('value', ['-1', 'nan'])
def test_invalid_wait_policy_is_rejected(monkeypatch, value):
    monkeypatch.setenv('COLLIMATOR_FIT_WAIT_SECONDS', value)
    with pytest.raises(ValueError):
        resources.fit_wait_seconds()


def test_bounded_competitor_reserve_tracks_remaining_growth(tmp_path, monkeypatch):
    monkeypatch.delenv('COLLIMATOR_MEM_RESERVE_GB', raising=False)
    monkeypatch.setenv('COLLIMATOR_FIT_BOUNDED_CGROUPS', str(tmp_path))
    (tmp_path / 'memory.max').write_text(str(32 * 2**30))
    stat = tmp_path / 'memory.stat'
    stat.write_text(f'anon {27 * 2**30}\nshmem 0\nkernel {2**30}\nfile {10 * 2**30}\n')
    assert resources.host_reserve_gb() == 20
    stat.write_text(f'anon {31 * 2**30}\nshmem 0\nkernel {2**30}\n')
    assert resources.host_reserve_gb() == 16
    # Reclaimable page cache is not deducted from the growth allowance.
    stat.write_text(f'anon 0\nshmem 0\nkernel 0\nfile {32 * 2**30}\n')
    assert resources.host_reserve_gb() == 48
    (tmp_path / 'memory.max').write_text('max')
    assert resources.host_reserve_gb() == 48
    monkeypatch.setenv('COLLIMATOR_MEM_RESERVE_GB', '60')
    assert resources.host_reserve_gb() == 60


def test_unknown_competitor_keeps_conservative_reserve(tmp_path, monkeypatch):
    monkeypatch.delenv('COLLIMATOR_MEM_RESERVE_GB', raising=False)
    monkeypatch.setenv('COLLIMATOR_FIT_BOUNDED_CGROUPS', str(tmp_path / 'missing'))
    assert resources.host_reserve_gb() == 48


def test_run_reserve_update_admits_waiting_fit_and_env_takes_precedence(tmp_path, monkeypatch):
    monkeypatch.delenv('COLLIMATOR_MEM_RESERVE_GB', raising=False)
    monkeypatch.delenv('COLLIMATOR_MEM_CEILING_GB', raising=False)
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setenv('COLLIMATOR_FIT_BOUNDED_CGROUPS', str(tmp_path / 'missing'))
    monkeypatch.setattr(resources.memory, 'available_memory_gb', lambda **kw: 150)
    monkeypatch.setattr(resources.memory, 'cgroup_headroom_gb', lambda **kw: 140)
    assert resources._available() == 102
    policy = tmp_path / 'host-reserve-gb'
    monkeypatch.setattr(resources.time, 'sleep', lambda _: policy.write_text('2\n'))
    with resources.fit_reservation(107.4):
        assert resources.host_reserve_gb() == 2
        assert resources._available() == 140
    assert json.loads((tmp_path / 'fits.json').read_text()) == []
    monkeypatch.setenv('COLLIMATOR_MEM_RESERVE_GB', '60')
    assert resources.host_reserve_gb() == 60


@pytest.mark.parametrize('value', ['-1', 'nan', 'inf', 'invalid'])
def test_invalid_run_reserve_is_rejected(tmp_path, monkeypatch, value):
    monkeypatch.delenv('COLLIMATOR_MEM_RESERVE_GB', raising=False)
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    (tmp_path / 'host-reserve-gb').write_text(value)
    with pytest.raises(ValueError):
        resources.host_reserve_gb()


def test_adaptive_reserve_still_respects_kernel_and_cgroup_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(resources, 'host_reserve_gb', lambda: 20)
    monkeypatch.setattr(resources.memory, 'available_memory_gb', lambda **kw: 153)
    monkeypatch.setattr(resources.memory, 'cgroup_headroom_gb', lambda **kw: 150)
    monkeypatch.setenv('COLLIMATOR_MEM_CEILING_GB', '144')
    monkeypatch.setenv('COLLIMATOR_MEM_MIN_AVAILABLE_GB', '8')
    monkeypatch.setattr(resources.memory, 'cgroup_path', lambda: tmp_path)
    stat = tmp_path / 'memory.stat'
    stat.write_text(f'anon {5 * 2**30}\nkernel {2**30}\n')
    assert resources._available() == 133  # host availability minus reserve
    monkeypatch.setattr(resources.memory, 'cgroup_headroom_gb', lambda **kw: 80)
    assert resources._available() == 80
    stat.write_text(f'anon {100 * 2**30}\nkernel {2**30}\n')
    assert resources._available() == 43  # advisory ceiling remains enforced
    monkeypatch.setattr(resources.memory, 'available_memory_gb',
                        lambda **kw: 7 if kw.get('include_arc') is False else 153)
    assert resources._available() == 0  # ARC is not immediate free RAM


def test_estimate_scales_with_matrix_threads_and_cv():
    import numpy as np
    from types import SimpleNamespace
    X = np.zeros((100, 20), dtype=np.float32)
    small = resources.estimate_fit_gb(X, SimpleNamespace(n_folds=0, num_threads=8))
    assert resources.estimate_fit_gb(X, SimpleNamespace(n_folds=0, num_threads=32)) > small
    assert resources.estimate_fit_gb(X, SimpleNamespace(n_folds=5, num_threads=8)) > small
    assert resources.estimate_fit_gb(np.zeros((200, 20), dtype=np.float32),
                                     SimpleNamespace(n_folds=0, num_threads=8)) > small


def _disk_backed(tmp_path, rows=2000, columns=50):
    import numpy as np
    import scipy.sparse as sp
    X = sp.random(rows, columns, density=0.2, format='csr', dtype=np.float32, random_state=0)
    mapped = sp.csr_matrix(X.shape, dtype=np.float32)
    X.data.tofile(tmp_path / 'data')
    mapped.data = np.memmap(tmp_path / 'data', dtype=np.float32, mode='r')
    mapped.indices, mapped.indptr = X.indices, X.indptr
    return X, mapped


def test_rows_on_disk_are_budgeted_as_their_own_kind(tmp_path):
    from types import SimpleNamespace
    config = SimpleNamespace(n_folds=0, num_threads=8)
    X, mapped = _disk_backed(tmp_path)
    assert not resources.can_spill(X, config)
    assert resources.can_spill(mapped, config)
    assert not resources.can_spill(mapped, SimpleNamespace(n_folds=5, num_threads=8))
    assert resources._fit_shape(mapped, config)[::3] == ('single', 2.0)
    # Its own history: peaks of fits that hold their rows in memory say nothing about these.
    assert resources._fit_shape(mapped, config, spilled=True)[::3] == ('single-mapped', 1.4)
    assert resources.estimate_fit_gb(mapped, config, spilled=True) < resources.estimate_fit_gb(mapped, config)


def test_a_fit_spills_its_rows_only_when_they_would_not_fit(tmp_path, monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path / 'state'))
    monkeypatch.setenv('COLLIMATOR_FIT_HISTORY_FILE', str(tmp_path / 'history.jsonl'))
    config = SimpleNamespace(n_folds=0, num_threads=1)
    _, mapped = _disk_backed(tmp_path, rows=200_000, columns=500)
    in_memory = resources.estimate_fit_gb(mapped, config)
    on_disk = resources.estimate_fit_gb(mapped, config, spilled=True)
    seen = []

    @resources.budgeted_fit
    def fit(X, y, config):
        seen.append(resources.rows_on_disk())

    monkeypatch.setattr(resources, '_available', lambda: in_memory + 1)
    fit(mapped, np.zeros(mapped.shape[0]), config)
    monkeypatch.setattr(resources, '_available', lambda: (in_memory + on_disk) / 2)
    fit(mapped, np.zeros(mapped.shape[0]), config)
    assert seen == [False, True]
    assert not resources.rows_on_disk()  # only for the fit's own block
    kinds = [json.loads(line)['kind'] for line in (tmp_path / 'history.jsonl').read_text().splitlines()]
    assert kinds == ['single', 'single-mapped']
    # Without a coordinated run nothing is measured, and rows stay in memory.
    monkeypatch.delenv('COLLIMATOR_FIT_RESOURCE_DIR')
    fit(mapped, np.zeros(mapped.shape[0]), config)
    assert seen[-1] is False


def _history(path, *records):
    path.write_text(''.join(json.dumps(dict(kind='cv', histogram_gb=1.0, estimate_gb=0, time=0) | r) + '\n'
                            for r in records))


def test_measured_peaks_tighten_the_multiplier(tmp_path, monkeypatch):
    path = tmp_path / 'fit-history.jsonl'
    monkeypatch.setenv('COLLIMATOR_FIT_HISTORY_FILE', str(path))
    assert resources.learned_multiplier('cv', 3.5) == 3.5  # no history yet
    # Peaks 1.0/1.2/1.1 GiB per matrix GiB beyond the histogram; the largest, plus margin.
    _history(path, dict(matrix_gb=10, peak_gb=11), dict(matrix_gb=10, peak_gb=13),
             dict(matrix_gb=20, peak_gb=23))
    assert resources.learned_multiplier('cv', 3.5) == pytest.approx(1.2 * 1.25)
    assert resources.learned_multiplier('single', 2.5) == 2.5  # other kinds keep the default


def test_history_never_loosens_or_trusts_too_little(tmp_path, monkeypatch):
    path = tmp_path / 'fit-history.jsonl'
    monkeypatch.setenv('COLLIMATOR_FIT_HISTORY_FILE', str(path))
    # Two measured fits are not enough, and tiny matrices do not count.
    _history(path, dict(matrix_gb=10, peak_gb=11), dict(matrix_gb=10, peak_gb=11),
             dict(matrix_gb=0.1, peak_gb=1.1), dict(matrix_gb=0.1, peak_gb=1.1))
    assert resources.learned_multiplier('cv', 3.5) == 3.5
    # A fit that needed more than the default never raises the estimate above it.
    _history(path, *[dict(matrix_gb=10, peak_gb=60)] * 3)
    assert resources.learned_multiplier('cv', 3.5) == 3.5
    # A history of near-zero peaks still leaves the floor.
    _history(path, *[dict(matrix_gb=10, peak_gb=1)] * 3)
    assert resources.learned_multiplier('cv', 3.5) == 1.0
    path.write_text('not json\n{"kind": "cv"}\n')
    assert resources.learned_multiplier('cv', 3.5) == 3.5


def test_history_is_off_when_disabled_and_for_ad_hoc_fits(monkeypatch):
    monkeypatch.setenv('COLLIMATOR_FIT_HISTORY_FILE', '')
    assert resources._history_path() is None
    monkeypatch.delenv('COLLIMATOR_FIT_HISTORY_FILE')
    monkeypatch.delenv('COLLIMATOR_FIT_RESOURCE_DIR', raising=False)
    assert resources._history_path() is None
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', '/nonexistent')
    assert resources._history_path().name == 'fit-history.jsonl'


@pytest.mark.skipif(not Path('/proc/self/status').exists(), reason='peaks are measured through /proc')
def test_a_finished_fit_records_its_measured_peak(tmp_path, monkeypatch):
    import mmap
    import time
    import numpy as np
    from types import SimpleNamespace
    path = tmp_path / 'fit-history.jsonl'
    monkeypatch.setenv('COLLIMATOR_FIT_HISTORY_FILE', str(path))
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path / 'state'))
    monkeypatch.setattr(resources, '_available', lambda: 100)
    monkeypatch.setattr(resources, '_PEAK_SAMPLE_SECONDS', 0.01)
    matrix = tmp_path / 'matrix'
    matrix.write_bytes(bytes(256 * 2**20))

    @resources.budgeted_fit
    def fit(X, y, config):
        workspace = np.ones(64 * 2**20 // 8)  # 64 MiB, touched
        # A mapped file four times that size is page cache, not memory the fit needs.
        with matrix.open('rb') as source, mmap.mmap(source.fileno(), 0, prot=mmap.PROT_READ) as mapped:
            read = sum(mapped[i] for i in range(0, len(mapped), 4096))
            time.sleep(0.2)
        return float(workspace.sum()) + read

    fit(np.zeros((100, 20), dtype=np.float32), np.zeros(100), SimpleNamespace(n_folds=5, num_threads=1))
    record = json.loads(path.read_text())
    # Kernel RSS counters are batched per CPU, so small peaks read a little low.
    assert record['kind'] == 'cv' and 0.03 <= record['peak_gb'] < 0.15
    assert record['estimate_gb'] > record['peak_gb']

    @resources.budgeted_fit
    def failing(X, y, config):
        raise RuntimeError('boom')

    with pytest.raises(RuntimeError):
        failing(np.zeros((100, 20), dtype=np.float32), np.zeros(100), SimpleNamespace(n_folds=5, num_threads=1))
    assert len(path.read_text().splitlines()) == 1  # a failed fit teaches nothing


@pytest.mark.skipif(not Path('/proc/self/stat').exists(), reason='fit reservations identify processes through /proc')
def test_parallel_fit_admission_is_atomic_and_recovers_killed_owner(tmp_path):
    script = '''
import sys,time
from pathlib import Path
from collimator import fit_resources as r
r._available=lambda: 3.0
with r.fit_reservation(2):
    Path(sys.argv[1]).write_text('admitted')
    while True: time.sleep(.1)
'''
    env = dict(os.environ, COLLIMATOR_FIT_RESOURCE_DIR=str(tmp_path / 'state'),
               COLLIMATOR_FIT_POLL_SECONDS='.1', COLLIMATOR_FIT_WAIT_SECONDS='10')
    procs = []
    def wait_file(path):
        until = time.monotonic() + 10
        while not path.exists() and time.monotonic() < until:
            time.sleep(.05)
        assert path.exists()
    try:
        first = subprocess.Popen([sys.executable, '-c', script, str(tmp_path / 'one')], env=env)
        procs.append(first)
        wait_file(tmp_path / 'one')
        second = subprocess.Popen([sys.executable, '-c', script, str(tmp_path / 'two')], env=env)
        procs.append(second)
        time.sleep(.5)
        assert not (tmp_path / 'two').exists()
        first.kill(); first.wait(timeout=5)
        wait_file(tmp_path / 'two')
    finally:
        for process in procs:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


def test_cleanup_returns_unused_native_pages_without_touching_live_buffers():
    # Pin heap segments with live tiny buffers, leaving freed large blocks
    # between them. Unlike an RSS mock this exercises real allocator retention.
    script = '''
import ctypes,json
from collimator import fit_resources as r
libc=ctypes.CDLL(None)
if not hasattr(libc, 'malloc_trim'):
    raise SystemExit(77)
libc.malloc.argtypes=[ctypes.c_size_t]
libc.malloc.restype=ctypes.c_void_p
libc.free.argtypes=[ctypes.c_void_p]
blocks=[]; keep=[]
for i in range(2048):
    block=libc.malloc(65536); live=libc.malloc(32)
    assert block and live
    ctypes.memset(block, 7, 65536); ctypes.memset(live, 19, 32)
    blocks.append(block); keep.append(live)
for block in blocks: libc.free(block)
released=r.release_unused_memory('test')
assert all(ctypes.string_at(p, 32) == bytes([19])*32 for p in keep)
for p in keep: libc.free(p)
print(json.dumps({'released_gib':released}))
'''
    result = subprocess.run([sys.executable, '-c', script], text=True,
                            capture_output=True, timeout=30)
    if result.returncode == 77:
        pytest.skip('glibc malloc_trim unavailable')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['released_gib'] > .05


def test_fit_cleanup_preserves_returned_arrays_and_releases_reservation(tmp_path, monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setattr(resources, '_available', lambda: 100)
    @resources.budgeted_fit
    def fit(X, y, config):
        return X * 2, y.copy()
    X = np.arange(2000, dtype=np.float32).reshape(100, 20)
    y = np.arange(100)
    matrix, labels = fit(X, y, SimpleNamespace(n_folds=0, num_threads=1))
    np.testing.assert_array_equal(matrix, X * 2)
    np.testing.assert_array_equal(labels, y)
    assert json.loads((tmp_path / 'fits.json').read_text()) == []


def _stalled(tmp_path, monkeypatch, *, hard, soft=1):
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.delenv('COLLIMATOR_FIT_WAIT_SECONDS', raising=False)
    monkeypatch.setenv('COLLIMATOR_FIT_STALL_SECONDS', '900')
    clock = [0.0]
    monkeypatch.setattr(resources.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(resources.time, 'sleep', lambda _: clock.__setitem__(0, clock[0] + 300))
    monkeypatch.setattr(resources, '_available', lambda: soft)
    monkeypatch.setattr(resources, '_hard_headroom', lambda: hard)
    monkeypatch.setattr(resources, '_diagnosis', lambda: 'diagnosis')
    return clock


def test_stalled_fit_with_nothing_in_flight_is_admitted_on_hard_headroom(tmp_path, monkeypatch):
    clock = _stalled(tmp_path, monkeypatch, hard=20)
    with resources.fit_reservation(3):
        # The soft limit never recovers; admission waits out the stall window only.
        assert 900 <= clock[0] < 1500
    assert json.loads((tmp_path / 'fits.json').read_text()) == []


def test_stall_escape_respects_hard_headroom(tmp_path, monkeypatch):
    _stalled(tmp_path, monkeypatch, hard=2)
    monkeypatch.setenv('COLLIMATOR_FIT_WAIT_SECONDS', '4000')
    with pytest.raises(MemoryError):
        with resources.fit_reservation(3):
            pytest.fail('admitted without hard headroom')


def test_stall_escape_never_fires_while_another_fit_is_in_flight(tmp_path, monkeypatch):
    clock = _stalled(tmp_path, monkeypatch, hard=100)
    monkeypatch.setenv('COLLIMATOR_FIT_WAIT_SECONDS', '4000')
    monkeypatch.setattr(resources, '_process', lambda pid: ('start', 1.0))
    (tmp_path / 'fits.json').write_text(json.dumps(
        [dict(token='other', pid=os.getpid(), start='start', base_anon=0, need=1)]))
    with pytest.raises(MemoryError):
        with resources.fit_reservation(3):
            pytest.fail('stall escape ignored a fit in flight')
    assert clock[0] >= 4000


def test_stall_escape_can_be_disabled(tmp_path, monkeypatch):
    _stalled(tmp_path, monkeypatch, hard=100)
    monkeypatch.setenv('COLLIMATOR_FIT_STALL_SECONDS', '0')
    monkeypatch.setenv('COLLIMATOR_FIT_WAIT_SECONDS', '4000')
    with pytest.raises(MemoryError):
        with resources.fit_reservation(3):
            pytest.fail('stall escape ran while disabled')


def test_ordinary_admission_never_consults_the_hard_limit(tmp_path, monkeypatch):
    monkeypatch.setenv('COLLIMATOR_FIT_RESOURCE_DIR', str(tmp_path))
    monkeypatch.setattr(resources, '_available', lambda: 10)
    monkeypatch.setattr(resources, '_hard_headroom', lambda: pytest.fail('consulted'))
    with resources.fit_reservation(3):
        pass


def test_terms_name_the_binding_limit(monkeypatch):
    monkeypatch.setenv('COLLIMATOR_MEM_RESERVE_GB', '2')
    monkeypatch.setenv('COLLIMATOR_MEM_CEILING_GB', '144')
    monkeypatch.setattr(resources.memory, 'available_memory_gb', lambda **kw: 100)
    monkeypatch.setattr(resources.memory, 'cgroup_headroom_gb', lambda **kw: 60)
    monkeypatch.setattr(resources.memory, 'cgroup_path', lambda: None)
    assert resources._terms() == {'host': 98, 'cgroup': 60}
    assert resources._available() == 60
    monkeypatch.setattr(resources.memory, 'available_memory_gb', lambda include_arc=True: 100 if include_arc else 4)
    assert resources._terms() == {'kernel-floor': 0.0}


def test_hard_headroom_ignores_the_soft_ceiling_and_keeps_a_margin(monkeypatch):
    monkeypatch.setenv('COLLIMATOR_MEM_RESERVE_GB', '2')
    monkeypatch.setenv('COLLIMATOR_FIT_STALL_MARGIN_GB', '8')
    monkeypatch.setattr(resources.memory, 'available_memory_gb', lambda **kw: 80)
    seen = {}
    monkeypatch.setattr(resources.memory, 'cgroup_headroom_gb',
                        lambda **kw: seen.update(kw) or 24)
    assert resources._hard_headroom() == 16
    assert seen == {'hard': True}
    monkeypatch.setattr(resources.memory, 'cgroup_headroom_gb', lambda **kw: 5)
    assert resources._hard_headroom() == 0


def test_cgroup_hard_headroom_counts_active_clean_cache_and_only_max(tmp_path, monkeypatch):
    group = tmp_path / 'sys' / 'app'
    group.mkdir(parents=True)
    gib = 2**30
    (group / 'memory.current').write_text(str(100 * gib))
    (group / 'memory.high').write_text(str(110 * gib))
    (group / 'memory.max').write_text(str(120 * gib))
    (group / 'memory.stat').write_text(
        f'inactive_file {10 * gib}\nactive_file {30 * gib}\nfile_dirty {4 * gib}\nfile_writeback 0\n')
    monkeypatch.setattr(resources.memory, 'cgroup_path', lambda: group)
    monkeypatch.setattr(resources.memory, 'Path', lambda value: tmp_path / 'sys' if value == '/sys/fs/cgroup' else Path(value))
    soft = resources.memory.cgroup_headroom_gb(reclaim_file=True)
    hard = resources.memory.cgroup_headroom_gb(hard=True)
    assert soft == pytest.approx(110 - (100 - 6))   # high; only inactive clean cache
    assert hard == pytest.approx(120 - (100 - 36))  # max; active clean cache too


def test_holders_find_this_process_in_its_own_cgroup(monkeypatch):
    own = Path('/proc/self/cgroup').read_text().strip()
    if not own.startswith('0::/') or own == '0::/':
        pytest.skip('not in a nested cgroup v2')
    monkeypatch.setattr(resources.memory, 'cgroup_path', lambda: Path('/sys/fs/cgroup') / own[4:])
    text = resources._holders(50)
    assert f'pid {os.getpid()} ' in text
    monkeypatch.setattr(resources.memory, 'cgroup_path', lambda: Path('/sys/fs/cgroup/no.such.slice'))
    assert resources._holders() .startswith('0 GiB anon in 0 processes')


def test_histogram_workspace_follows_the_values_a_wide_vocabulary_takes():
    """12-15: archives' 922K 0/1 path and word features were budgeted 256 bins each (113 GiB of
    histograms, so 250 GiB for a fit that needs a third of that), and no memory ceiling admitted it."""
    import numpy as np
    import scipy.sparse as sp

    rng = np.random.default_rng(1)
    rows, features = 4000, 200_000
    n = 1_600_000
    binary = sp.csr_matrix((np.ones(n, dtype=np.float32), (rng.integers(0, rows, n), rng.integers(0, features, n))),
                           shape=(rows, features))
    binary.data[:] = 1.0
    bound = features * 256 * 16 * 32 / 2**30
    assert resources._histogram_gb(binary, 32, 128) < bound / 10
    # Continuous features really do take every bin: nothing is saved there.
    continuous = sp.csr_matrix(rng.random((4000, 60)).astype(np.float32))
    assert resources._histogram_gb(continuous, 8, 31) == pytest.approx(60 * 256 * 16 * 8 / 2**30)
    # A dense array has no sparse structure to read: the bound.
    assert resources._histogram_gb(np.ones((10, 5), dtype=np.float32), 4, 31) == pytest.approx(5 * 256 * 16 * 4 / 2**30)
