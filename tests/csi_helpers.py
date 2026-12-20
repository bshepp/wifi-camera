"""Shared helpers for the csi_rig tests. Plain module: no test functions."""
import numpy as np

from dataclasses import replace

from csi_rig.protocol import (T_CSI, T_HELLO, T_PATTERN, T_STATUS, CsiRecord, Hello, PatternRecord, Status,
                              encode_record)
from csi_rig.rawlog import INDEX_DTYPE
from csi_rig.testpattern import pattern_bytes

SAMPLE_CSI = CsiRecord(
    src_class=0, flags=0b0010, src_id=bytes.fromhex("a0b1c2d3e4f5") + b"\0\0",
    rx_timestamp_us=123456, cb_time_us=7_000_000, rssi=-52, noise_floor=-95,
    channel=6, second=0, rate=0x0b, bb_format=3, sig_len=300, agc_gain=40,
    fft_gain=12, comp_gain=1.5, tx_seq=7, tx_boot_id=0xABCD1234,
    tx_time_us=6_999_000, csi_len=490, csi=pattern_bytes(7, 490))


def stream_and_index(res):
    """Joined bytes of a SimResult and an INDEX_DTYPE array, one row per chunk."""
    index = np.zeros(len(res.chunks), dtype=INDEX_DTYPE)
    offset = 0
    for i, (data, mono_ns, wall) in enumerate(res.chunks):
        index[i] = (offset, mono_ns, wall)
        offset += len(data)
    return res.data, index


_HELLO = Hello(b"\x24\x6f\x28\x00\x00\x01", 1, 1, 301, 4, 2, 1, "t", "v6.1.1", 0xB0070001)


def hello_rec(boot_id=0xB0070001) -> bytes:
    return encode_record(T_HELLO, replace(_HELLO, boot_id=boot_id).pack())


def status_rec(device_time_s, dropped_rig=0, pattern_sent=0) -> bytes:
    return encode_record(T_STATUS, Status(int(device_time_s * 1e6), int(device_time_s), 0, 0, 0, dropped_rig,
                                          0, 0, 0, 0, pattern_sent).pack())


def csi_rec(seq, device_time_s=None) -> bytes:
    """A rig CSI record with the sample's 490-byte pattern body; cb_time_us follows device_time_s if given."""
    rec = replace(SAMPLE_CSI, tx_seq=seq, csi=pattern_bytes(seq, 490))
    if device_time_s is not None:
        rec = replace(rec, cb_time_us=int(device_time_s * 1e6))
    return encode_record(T_CSI, rec.pack())


def pattern_rec(counter, device_time_s=1.0, length=534) -> bytes:
    return encode_record(T_PATTERN, PatternRecord(counter, int(device_time_s * 1e6),
                                                  pattern_bytes(counter, length)).pack())
