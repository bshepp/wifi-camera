import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import numpy as np
import pytest

from csi_rig.rawlog import INDEX_DTYPE, RawWriter, arrival_of, read_raw
from csi_rig.simulator import SimConfig, simulate


def test_bytes_are_verbatim(tmp_path):
    res = simulate(SimConfig(duration_s=3, garbage_runs=4, bit_flips=2))
    with RawWriter(tmp_path / "rx") as w:
        for data, mono, wall in res.chunks:
            w.write(data, mono, wall)
    raw, index = read_raw(tmp_path / "rx")
    assert raw.tobytes() == res.data
    assert index["offset"][0] == 0 and np.all(np.diff(index["offset"]) > 0)
    assert list(index["mono_ns"]) == [c[1] for c in res.chunks if c[0]]
    del raw


def test_refuses_to_overwrite(tmp_path):
    RawWriter(tmp_path / "rx").close()
    with pytest.raises(FileExistsError):
        RawWriter(tmp_path / "rx")


def test_refuses_to_overwrite_when_only_index_exists(tmp_path):
    (tmp_path / "rx.index").write_bytes(b"")
    with pytest.raises(FileExistsError):
        RawWriter(tmp_path / "rx")
    assert not (tmp_path / "rx.raw").exists()


def test_readable_without_close(tmp_path):
    w = RawWriter(tmp_path / "rx"); w.write(b"abc", 10, 1.0); w.write(b"de", 20, 2.0)
    raw, index = read_raw(tmp_path / "rx")
    assert raw.tobytes() == b"abcde" and list(index["offset"]) == [0, 3]
    del raw
    w.close()


def test_reading_does_not_stop_the_writer(tmp_path):
    with RawWriter(tmp_path / "rx") as w:
        w.write(b"abc", 10, 1.0)
        raw, index = read_raw(tmp_path / "rx")
        w.write(b"de", 20, 2.0)
        assert w.bytes_written == 5
        del raw
    raw, index = read_raw(tmp_path / "rx")
    assert raw.tobytes() == b"abcde" and len(index) == 2
    del raw


def test_arrival_of():
    index = np.array([(0, 10, 1.0), (3, 20, 2.0), (5, 30, 3.0)], dtype=INDEX_DTYPE)
    assert list(arrival_of(index, np.array([0, 2, 3, 4, 5, 99]))) == [0, 0, 1, 1, 2, 2]


def test_torn_index_is_tolerated(tmp_path):
    with RawWriter(tmp_path / "rx") as w:
        w.write(b"abc", 10, 1.0); w.write(b"de", 20, 2.0)
    with open(tmp_path / "rx.index", "ab") as f:
        f.write(b"\x01" * 11)                       # half a row
    raw, index = read_raw(tmp_path / "rx")
    assert len(index) == 2
    del raw


def test_index_rows_past_the_raw_end_are_dropped(tmp_path):
    with RawWriter(tmp_path / "rx") as w:
        w.write(b"abc", 10, 1.0)
    with open(tmp_path / "rx.index", "ab") as f:
        f.write(np.array([(3, 20, 2.0)], dtype=INDEX_DTYPE).tobytes())
    raw, index = read_raw(tmp_path / "rx")
    assert len(index) == 1 and raw.tobytes() == b"abc"
    del raw


def test_empty_write_is_ignored(tmp_path):
    with RawWriter(tmp_path / "rx") as w:
        w.write(b"", 10, 1.0)
        assert w.bytes_written == 0
    raw, index = read_raw(tmp_path / "rx")
    assert len(raw) == 0 and len(index) == 0


def test_empty_log_reads_as_empty(tmp_path):
    RawWriter(tmp_path / "rx").close()
    raw, index = read_raw(tmp_path / "rx")
    assert raw.dtype == np.uint8 and len(raw) == 0
    assert index.dtype == INDEX_DTYPE and len(index) == 0


def test_close_twice_is_harmless(tmp_path):
    w = RawWriter(tmp_path / "rx"); w.write(b"abc", 10, 1.0)
    w.close(); w.close()


def test_close_closes_the_index_even_if_the_raw_close_raises(tmp_path):
    w = RawWriter(tmp_path / "rx")
    real_close = w._raw.close

    def failing():
        real_close()
        raise OSError("disk full")

    w._raw.close = failing
    with pytest.raises(OSError):
        w.close()
    assert w._index.closed


def test_index_failure_does_not_skew_later_offsets(tmp_path):
    w = RawWriter(tmp_path / "rx")
    real_write = w._index.write
    calls = []

    def flaky(b):
        calls.append(b)
        if len(calls) == 2:
            raise OSError("index write failed")
        return real_write(b)

    w._index.write = flaky
    w.write(b"abc", 10, 1.0)
    with pytest.raises(OSError):
        w.write(b"de", 20, 2.0)
    assert w.bytes_written == 5         # the raw bytes are on disk, so the count has advanced
    w.write(b"f", 30, 3.0)
    w.close()
    raw, index = read_raw(tmp_path / "rx")
    assert raw.tobytes() == b"abcdef" and list(index["offset"]) == [0, 5]
    del raw
