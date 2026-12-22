"""Tests for the csi_rig wire protocol: framing, CRC, resynchronisation, typed records."""

import dataclasses
import random
import struct
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from csi_rig import protocol as p  # noqa: E402


SAMPLES = [
    p.Hello(mac=b"\x24\x6f\x28\xaa\xbb\xcc", proto_version=1, chip_model=5, chip_rev=102,
            flash_mb=4, psram_mb=2, fw_version=0x00010203, build="abc1234",
            idf_version="v6.1.1", boot_id=0xDEADBEEF),
    p.Status(device_time_us=123456789012, uptime_s=77, frames_heard=1000, frames_accepted=900,
             records_sent=890, dropped_rig=3, dropped_ambient=4, queue_high_water=12,
             free_heap=150000, temp_c_x100=-250, pattern_sent=0),
    p.CsiRecord(src_class=1, flags=0b0110, src_id=b"\x24\x6f\x28\xaa\xbb\xcc\x00\x00",
                rx_timestamp_us=4_000_000_000, cb_time_us=2**40 + 5, rssi=-61, noise_floor=-96,
                channel=6, second=0, rate=0x0C, bb_format=3, sig_len=1234, agc_gain=-5,
                fft_gain=7, comp_gain=1.5, tx_seq=42, tx_boot_id=0xCAFEF00D, tx_time_us=99,
                csi_len=490, csi=bytes((i * 7) % 256 for i in range(490))),
    p.PatternRecord(counter=4294967295, device_time_us=55, data=bytes(range(40))),
    p.Ack(cmd_seq=9, status=2, text="bad value"),
    p.Cmd(cmd_seq=10, line="set channel=11"),
    p.LogLine(level=3, text="booted"),
]


def _build_stream_with_faults():
    rng = random.Random(20261219)
    out = bytearray()
    for n in range(50):
        payload = bytes([3]) + bytes(rng.randrange(256) for _ in range(rng.randrange(0, 40)))
        rec = bytearray(p.encode_record(p.T_LOG, payload))
        if n in (11, 27, 44):
            rec[6 + len(payload) // 2] ^= 1 << rng.randrange(8)     # one flipped bit in the payload
        if n % 5 == 0:
            # garbage run without sync bytes, so the faults stay unambiguous
            out += bytes(rng.choice([b for b in range(256) if b != 0xC5]) for _ in range(rng.randrange(1, 30)))
        out += rec
    return bytes(out)


STREAM_WITH_FAULTS = _build_stream_with_faults()


def test_crc_known_answer():
    assert p.crc32(b"123456789") == 0xCBF43926

def test_encode_matches_reference_bytes():
    assert p.encode_record(p.T_LOG, b"\x02hi").hex() == "c51d0401030002686925be117f"
    assert p.encode_record(p.T_STATUS, b"").hex() == "c51d02010000a07d8f8a"

def test_payload_sizes():
    sizes = [struct.calcsize(f) for f in (p.HELLO_FMT, p.STATUS_FMT, p.CSI_FMT, p.PATTERN_FMT)]
    assert sizes == [44, 44, 56, 12]

def test_round_trip_every_type():
    for rec in SAMPLES:        # one of each dataclass; the CsiRecord carries 490 csi bytes
        assert type(rec).unpack(rec.pack()) == rec

def test_unpack_rejects_short_payload():
    with pytest.raises(p.ProtocolError):
        p.Status.unpack(b"\x00" * 43)

def test_reader_recovers_after_garbage():
    a, b = p.encode_record(p.T_LOG, b"\x03one"), p.encode_record(p.T_LOG, b"\x03two")
    r = p.FrameReader()
    out = r.feed(b"\x00\xff\x11" + a + b"\xc5\x99" + b)
    assert [x.payload for x in out] == [b"\x03one", b"\x03two"]
    assert r.stats.bytes_skipped == 5 and r.stats.crc_failures == 0

def test_corrupted_record_costs_only_itself():
    recs = [p.encode_record(p.T_LOG, bytes([3]) + n) for n in (b"one", b"two", b"three")]
    bad = bytearray(recs[1]); bad[8] ^= 0x10
    r = p.FrameReader()
    out = r.feed(recs[0] + bytes(bad) + recs[2]) + r.finish()
    assert [x.payload[1:] for x in out] == [b"one", b"three"]
    assert r.stats.crc_failures == 1

def test_sync_bytes_inside_payload():
    rec = p.encode_record(p.T_LOG, b"\x03" + p.SYNC * 20)
    assert len(p.FrameReader().feed(rec + rec)) == 2

def test_byte_at_a_time_equals_all_at_once():
    stream = STREAM_WITH_FAULTS            # 50 records, garbage runs, three bit flips
    whole = p.FrameReader(); a = whole.feed(stream) + whole.finish()
    slow = p.FrameReader(); b = [x for i in range(len(stream)) for x in slow.feed(stream[i:i+1])] + slow.finish()
    assert a == b and whole.stats == slow.stats
    assert whole.stats.crc_failures == 3 and whole.stats.records == 47

def test_bad_length_or_version_does_not_stall():
    good = p.encode_record(p.T_LOG, b"\x03ok")
    for header in (p.SYNC + bytes([p.T_LOG, 1, 0xFF, 0xFF]), p.SYNC + bytes([p.T_LOG, 9, 2, 0])):
        assert [x.payload for x in p.FrameReader().feed(header + good)] == [b"\x03ok"]

def test_finish_recovers_records_behind_a_false_start():
    tail = [p.encode_record(p.T_LOG, bytes([3, i])) for i in range(3)]
    false_start = p.SYNC + bytes([p.T_LOG, 1, 0xE8, 0x03]) + b"\x00" * 20      # claims 1000 bytes
    r = p.FrameReader()
    out = r.feed(false_start + b"".join(tail))
    assert out == []                        # still waiting for 1000 bytes
    assert len(r.finish()) == 3 and r.pending == 0

def test_offsets_and_accounting_invariant():
    stream = STREAM_WITH_FAULTS
    r = p.FrameReader(start_offset=1000)
    out = r.feed(stream) + r.finish()
    assert all(stream[x.offset-1000:x.offset-998] == p.SYNC for x in out)
    assert sum(x.end - x.offset for x in out) + r.stats.bytes_skipped == len(stream)


def test_overhead_constants():
    assert (p.FRAME_OVERHEAD, p.PATTERN_RECORD_OVERHEAD, p.CSI_RECORD_OVERHEAD) == (10, 22, 66)
    assert len(p.encode_record(p.T_PATTERN, p.PatternRecord(0, 0, b"").pack())) == p.PATTERN_RECORD_OVERHEAD
    csi = SAMPLES[2]
    assert len(p.encode_record(p.T_CSI, csi.pack())) == p.CSI_RECORD_OVERHEAD + csi.csi_len


def test_hello_mac_must_be_six_bytes():
    for bad in (b"\x00" * 5, b"\x00" * 7, b""):
        with pytest.raises(p.ProtocolError):
            dataclasses.replace(SAMPLES[0], mac=bad).pack()


def test_csi_src_id_must_be_eight_bytes():
    for bad in (b"\x00" * 6, b"\x00" * 9, b""):
        with pytest.raises(p.ProtocolError):
            dataclasses.replace(SAMPLES[2], src_id=bad).pack()
