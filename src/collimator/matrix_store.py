"""Stream extracted CSR blocks to reclaimable disk-backed arrays."""

from contextlib import ExitStack
import logging
from pathlib import Path
import struct
import tempfile
import weakref
import zipfile

import numpy as np
import scipy.sparse as sp

log = logging.getLogger(__name__)


class MatrixWriter:
    """Append complete rows without keeping blocks or a final vstack copy."""

    def __init__(self, directory, columns):
        Path(directory).mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='matrix-', dir=directory)
        self.path = Path(self.temp.name)
        self.columns = columns
        self.rows = self.nnz = 0
        self.files = ExitStack()
        self.outputs = {name: self.files.enter_context((self.path / name).open('wb'))
                        for name in ('data', 'indices', 'indptr', 'labels')}
        np.array([0], dtype=np.int64).tofile(self.outputs['indptr'])
        self.finished = False

    def append(self, block, labels):
        if block.shape != (len(labels), self.columns):
            raise ValueError('matrix block/label shape mismatch')
        block.data.astype(np.float32, copy=False).tofile(self.outputs['data'])
        block.indices.astype(np.int64, copy=False).tofile(self.outputs['indices'])
        (block.indptr[1:].astype(np.int64) + self.nnz).tofile(self.outputs['indptr'])
        np.asarray(labels, dtype=np.float32).tofile(self.outputs['labels'])
        self.rows += block.shape[0]
        self.nnz += block.nnz

    def finish(self):
        self.files.close()
        def mapped(name, dtype, size):
            if size == 0:
                return np.empty(0, dtype=dtype)
            return np.memmap(self.path / name, dtype=dtype, mode='r', shape=(size,))
        matrix = sp.csr_matrix((self.rows, self.columns), dtype=np.float32)
        # Avoid scipy's constructor making an anonymous int32 copy for small
        # matrices. The matching int64 arrays also support >2^31 nonzeros.
        matrix.data = mapped('data', np.float32, self.nnz)
        matrix.indices = mapped('indices', np.int64, self.nnz)
        matrix.indptr = mapped('indptr', np.int64, self.rows + 1)
        labels = mapped('labels', np.float32, self.rows)
        # On Linux unlinked mapped files remain usable by any surviving views.
        # Keep the directory until the matrix is collected, including failures.
        weakref.finalize(matrix, self.temp.cleanup)
        self.finished = True
        log.info('disk-backed matrix ready: %d rows, %d nnz, %.2f GiB; scratch=%s',
                 self.rows, self.nnz, sum(p.stat().st_size for p in self.path.iterdir()) / 2**30,
                 self.path)
        return matrix, labels

    def close(self):
        self.files.close()
        if not self.finished:
            self.temp.cleanup()


def map_npz(path):
    """A CSR matrix saved by ``scipy.sparse.save_npz(compressed=False)``, read in place.

    The arrays are views of the file, so a matrix of tens of GiB is reclaimable page
    cache that fits can spill from, as a freshly extracted one is, and not that much
    anonymous memory (``load_npz`` took 71 GiB for archives on 2026-12-15, and a fit of
    it could never be admitted). Raises ValueError for a file this cannot map: compressed
    members, or another sparse format.
    """
    arrays = {}
    with zipfile.ZipFile(path) as archive, open(path, 'rb') as raw:
        for name in ('data', 'indices', 'indptr', 'shape', 'format'):
            info = archive.getinfo(name + '.npy')
            if info.compress_type != zipfile.ZIP_STORED:
                raise ValueError(f'{path}: {name} is compressed')
            raw.seek(info.header_offset)
            header = raw.read(30)
            if header[:4] != b'PK\x03\x04':
                raise ValueError(f'{path}: bad local header for {name}')
            name_length, extra_length = struct.unpack('<HH', header[26:30])
            start = info.header_offset + 30 + name_length + extra_length
            raw.seek(start)
            version = np.lib.format.read_magic(raw)
            if version not in ((1, 0), (2, 0)):
                raise ValueError(f'{path}: {name} has an array header this does not read')
            read_header = (np.lib.format.read_array_header_1_0 if version == (1, 0)
                           else np.lib.format.read_array_header_2_0)
            shape, fortran, dtype = read_header(raw)
            if fortran or dtype.hasobject:
                raise ValueError(f'{path}: {name} is not a plain array')
            arrays[name] = (dtype, shape, raw.tell())
    def read_small(name):
        dtype, shape, offset = arrays[name]
        return np.fromfile(path, dtype=dtype, count=int(np.prod(shape)), offset=offset).reshape(shape)
    if read_small('format').item() not in ('csr', b'csr'):
        raise ValueError(f'{path}: not a CSR matrix')
    rows, columns = (int(n) for n in read_small('shape'))
    def mapped(name):
        dtype, shape, offset = arrays[name]
        if shape[0] == 0:
            return np.empty(0, dtype=dtype)
        return np.memmap(path, dtype=dtype, mode='r', offset=offset, shape=shape)
    matrix = sp.csr_matrix((rows, columns), dtype=arrays['data'][0])
    matrix.data, matrix.indices, matrix.indptr = mapped('data'), mapped('indices'), mapped('indptr')
    return matrix
