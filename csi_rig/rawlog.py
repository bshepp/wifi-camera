"""Verbatim raw log of serial reads, plus an index of when each read arrived.

``<stem>.raw`` holds the bytes exactly as read. ``<stem>.index`` holds one
``INDEX_DTYPE`` row per read: the offset of the read's first byte in the raw
file and the host clocks at that moment. Nothing here decodes the bytes.
"""
import os
from pathlib import Path

import numpy as np

INDEX_DTYPE = np.dtype([("offset", "<u8"), ("mono_ns", "<u8"), ("wall", "<f8")])


def _paths(stem: Path) -> tuple[Path, Path]:
    stem = Path(stem)
    return stem.with_name(stem.name + ".raw"), stem.with_name(stem.name + ".index")


class RawWriter:
    def __init__(self, stem: Path):
        raw_path, index_path = _paths(stem)
        self._index = open(index_path, "xb")        # raises FileExistsError
        try:
            self._raw = open(raw_path, "xb")
        except BaseException:
            self._index.close()
            os.unlink(index_path)
            raise
        self.bytes_written = 0

    def write(self, data: bytes, mono_ns: int, wall: float) -> None:
        if not data:
            return
        row = np.array([(self.bytes_written, mono_ns, wall)], dtype=INDEX_DTYPE).tobytes()
        self._raw.write(data)
        self._raw.flush()
        self.bytes_written += len(data)         # before the index write, so a failure there cannot skew later offsets
        self._index.write(row)
        self._index.flush()

    def close(self) -> None:
        """Close both files, the index even if closing the raw file raises. Safe to call twice."""
        try:
            self._raw.close()
        finally:
            self._index.close()

    def __enter__(self) -> "RawWriter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def read_raw(stem: Path) -> tuple[np.ndarray, np.ndarray]:
    """Return (uint8 view of the raw bytes, index rows), safe on a log still being written.

    A trailing partial index row and rows pointing past the end of the raw
    file are dropped. The raw array is a memmap, so it holds the file open
    until it is deleted; an empty file gives an empty array instead.
    """
    raw_path, index_path = _paths(stem)
    size = raw_path.stat().st_size
    if size:
        raw = np.memmap(raw_path, dtype=np.uint8, mode="r", shape=(size,))
    else:
        raw = np.zeros(0, dtype=np.uint8)
    rows = index_path.stat().st_size // INDEX_DTYPE.itemsize
    index = np.fromfile(index_path, dtype=INDEX_DTYPE, count=rows)
    return raw, index[index["offset"] < size]


def arrival_of(index: np.ndarray, byte_pos: np.ndarray) -> np.ndarray:
    """Index row of the read that delivered each byte position."""
    return np.searchsorted(index["offset"], byte_pos, side="right") - 1
