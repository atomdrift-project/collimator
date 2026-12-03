"""Decoding stored reports from several threads must neither crash nor corrupt."""
import subprocess
import sys
import textwrap

import zstandard

from collimator import data


def test_decode_report_handles_the_edge_cases_it_always_did():
    assert data.decode_report(None) is None
    assert data.decode_report(b"not zstd") is None
    compressor = zstandard.ZstdCompressor()
    assert data.decode_report(compressor.compress(b'{"a": 1}')) == {"a": 1}
    assert data.decode_report(memoryview(compressor.compress(b'{"a": 1}'))) == {"a": 1}
    assert data.decode_report(compressor.compress(b"[1, 2]")) is None          # not an object
    assert data.decode_report(compressor.compress(b"{broken")) is None


def test_six_threads_decoding_at_once_neither_crash_nor_corrupt():
    """Run in a subprocess: the old shared decompressor killed the whole interpreter."""
    script = textwrap.dedent('''
        import concurrent.futures, zstandard
        from collimator import data
        payload = b'{"traits":[' + b",".join(b'{"id":"a/%d","crit":4}' % i for i in range(300)) + b']}'
        blobs = [zstandard.ZstdCompressor().compress(payload + b" " * i) for i in range(32)]
        def work(_):
            return sum(1 for _ in range(1500) for blob in blobs if data.decode_report(blob) is not None)
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            print(sum(pool.map(work, range(6))))
    ''')
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"interpreter died with {done.returncode}: {done.stderr[-300:]}"
    assert int(done.stdout.strip()) == 6 * 1500 * 32                            # every report decoded


def test_decode_report_still_reads_what_only_stdlib_json_accepts():
    compressor = zstandard.ZstdCompressor()
    report = data.decode_report(compressor.compress(b'{"x": NaN, "y": Infinity}'))
    assert report["y"] == float("inf") and report["x"] != report["x"]
