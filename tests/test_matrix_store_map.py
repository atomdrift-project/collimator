"""A saved route matrix read in place is the matrix, and a fit can spill from it."""

import sys
from pathlib import Path

import numpy as np
import pytest
import scipy.sparse as sp

from collimator import fit_resources
from collimator.matrix_store import map_npz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import azoth_calibrate_ensemble as calibrate  # noqa: E402


def _matrix():
    rng = np.random.default_rng(3)
    return sp.csr_matrix(sp.random(300, 90, density=0.1, format="csr", dtype=np.float32, random_state=rng))


def test_a_mapped_matrix_equals_the_loaded_one_and_is_disk_backed(tmp_path):
    matrix = _matrix()
    path = tmp_path / "m.npz"
    sp.save_npz(path, matrix, compressed=False)
    mapped = map_npz(path)
    assert mapped.shape == matrix.shape and mapped.nnz == matrix.nnz
    assert (mapped != matrix).nnz == 0
    for name in ("data", "indices", "indptr"):
        assert isinstance(getattr(mapped, name), np.memmap)
    assert getattr(mapped.data, "filename", None) is not None  # what fit_resources.can_spill reads
    config = type("C", (), {"n_folds": 0})()
    assert fit_resources.can_spill(mapped, config) and not fit_resources.can_spill(sp.load_npz(path), config)
    assert (mapped[[5, 250, 17]] != matrix[[5, 250, 17]]).nnz == 0


def test_an_empty_matrix_and_a_compressed_file_are_handled(tmp_path):
    empty = sp.csr_matrix((4, 7), dtype=np.float32)
    sp.save_npz(tmp_path / "e.npz", empty, compressed=False)
    assert map_npz(tmp_path / "e.npz").shape == (4, 7)
    sp.save_npz(tmp_path / "c.npz", _matrix(), compressed=True)
    with pytest.raises(ValueError, match="compressed"):
        map_npz(tmp_path / "c.npz")


def test_the_route_cache_maps_large_matrices_and_loads_small_ones(tmp_path, monkeypatch):
    matrix = _matrix()
    arguments = dict(route_name="filegroups/x", max_id=9, spec_hash="a" * 64, rows_hash="b" * 64)
    calibrate._save_route_feature_cache(tmp_path, matrix=matrix, **arguments)
    load = lambda: calibrate._load_route_feature_cache(  # noqa: E731
        tmp_path, expected_rows=300, expected_features=90, **arguments)[0]
    monkeypatch.setattr(calibrate, "_MAP_CACHED_MATRIX_BYTES", 1)
    assert isinstance(load().data, np.memmap)
    monkeypatch.setattr(calibrate, "_MAP_CACHED_MATRIX_BYTES", 2**40)
    loaded = load()
    assert not isinstance(loaded.data, np.memmap) and (loaded != matrix).nnz == 0
