import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from dataclasses import replace

import numpy as np
import pytest

from csi_rig.decode import (csi_complex, decode_file, decode_stream, load_decoded,
                            save_decoded)
from csi_rig.protocol import T_CSI, T_LOG, T_STATUS, encode_record
from csi_rig.rawlog import RawWriter
from csi_rig.simulator import SimConfig, simulate
from csi_rig.testpattern import pattern_bytes
from tests.csi_helpers import SAMPLE_CSI


def test_clean_stream_decodes_completely():
    res = simulate(SimConfig(duration_s=5))
    d = decode_stream(res.data)
    assert len(d.csi_meta) == 1000 and list(d.csi_meta["tx_seq"]) == list(range(1000))
    assert d.csi.shape == (1000, 490) and d.csi.dtype == np.int8
    for i in (0, 499, 999):
        assert d.csi[i].tobytes() == pattern_bytes(i, 490)
    assert d.frame.crc_failures == 0 and d.frame.bytes_skipped == 0 and len(d.hellos) == 1
    assert 4 <= len(d.status) <= 6


def test_arrival_times_come_from_the_index(tmp_path):
    res = simulate(SimConfig(duration_s=3))
    with RawWriter(tmp_path / "rx") as w:
        for c in res.chunks: w.write(*c)
    d = decode_file(tmp_path / "rx")
    lag_ns = d.csi_meta["arrival_mono_ns"].astype(np.int64) - res.truth.emit_host_ns
    assert lag_ns.min() >= 1_500_000 and np.median(lag_ns) < 15_000_000


def test_truncated_tail():
    res = simulate(SimConfig(duration_s=3, truncate_tail_bytes=100))
    d = decode_stream(res.data)
    assert [tuple(x) for x in zip(d.csi_meta["tx_boot_id"], d.csi_meta["tx_seq"])] == [tuple(x) for x in res.truth.logged]
    assert d.tail_bytes_skipped > 0


def test_csi_complex_is_imaginary_first():
    row = np.array([3, 4, -2, 5], dtype=np.int8)
    assert list(csi_complex(row, 4)) == [4 + 3j, 5 - 2j]


def test_mixed_csi_lengths_are_padded():
    a = replace(SAMPLE_CSI, csi_len=114, csi=bytes(range(114)))
    b = replace(SAMPLE_CSI, csi_len=490, csi=pattern_bytes(1, 490))
    d = decode_stream(encode_record(T_CSI, a.pack()) + encode_record(T_CSI, b.pack()))
    assert d.csi.shape == (2, 490) and list(d.csi_meta["csi_len"]) == [114, 490]
    assert not d.csi[0, 114:].any()


def test_save_load_round_trip(tmp_path):
    d = decode_stream(simulate(SimConfig(duration_s=2, bit_flips=2)).data)
    save_decoded(d, tmp_path / "d.npz"); e = load_decoded(tmp_path / "d.npz")
    assert np.array_equal(d.csi, e.csi) and np.array_equal(d.csi_meta, e.csi_meta)
    assert d.frame == e.frame and d.hellos == e.hellos


def test_a_saved_decode_carries_its_format_version(tmp_path):
    save_decoded(decode_stream(simulate(SimConfig(duration_s=1)).data), tmp_path / "d.npz")
    with np.load(tmp_path / "d.npz", allow_pickle=False) as z:
        assert int(z["format_version"]) == 2


@pytest.mark.parametrize("version", [1, 3, None])
def test_load_decoded_refuses_another_version_or_none(tmp_path, version):
    save_decoded(decode_stream(simulate(SimConfig(duration_s=1)).data), tmp_path / "d.npz")
    with np.load(tmp_path / "d.npz", allow_pickle=False) as z:
        fields = {k: z[k] for k in z.files if k != "format_version"}
    if version is not None:
        fields["format_version"] = np.array(version)
    np.savez_compressed(tmp_path / "old.npz", **fields)
    found = "no format version" if version is None else f"version {version}"
    with pytest.raises(ValueError, match=rf"{found}.*reads version 2"):
        load_decoded(tmp_path / "old.npz")


def _invariant(d, stream):
    assert d.record_bytes + int(d.damage[:, 1].sum()) == len(stream)


def test_empty_stream():
    d = decode_stream(b"")
    assert len(d.csi_meta) == len(d.status) == len(d.pattern) == 0
    assert d.damage.shape == (0, 2) and d.damage.dtype == np.int64
    assert d.record_bytes == 0 and d.unpack_failures == 0 and d.frame.records == 0


def test_valid_crc_but_payload_will_not_unpack():
    good = encode_record(T_CSI, SAMPLE_CSI.pack())
    bad = encode_record(T_STATUS, b"\x00" * 40)         # a STATUS must be 44 bytes
    stream = good + bad + good
    d = decode_stream(stream)
    assert d.unpack_failures == 1 and d.frame.crc_failures == 0
    assert len(d.csi_meta) == 2 and len(d.status) == 0
    assert d.damage.tolist() == [[len(good), len(bad)]]
    _invariant(d, stream)


def test_damage_runs_are_merged_and_ordered():
    log = encode_record(T_LOG, b"\x03ok")
    bad = encode_record(T_STATUS, b"\x00" * 40)
    stream = b"\x00\x01" + bad + b"\x02" + log + log + b"\x03\x04\x05"
    d = decode_stream(stream)
    assert d.damage.tolist() == [[0, 2 + len(bad) + 1], [len(stream) - 3, 3]]
    _invariant(d, stream)


def test_invariant_on_faulty_simulated_streams():
    for cfg in (SimConfig(duration_s=5, bit_flips=4, garbage_runs=3),
                SimConfig(duration_s=5, false_sync_at_end=True, truncate_tail_bytes=77),
                SimConfig(duration_s=20, serial_drop_runs=((300, 7),), board_reboot_at_s=10, bit_flips=5)):
        res = simulate(cfg)
        _invariant(decode_stream(res.data), res.data)


def test_save_load_carries_damage_and_unpack_failures(tmp_path):
    stream = b"\x00\x01" + encode_record(T_STATUS, b"\x00" * 40) + encode_record(T_CSI, SAMPLE_CSI.pack())
    d = decode_stream(stream)
    save_decoded(d, tmp_path / "d.npz"); e = load_decoded(tmp_path / "d.npz")
    assert np.array_equal(d.damage, e.damage) and e.unpack_failures == d.unpack_failures == 1
    assert e.record_bytes == d.record_bytes


def test_csi_complex_rejects_odd_or_oversized_length():
    row = np.zeros(8, dtype=np.int8)
    for bad in (3, 10):
        with pytest.raises(ValueError):
            csi_complex(row, bad)
