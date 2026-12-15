"""Coordinate future fit allocations across processes in a nightly run.

Reservations cover additional anonymous memory, not input matrices already
resident. Unspent reservations also reduce fetch-worker admission. A file lock
makes simultaneous admissions atomic; PID start times reject stale leases.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import fcntl
import gc
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
import uuid

import numpy as np

from . import memory

log = logging.getLogger(__name__)


def release_unused_memory(reason='fit boundary'):
    """Return unused allocator pages; never count them as hypothetical credit.

    glibc can retain large freed native workspaces between seeds. Only memory
    actually released contributes to the next admission's measured headroom.
    Live matrices, fitted models and predictions keep their references.
    """
    import ctypes

    before = _process(os.getpid())
    started = time.monotonic()
    gc.collect()
    try:
        trim = ctypes.CDLL(None).malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
    except (AttributeError, OSError):
        # Other C libraries need not expose glibc's optional allocator API.
        pass
    after = _process(os.getpid())
    released = max(0.0, before[1] - after[1]) if before and after else 0.0
    log.info('memory cleanup (%s): released %.2f GiB anonymous; now %s GiB; %.2fs',
             reason, released, f'{after[1]:.2f}' if after else 'unknown',
             time.monotonic() - started)
    return released


def _process(pid):
    try:
        root = Path('/proc') / str(pid)
        # comm may contain spaces and parentheses.
        fields = (root / 'stat').read_text().rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return None
        anon = next(int(line.split()[1]) for line in (root / 'status').read_text().splitlines()
                    if line.startswith('RssAnon:'))
        return fields[19], anon / 2**20
    except (OSError, ValueError, StopIteration, IndexError):
        return None


def _live(entries):
    result = []
    for entry in entries:
        process = _process(entry['pid'])
        if process is not None and process[0] == entry['start']:
            result.append(entry)
    return result


def _unspent(entries):
    total = 0.0
    for entry in entries:
        process = _process(entry['pid'])
        if process is not None and process[0] == entry['start']:
            consumed = max(0, process[1] - entry['base_anon'])
            total += max(0, entry['need'] - consumed)
    return total


@contextmanager
def _locked(directory):
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    with (path / 'fit.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = path / 'fits.json'
        entries = _live(json.loads(state.read_text())) if state.exists() else []
        yield entries
        temporary = path / 'fits.json.tmp'
        temporary.write_text(json.dumps(entries))
        os.replace(temporary, state)


def reserved_headroom_gb():
    directory = os.getenv('COLLIMATOR_FIT_RESOURCE_DIR')
    if not directory:
        return 0.0
    with _locked(directory) as entries:
        return _unspent(entries)


# Extraction pools of concurrent chains used to split free memory by a fixed
# share count, even when the sibling was fitting (its need is already a fit
# reservation) or idle. Each pool instead records what it may still grow by,
# and every pool plans on real free memory less the others' recorded growth.
# A pool rewrites its entry at each budget recheck, so one that has not for
# this long has finished or died.
_EXTRACTION_STALE_SECONDS = 30.0


class _ExtractionLedger:
    def __init__(self, others_gb):
        self.others_gb = others_gb
        self.commitment = None

    def commit(self, gb):
        self.commitment = max(0.0, float(gb))


def release_extraction():
    """Drop this process's bookings; called when its worker pool closes."""
    directory = os.getenv('COLLIMATOR_FIT_RESOURCE_DIR')
    if not directory:
        return
    try:
        path = Path(directory)
        with (path / 'fit.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = path / 'extraction.json'
            entries = json.loads(state.read_text())
            kept = {name: entry for name, entry in entries.items() if entry.get('pid') != os.getpid()}
            if len(kept) != len(entries):
                temporary = path / f'extraction.json.tmp.{os.getpid()}'
                temporary.write_text(json.dumps(kept))
                os.replace(temporary, state)
    except (OSError, ValueError):
        pass


@contextmanager
def extraction_ledger(key):
    """Other pools' outstanding growth, and a place to record this pool's.

    Yields None when no resource directory coordinates the run. The run's lock
    is held for the whole block, so two pools cannot both plan on the same free
    memory. Measure headroom before entering: reserved_headroom_gb takes the
    same lock.
    """
    directory = os.getenv('COLLIMATOR_FIT_RESOURCE_DIR')
    me = _process(os.getpid())
    if not directory or not key or me is None:
        yield None
        return
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    with (path / 'fit.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = path / 'extraction.json'
        try:
            entries = json.loads(state.read_text())
        except (FileNotFoundError, ValueError):
            entries = {}
        now = time.time()
        live = {}
        for name, entry in entries.items():
            process = _process(entry.get('pid', -1))
            if (process is not None and process[0] == entry.get('start')
                    and now - entry.get('at', 0) < _EXTRACTION_STALE_SECONDS):
                live[name] = entry
        mine = f'{os.getpid()}:{key}'
        ledger = _ExtractionLedger(sum(e['gb'] for name, e in live.items() if name != mine))
        try:
            yield ledger
        finally:
            if ledger.commitment is not None:
                live[mine] = dict(pid=os.getpid(), start=me[0], gb=ledger.commitment, at=now)
            temporary = path / f'extraction.json.tmp.{os.getpid()}'
            temporary.write_text(json.dumps(live))
            os.replace(temporary, state)


def host_reserve_gb():
    """Reserve for other host work plus bounded competitors' remaining growth.

    Coordinated pipelines also recognize the host's bounded build runner, so
    later children of an already-running pipeline pick up the policy. Count
    non-reclaimable usage against the hard limit, not
    their page cache. A 16 GiB floor remains for unrelated host allocations.
    An explicit host reserve always wins. A run can also set host-reserve-gb
    in its resource directory, including for children of an existing pipeline.
    """
    value = os.getenv('COLLIMATOR_MEM_RESERVE_GB')
    if not value and (directory := os.getenv('COLLIMATOR_FIT_RESOURCE_DIR')):
        try:
            value = (Path(directory) / 'host-reserve-gb').read_text().strip()
        except FileNotFoundError:
            pass
    if value is not None and value != '':
        reserve = float(value)
        if not math.isfinite(reserve) or reserve < 0:
            raise ValueError('host memory reserve must be finite and nonnegative')
        return reserve
    default = ('/sys/fs/cgroup/system.slice/actions.runner.werewolf-linux.linux-amd64.service'
               if os.getenv('COLLIMATOR_FIT_RESOURCE_DIR') else '')
    competitors = os.getenv('COLLIMATOR_FIT_BOUNDED_CGROUPS', default)
    if not competitors:
        return 48.0
    growth = 0.0
    try:
        for name in set(competitors.split(os.pathsep)):
            path = Path(name)
            limit = int((path / 'memory.max').read_text())
            stat = dict(line.split() for line in (path / 'memory.stat').read_text().splitlines())
            resident = sum(int(stat[key]) for key in ('anon', 'shmem', 'kernel'))
            growth += max(0, limit - resident) / 2**30
    except (OSError, ValueError, KeyError):
        return 48.0
    return min(48.0, 16.0 + growth)


def fit_wait_seconds():
    """No deadline for contention by default; explicit finite limits are opt-in."""
    value = float(os.getenv('COLLIMATOR_FIT_WAIT_SECONDS', '0'))
    if math.isnan(value) or value < 0:
        raise ValueError('COLLIMATOR_FIT_WAIT_SECONDS must be nonnegative')
    return value if value > 0 else math.inf


def _terms():
    """Each limit on admission, by name. The smallest one binds."""
    available = memory.available_memory_gb()
    kernel = memory.available_memory_gb(include_arc=False)
    if available is None or kernel is None:
        raise RuntimeError('cannot measure memory for fit admission')
    if kernel < float(os.getenv('COLLIMATOR_MEM_MIN_AVAILABLE_GB', '8')):
        return {'kernel-floor': 0.0}
    terms = {'host': max(0, available - host_reserve_gb())}
    limit = memory.cgroup_headroom_gb(reclaim_file=True)
    if limit is not None:
        terms['cgroup'] = limit
    if ceiling := os.getenv('COLLIMATOR_MEM_CEILING_GB'):
        group = memory.cgroup_path()
        if group is not None:
            stat = dict(line.split() for line in (group / 'memory.stat').read_text().splitlines())
            resident = (int(stat.get('anon', 0)) + int(stat.get('kernel', 0))) / 2**30
            terms['ceiling'] = max(0, float(ceiling) - resident)
    return terms


def _available():
    return min(_terms().values())


def stall_seconds():
    """How long a fit may wait with no fit in flight before the hard check applies."""
    value = float(os.getenv('COLLIMATOR_FIT_STALL_SECONDS', '900'))
    if math.isnan(value) or value < 0:
        raise ValueError('COLLIMATOR_FIT_STALL_SECONDS must be nonnegative')
    return value


def _hard_headroom():
    """Memory a stalled fit can take before the kernel would OOM, or None if unknown.

    The ordinary gate keeps a soft ceiling and counts only inactive clean cache
    as reclaimable. That is right while fits compete, but it cannot tell
    memory a running fit will return from memory idle workers merely retain,
    so with no fit in flight it can refuse forever (prod vsix waited 14 h for
    a 4 GiB fit on 2026-11-20). This is the limit that remains regardless.
    """
    kernel = memory.available_memory_gb(include_arc=False)
    if kernel is None:
        return None
    margin = float(os.getenv('COLLIMATOR_FIT_STALL_MARGIN_GB', '8'))
    hard = memory.cgroup_headroom_gb(hard=True)
    values = [kernel - host_reserve_gb()] + ([] if hard is None else [hard])
    return max(0, min(values) - margin)


def _holders(count=3):
    """Largest anonymous-memory holders in this cgroup, for the wait warning."""
    group = memory.cgroup_path()
    if group is None:
        return ''
    marker = f'0::/{group.relative_to("/sys/fs/cgroup")}'
    found = []
    for root in Path('/proc').iterdir():
        if not root.name.isdigit():
            continue
        try:
            if (root / 'cgroup').read_text().strip() != marker:
                continue
            anon = next(int(line.split()[1]) for line in (root / 'status').read_text().splitlines()
                        if line.startswith('RssAnon:'))
            command = (root / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
        except (OSError, ValueError, StopIteration):
            continue
        found.append((anon, root.name, command.strip()[:48]))
    found.sort(reverse=True)
    resident = sum(anon for anon, _, _ in found)
    return (f'{resident / 2**20:.0f} GiB anon in {len(found)} processes; largest '
            + ', '.join(f'{anon / 2**20:.1f} GiB pid {pid} ({command})' for anon, pid, command in found[:count]))


def _diagnosis():
    try:
        terms = _terms()
        binding = min(terms, key=terms.get)
        return (f'binding={binding}; ' + ', '.join(f'{name}={value:.1f}' for name, value in terms.items())
                + f' GiB; {_holders()}')
    except (OSError, ValueError, RuntimeError, KeyError):
        return 'diagnosis unavailable'


def can_spill(matrix, config):
    """Whether a fit of ``matrix`` could keep its rows on disk (train._row_files).

    Only a single fit of a disk-backed CSR matrix gathers its rows once into
    a copy of its own, and only that copy can go to disk.
    """
    return (config is not None and config.n_folds < 2 and hasattr(matrix, 'indptr')
            and getattr(matrix.data, 'filename', None) is not None)


_ROWS_ON_DISK = ContextVar('rows_on_disk', default=False)


def rows_on_disk():
    """True inside a fit admitted only because its rows go to disk."""
    return _ROWS_ON_DISK.get()


@contextmanager
def spilling(on=True):
    """Within this block, fits keep their gathered rows on disk."""
    token = _ROWS_ON_DISK.set(on)
    try:
        yield
    finally:
        _ROWS_ON_DISK.reset(token)


_BIN_SAMPLE_ROWS = 20_000
_bin_totals = {}


def _total_bins(matrix):
    """An upper estimate of LightGBM's bins over all features, or None when it cannot tell.

    A feature has a bin per distinct value (255 at most), so the 0/1 path and word
    features that make up a wide vocabulary need 2-3 bins, not 256. Counted on
    evenly spaced rows: a feature seen with k distinct values is charged 2k + 2, and
    one not seen at all 3.
    """
    if not hasattr(matrix, 'indptr') or matrix.shape[0] < 2:
        return None
    key = (matrix.shape, int(matrix.indptr[-1]))
    if key not in _bin_totals:
        rows = np.unique(np.linspace(0, matrix.shape[0] - 1, min(_BIN_SAMPLE_ROWS, matrix.shape[0]),
                                     dtype=np.int64))
        sample = matrix[rows]
        values = np.ascontiguousarray(sample.data, dtype=np.float32).view(np.uint32)
        pairs = np.unique((sample.indices.astype(np.int64) << 32) | values)
        distinct = np.bincount(pairs >> 32, minlength=matrix.shape[1])
        bins = np.where(distinct > 0, np.minimum(256, 2 * distinct + 2), 3)
        _bin_totals.clear()  # one matrix at a time: a fit holds one
        _bin_totals[key] = int(bins.sum())
    return _bin_totals[key]


def _histogram_gb(matrix, threads, leaves):
    """Workspace for LightGBM's histograms: a 16-byte bin per feature value, in every
    thread's buffer and in each leaf's cached histogram. Never above the bound of
    256 bins per feature, which a matrix of continuous features reaches."""
    bound = matrix.shape[1] * 256 * 16 * threads / 2**30
    try:
        bins = _total_bins(matrix)
    except (ValueError, IndexError, TypeError, OSError, MemoryError):
        bins = None  # not a matrix this can read: the bound, as before
    if bins is None:
        return bound
    return min(bound, bins * 16 * (threads + leaves) / 2**30)


def _fit_shape(matrix, config, spilled=False):
    """(kind, matrix GiB, histogram GiB, default multiplier) of one fit."""
    if hasattr(matrix, 'indptr'):
        size = sum(a.nbytes for a in (matrix.data, matrix.indices, matrix.indptr))
    else:
        size = matrix.nbytes
    cv = config is None or config.n_folds >= 2
    # More threads can require more histogram workspace even at the same nnz.
    threads = max(1, getattr(config, 'num_threads', None) or 8)
    histogram = _histogram_gb(matrix, threads, getattr(config, 'num_leaves', None) or 31)
    if cv:
        return 'cv', size / 2**30, histogram, 3.5
    if spilled:
        # Rows on disk leave LightGBM: 2.6 KiB a row for its dataset and 1.9 KiB more while
        # training on fold javascript (1.8M-row sample, 2026-12-14), together 1.0x the
        # extracted matrix, plus the holdout's copy. Its own kind: peaks of fits that held
        # their rows say nothing about these.
        return 'single-mapped', size / 2**30, histogram, 1.4
    # A single fit holds its rows once, with 4-byte column indices (train._fit_rows), beside
    # LightGBM's dataset and working memory: prod javascript, 54.5 GiB extracted, peaked at
    # 97.5 GiB (1.8x) on 2026-12-12. It was 2.5 while the rows were also held unmasked.
    return 'single', size / 2**30, histogram, 2.0


# Learning the multiplier from measured peaks. Matrices below this size are
# dominated by the fixed allowance, so their ratios say nothing about scaling.
_HISTORY_MIN_MATRIX_GB = 0.5
_HISTORY_MIN_RECORDS = 3
_HISTORY_RECENT = 20
_HISTORY_SAFETY = 1.25
_HISTORY_FLOOR = 1.0


def _history_path():
    """Where measured fit peaks accumulate across runs, or None when not recorded.

    COLLIMATOR_FIT_HISTORY_FILE names the file ('' turns recording and learning
    off). Without it, coordinated runs (COLLIMATOR_FIT_RESOURCE_DIR set) share
    out/cache/fit-history.jsonl in the repository; ad-hoc fits record nothing.
    """
    value = os.getenv('COLLIMATOR_FIT_HISTORY_FILE')
    if value is not None:
        return Path(value) if value else None
    if os.getenv('COLLIMATOR_FIT_RESOURCE_DIR'):
        return Path(__file__).resolve().parents[2] / 'out' / 'cache' / 'fit-history.jsonl'
    return None


def learned_multiplier(kind, default):
    """The matrix multiplier recent measured fits of this kind justify.

    The largest per-GiB peak among the most recent fits, with a safety margin,
    never above the static default (history can only tighten the estimate) and
    never below the floor. The default until enough fits have been measured.
    """
    path = _history_path()
    if path is None:
        return default
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return default
    ratios = []
    for line in lines:
        try:
            record = json.loads(line)
            if record['kind'] == kind and record['matrix_gb'] >= _HISTORY_MIN_MATRIX_GB:
                # Charge the whole peak beyond the histogram to the matrix: the
                # fixed allowance then stays as extra margin.
                ratios.append(max(0.0, record['peak_gb'] - record['histogram_gb']) / record['matrix_gb'])
        except (ValueError, KeyError, TypeError, ZeroDivisionError):
            continue
    if len(ratios) < _HISTORY_MIN_RECORDS:
        return default
    return min(default, max(_HISTORY_FLOOR, max(ratios[-_HISTORY_RECENT:]) * _HISTORY_SAFETY))


def estimate_fit_gb(matrix, config, spilled=False):
    # The original matrix is already accounted for by current memory usage.
    # Budget another split, native learner storage, and temporary work. CV
    # needs an extra subset. Never use row count alone for sparse matrices.
    kind, size, histogram, default = _fit_shape(matrix, config, spilled)
    return 2.0 + learned_multiplier(kind, default) * size + histogram


_PEAK_SAMPLE_SECONDS = 1.0


class _AnonymousPeak:
    """How far this process's anonymous memory rose over a block, in GiB.

    Sampled, because the kernel keeps a high-water mark only for all resident
    pages (VmHWM), and those include mapped files: a fit reading a disk-backed
    matrix showed up to that matrix's size more than it allocated (prod
    javascript 128 GiB for 98 on 2026-12-13), and every estimate learned from
    such peaks asked for memory the fit never needed.
    """

    def __enter__(self):
        self.base = self.peak = self._now()
        self._done = threading.Event()
        self._watcher = threading.Thread(target=self._watch, daemon=True)
        self._watcher.start()
        return self

    @staticmethod
    def _now():
        process = _process(os.getpid())
        return None if process is None else process[1]

    def _sample(self):
        now = self._now()
        if now is not None and self.peak is not None:
            self.peak = max(self.peak, now)

    def _watch(self):
        while not self._done.wait(_PEAK_SAMPLE_SECONDS):
            self._sample()

    def __exit__(self, *exc):
        self._done.set()
        self._watcher.join()
        self._sample()

    @property
    def growth(self):
        return None if self.base is None or self.peak is None else max(0.0, self.peak - self.base)


def _record_peak(matrix, config, estimate, growth, spilled=False):
    """Log a finished fit's measured peak growth and add it to the history."""
    if growth is None:
        return
    kind, size, histogram, _ = _fit_shape(matrix, config, spilled)
    log.info('fit peak: %.1f GiB anonymous above its start; budgeted %.1f GiB (%s fit, %.1f GiB matrix)',
             growth, estimate, kind, size)
    path = _history_path()
    if path is None:
        return
    record = dict(time=round(time.time()), kind=kind, matrix_gb=round(size, 4),
                  histogram_gb=round(histogram, 4), estimate_gb=round(estimate, 2),
                  peak_gb=round(growth, 3))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # One short line per append; O_APPEND keeps concurrent writers' lines whole.
        with path.open('a') as history:
            history.write(json.dumps(record) + '\n')
    except OSError as error:
        log.warning('could not record fit peak in %s: %s', path, error)


@contextmanager
def fit_reservation(need, spill_need=None):
    """Wait until ``need`` GiB is free and hold it for the block.

    With ``spill_need`` (the same fit with its rows on disk), take ``need``
    whenever it fits, so a fit is never slowed while memory is free, and
    ``spill_need`` only when that alone fits. Yields True for the latter.
    """
    directory = os.getenv('COLLIMATOR_FIT_RESOURCE_DIR')
    if not directory:
        yield False
        return
    least = need if spill_need is None else min(need, spill_need)
    release_unused_memory('before fit admission')
    token = uuid.uuid4().hex
    started = time.monotonic()
    interval = float(os.getenv('COLLIMATOR_FIT_POLL_SECONDS', '10'))
    last_log = -float('inf')
    quiet_since = None
    escaped = False
    try:
        while True:
            # Re-read policy while waiting so controlled operational updates
            # need not discard already-extracted matrices.
            timeout = fit_wait_seconds()
            with _locked(directory) as entries:
                headroom = _available()
                reserved = _unspent(entries)
                free = max(0, headroom - reserved)
                spilled = need > free and least < need and least <= free
                admitted = need <= free or spilled
                # Nothing else holds a reservation: waiting cannot free
                # memory a fit would return, only memory idle workers retain.
                now = time.monotonic()
                quiet_since = (now if quiet_since is None else quiet_since) if not entries else None
                if (not admitted and quiet_since is not None and stall_seconds() > 0
                        and now - quiet_since >= stall_seconds()):
                    hard = _hard_headroom()
                    if hard is not None and least <= hard:
                        admitted = escaped = True
                        spilled = least < need and need > hard
                if admitted:
                    process = _process(os.getpid())
                    if process is None:
                        raise RuntimeError('cannot identify process for fit reservation')
                    taken = least if spilled else need
                    entries.append(dict(token=token, pid=os.getpid(), start=process[0],
                                        base_anon=process[1], need=taken))
            if admitted:
                log.info('fit admitted: %.1f GiB additional budget%s, %.1f GiB headroom, '
                         '%.1f GiB reserved by other fits; waited %.1fs', taken,
                         f' with its rows on disk ({need:.1f} GiB with them in memory)' if spilled else '',
                         headroom, reserved, time.monotonic() - started)
                if escaped:
                    log.warning('fit admitted past the soft limit after %.0fs with no fit in flight; '
                                'hard headroom still covers it: %s',
                                time.monotonic() - quiet_since, _diagnosis())
                break
            elapsed = time.monotonic() - started
            if elapsed >= timeout:
                raise MemoryError(f'fit needs {least:.1f} GiB additional RAM; only '
                                  f'{max(0, headroom - reserved):.1f} GiB available after '
                                  f'{elapsed:.0f}s. Reduce overlapping stages or the matrix footprint.')
            if elapsed - last_log >= 30:
                log.warning('fit waiting BEFORE allocation: needs %.1f GiB additional, '
                            '%.1f GiB headroom, %.1f GiB reserved by fits; '
                            'host reserve %.1f GiB; %.0fs elapsed; %s; %s',
                            least, headroom, reserved, host_reserve_gb(), elapsed,
                            'no admission deadline' if math.isinf(timeout) else
                            f'explicit admission deadline {timeout:.0f}s', _diagnosis())
                last_log = elapsed
            time.sleep(min(max(.1, interval), timeout - elapsed))
        yield spilled
    finally:
        with _locked(directory) as entries:
            entries[:] = [entry for entry in entries if entry['token'] != token]


def budgeted_fit(fn):
    @wraps(fn)
    def wrapped(X, y, config=None, *args, **kwargs):
        estimate = estimate_fit_gb(X, config)
        spill = estimate_fit_gb(X, config, spilled=True) if can_spill(X, config) else None
        with fit_reservation(estimate, spill) as spilled:
            try:
                with spilling(spilled), _AnonymousPeak() as peak:
                    result = fn(X, y, config, *args, **kwargs)
            finally:
                if os.getenv('COLLIMATOR_FIT_RESOURCE_DIR'):
                    release_unused_memory('after fit')
            # Only a fit that finished says what a fit of this size needs.
            _record_peak(X, config, spill if spilled else estimate, peak.growth, spilled)
            return result
    return wrapped
