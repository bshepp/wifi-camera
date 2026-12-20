import sys
from dataclasses import replace
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import pytest

from csi_rig.decode import decode_stream
from csi_rig.protocol import (FrameReader, Hello, SYNC, Status, T_CSI, T_HELLO, T_PATTERN, T_STATUS,
                              CsiRecord, PatternRecord)
from csi_rig.simulator import SimConfig, simulate
from csi_rig.testpattern import pattern_bytes


def test_pattern_known_answers():
    assert pattern_bytes(0, 8).hex() == "53cb3dd9df42ed56"
    assert pattern_bytes(1, 8).hex() == "92a25a95230e20df"
    assert pattern_bytes(4294967295, 4).hex() == "901c6580"
    assert pattern_bytes(12345, 16).hex() == "9301ba974bef7b82910264fa8deb9ff6"
    assert pattern_bytes(5, 0) == b""


def test_same_seed_same_bytes():
    cfg = SimConfig(seed=3, duration_s=5, over_air_loss=0.05, bit_flips=4, garbage_runs=3)
    assert simulate(cfg).data == simulate(cfg).data
    assert simulate(cfg).data != simulate(replace(cfg, seed=4)).data


def test_clean_stream_frames_completely():
    res = simulate(SimConfig(duration_s=5))
    r = FrameReader(); recs = r.feed(res.data) + r.finish()
    assert sum(x.rtype == T_CSI for x in recs) == 1000 == res.truth.sent
    assert r.stats.crc_failures == 0 and r.stats.bytes_skipped == 0


def test_truth_partitions_what_was_sent():
    t = simulate(SimConfig(duration_s=20, over_air_loss=0.03, serial_drop_runs=((500, 9),), bit_flips=5)).truth
    parts = [t.logged, t.over_air_lost, t.serial_dropped, t.corrupted]
    keys = [set(map(tuple, a)) for a in parts]
    assert sum(len(k) for k in keys) == t.sent == len(set().union(*keys))
    assert len(t.serial_dropped) == 9 and len(t.corrupted) == 5


def test_pattern_kind_emits_pattern_records():
    res = simulate(SimConfig(kind="pattern", duration_s=2, rate_hz=400, data_len=534))
    r = FrameReader(); recs = [x for x in r.feed(res.data) if x.rtype == T_PATTERN]
    assert len(recs) == 800 and all(x.end - x.offset == 556 for x in recs)


def _recovered(res, pattern):
    reader = FrameReader()
    first = reader.feed(res.data)
    rest = reader.finish()
    want = T_PATTERN if pattern else T_CSI
    pick = lambda recs: [x for x in recs if x.rtype == want]
    return reader, pick(first), pick(rest)


_ROUND_TRIP = {
    "gate": SimConfig(seed=7, duration_s=60, over_air_loss=0.02, serial_drop_runs=((2000, 37), (9000, 5)),
                      bit_flips=11, garbage_runs=6, sender_reboot_at=7000, false_sync_at_end=True,
                      truncate_tail_bytes=123),
    "false_start_no_truncation": SimConfig(duration_s=10, bit_flips=3, garbage_runs=2, false_sync_at_end=True),
    "board_reboot_stalls_wrap": SimConfig(duration_s=20, over_air_loss=0.03, serial_drop_runs=((300, 7), (2500, 4)),
                                          bit_flips=5, board_reboot_at_s=11.0, stall_every_s=3.0, u32_wrap=True),
    "new_faults": SimConfig(seed=7, duration_s=60, over_air_loss=0.02, serial_drop_runs=((2000, 37), (9000, 5)),
                            bit_flips=11, garbage_runs=6, sender_reboot_at=7000, false_sync_at_end=True,
                            truncate_tail_bytes=123, initial_dropped_rig=5, hello_on_request_at_s=(20.0,),
                            status_flips=3),
    "pattern": SimConfig(kind="pattern", duration_s=10, rate_hz=400, data_len=534, serial_drop_runs=((100, 5),),
                         bad_content_at=(77,), bit_flips=4),
}


@pytest.mark.parametrize("cfg", _ROUND_TRIP.values(), ids=_ROUND_TRIP.keys())
def test_truth_is_what_a_frame_reader_recovers(cfg):
    res = simulate(cfg)
    pattern = cfg.kind == "pattern"
    reader, early, late = _recovered(res, pattern)
    recs = early + late
    if pattern:
        parsed = [PatternRecord.unpack(x.payload) for x in recs]
        got = [(0, p.counter) for p in parsed]
        differing = [p.counter for p in parsed if p.data != pattern_bytes(p.counter, cfg.data_len)]
        assert differing == [77]
    else:
        parsed = [CsiRecord.unpack(x.payload) for x in recs]
        got = [(p.tx_boot_id, p.tx_seq) for p in parsed]
        assert all(p.csi == pattern_bytes(p.tx_seq, cfg.data_len) for p in parsed)
    assert got == [tuple(row) for row in res.truth.logged.tolist()]
    d = decode_stream(res.data)         # a header flip need not fail a CRC, so crc_failures is not compared
    assert d.record_bytes + int(d.damage[:, 1].sum()) == len(res.data)
    assert len(d.pattern if pattern else d.csi_meta) == len(res.truth.logged)
    if cfg.false_sync_at_end and cfg.truncate_tail_bytes == 0:
        # only finish() can resolve the false start, and it frees exactly the last CSI record
        assert len(late) == 1 and len(early) == len(got) - 1


def test_false_start_too_long_to_stay_incomplete_is_refused():
    with pytest.raises(ValueError, match="false_sync_at_end"):
        simulate(SimConfig(duration_s=2, data_len=940, false_sync_at_end=True))


def _records(res):
    r = FrameReader()
    return r.feed(res.data) + r.finish()


def test_stream_begins_with_hello_then_status_at_time_zero():
    recs = _records(simulate(SimConfig(duration_s=3, initial_dropped_rig=5)))
    assert [x.rtype for x in recs[:2]] == [T_HELLO, T_STATUS]
    first = Status.unpack(recs[1].payload)
    assert first.device_time_us == 5_000_000 and first.dropped_rig == 5
    assert Status.unpack([x for x in recs if x.rtype == T_STATUS][-1].payload).dropped_rig == 5


def test_unknown_kind_raises():
    with pytest.raises(ValueError):
        simulate(SimConfig(kind="csi2"))


def test_hello_on_request_repeats_the_current_boot_id():
    res = simulate(SimConfig(duration_s=10, hello_on_request_at_s=(4.0,), board_reboot_at_s=7.0))
    hellos = [Hello.unpack(x.payload).boot_id for x in _records(res) if x.rtype == T_HELLO]
    assert hellos == [0xB0070001, 0xB0070001, 0xB0070002]


def test_initial_drops_apply_to_boot_zero_only():
    res = simulate(SimConfig(duration_s=10, initial_dropped_rig=5, board_reboot_at_s=6.0))
    d = decode_stream(res.data)
    assert list(d.status["dropped_rig"]) == [5] * 6 + [0] * 5


def test_status_flips_hit_only_inner_statuses():
    res = simulate(SimConfig(seed=3, duration_s=30, status_flips=4, board_reboot_at_s=15.0))
    d = decode_stream(res.data)
    assert len(d.status) == 31 - 4 and d.damage[:, 1].tolist() == [54] * 4
    uptimes = d.status["uptime_s"].tolist()
    # board boot 0 is statuses at 0..14 s, boot 1 is 15..30 s; the first and last of each survive
    assert {5, 19, 0, 15} <= set(uptimes)


def test_a_bit_flip_can_land_in_the_header_and_garbage_can_hold_sync_bytes():
    res = simulate(SimConfig(seed=5, duration_s=30, bit_flips=300))
    d = decode_stream(res.data)
    assert d.frame.crc_failures < 300           # some flips spoil a header and never reach a CRC check
    assert len(d.csi_meta) == len(res.truth.logged) and len(res.truth.corrupted) == 300
    res = simulate(SimConfig(seed=5, duration_s=30, garbage_runs=300))
    d = decode_stream(res.data)
    junk = b"".join(res.data[o:o + n] for o, n in d.damage.tolist())
    assert len(junk) > 300 and SYNC[0] in junk and d.record_bytes + len(junk) == len(res.data)
