import sys
from dataclasses import replace
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from csi_rig.accounting import account_loss, verify_pattern
from csi_rig.decode import decode_stream
from csi_rig.protocol import T_CSI, encode_record
from csi_rig.simulator import SimConfig, simulate
from csi_rig.testpattern import pattern_bytes
from tests.csi_helpers import (SAMPLE_CSI, csi_rec, pattern_rec, status_rec,
                               stream_and_index)

GATE = SimConfig(seed=7, duration_s=60, over_air_loss=0.02, serial_drop_runs=((2000, 37), (9000, 5)),
                 bit_flips=11, garbage_runs=6, sender_reboot_at=7000,
                 false_sync_at_end=True, truncate_tail_bytes=123,
                 initial_dropped_rig=5, hello_on_request_at_s=(20.0,), status_flips=3)


def test_every_injected_fault_is_recovered_exactly():
    res = simulate(GATE); t = res.truth
    d = decode_stream(res.data); rep = account_loss(d)
    got = list(zip(d.csi_meta["tx_boot_id"].tolist(), d.csi_meta["tx_seq"].tolist()))
    assert got == [tuple(x) for x in t.logged.tolist()]
    assert all(d.csi[i].tobytes() == pattern_bytes(s, 490) for i, (_, s) in enumerate(got))
    assert rep.sent == t.sent and rep.logged == len(t.logged) and rep.sender_boots == 2
    assert rep.serial_dropped == 42 == len(t.serial_dropped)
    assert rep.wire_lost == 11 == len(t.corrupted)
    assert rep.over_air + rep.unwitnessed == len(t.over_air_lost) and rep.unexplained == 0
    assert rep.missing == rep.serial_dropped + rep.wire_lost + rep.over_air + rep.unwitnessed
    assert rep.unwitnessed < 20          # a tail effect only: it must not swallow the split
    assert rep.receiver_boots == 1 and rep.bytes_skipped > 0
    assert rep.duplicates == 0 and rep.out_of_order == 0
    missing = {(b, s + i) for b, s, n in rep.gaps.tolist() for i in range(n)}
    lost = [t.over_air_lost, t.serial_dropped, t.corrupted]
    assert missing == {tuple(x) for a in lost for x in a.tolist()}


def test_clean_stream_reports_no_loss():
    rep = account_loss(decode_stream(simulate(SimConfig(duration_s=10)).data))
    assert (rep.missing, rep.serial_dropped, rep.over_air, len(rep.gaps)) == (0, 0, 0, 0)


def test_duplicates_and_reordering_are_counted():
    recs = [encode_record(T_CSI, replace(SAMPLE_CSI, tx_seq=s).pack()) for s in (0, 1, 1, 3, 2, 4)]
    rep = account_loss(decode_stream(b"".join(recs)))
    assert (rep.sent, rep.logged, rep.duplicates, rep.out_of_order, rep.missing) == (5, 5, 1, 1, 0)


def test_board_reboot_does_not_lose_the_drop_count():
    cfg = SimConfig(duration_s=20, serial_drop_runs=((500, 7), (3000, 4)), board_reboot_at_s=10)
    assert account_loss(decode_stream(simulate(cfg).data)).serial_dropped == 11


PAT = SimConfig(kind="pattern", duration_s=10, rate_hz=400, data_len=534)


def test_pattern_passes_when_clean():
    rep = verify_pattern(decode_stream(*stream_and_index(simulate(PAT))))
    assert rep.passed and rep.received == rep.expected == 4000
    assert abs(rep.bytes_per_s - 556 * 400) < 0.01 * 556 * 400


def test_pattern_fails_on_drops():
    rep = verify_pattern(decode_stream(simulate(replace(PAT, serial_drop_runs=((100, 5),))).data))
    assert not rep.passed and rep.missing == 5 and rep.serial_dropped == 5


def test_pattern_fails_on_wrong_content_with_a_valid_crc():
    rep = verify_pattern(decode_stream(simulate(replace(PAT, bad_content_at=(77,))).data))
    assert not rep.passed and rep.bad_content == 1 and rep.crc_failures == 0


def test_pattern_fails_when_nothing_arrives():
    assert not verify_pattern(decode_stream(b"")).passed


# ---- serial drops: "increase over the log" ---------------------------------------------------

def test_drops_before_the_log_began_are_not_ours_even_with_a_hello_on_request():
    cfg = SimConfig(duration_s=20, initial_dropped_rig=5, hello_on_request_at_s=(8.0,))
    rep = account_loss(decode_stream(simulate(cfg).data))
    assert rep.serial_dropped == 0 and rep.receiver_boots == 1


def test_drops_during_the_log_are_counted_on_top_of_earlier_ones():
    cfg = SimConfig(duration_s=20, initial_dropped_rig=5, hello_on_request_at_s=(8.0,),
                    serial_drop_runs=((2000, 3),))
    rep = account_loss(decode_stream(simulate(cfg).data))
    assert rep.serial_dropped == 3 and rep.missing == 3 and rep.unexplained == 0


def test_board_reboot_with_a_lost_hello_counts_the_new_boots_drops_in_full():
    stream = b"".join([status_rec(100, 2), csi_rec(0, 100), status_rec(101, 4),
                        status_rec(0.5, 3), csi_rec(1, 0.6), status_rec(1.5, 6)])
    rep = account_loss(decode_stream(stream))
    assert rep.receiver_boots == 2 and rep.serial_dropped == 0 + 2 + 3 + 3


def test_counter_that_falls_within_a_boot_counts_as_a_restart():
    stream = b"".join([status_rec(1, 10), status_rec(2, 12), status_rec(3, 1), status_rec(4, 4)])
    assert account_loss(decode_stream(stream)).serial_dropped == 2 + 1 + 3


# ---- wire loss versus over-the-air loss -------------------------------------------------------

def _csi_stream(seqs, between=None, flip=None, bracket=True, device_time_s=None):
    """Rig records for the given sequence numbers; `between` maps a seq to bytes placed before it.

    With bracket (the default) a STATUS comes first and another last, so every gap is witnessed
    (the board's drop counter is known on both sides of it). `device_time_s` sets the rows' board time.
    """
    out = [status_rec(1, 0)] if bracket else []
    for seq in seqs:
        out.append((between or {}).get(seq, b""))
        rec = bytearray(csi_rec(seq, device_time_s))
        if flip and seq in flip:
            rec[flip[seq]] ^= 0x04
        out.append(bytes(rec))
    if bracket:
        out.append(status_rec(8, 0))
    return b"".join(out)


def test_record_with_a_flipped_version_byte_is_wire_loss_without_a_crc_failure():
    stream = _csi_stream(range(20), flip={10: 3})
    rep = account_loss(decode_stream(stream))
    assert rep.crc_failures == 0 and rep.bytes_skipped == 556
    assert rep.missing == 1 and rep.wire_lost == 1 and rep.over_air == 0 and rep.unexplained == 0


def test_corrupted_status_plus_a_genuine_over_the_air_loss():
    bad = bytearray(status_rec(5, 0)); bad[20] ^= 0x01
    stream = _csi_stream([s for s in range(20) if s != 10], between={11: bytes(bad)})
    rep = account_loss(decode_stream(stream))
    assert rep.bytes_skipped == 54 and rep.crc_failures == 1
    assert rep.wire_lost == 0 and rep.over_air == 1 and rep.unexplained == 0


def test_one_over_the_air_loss_and_one_corrupted_record_side_by_side_in_one_gap():
    stream = _csi_stream([s for s in range(20) if s != 10], flip={11: 30})
    rep = account_loss(decode_stream(stream))
    assert rep.gaps.tolist() == [[SAMPLE_CSI.tx_boot_id, 10, 2]]
    assert rep.wire_lost == 1 and rep.over_air == 1 and rep.unexplained == 0


def test_a_little_garbage_in_a_gap_is_not_a_lost_record():
    stream = _csi_stream([s for s in range(20) if s != 10], between={11: b"\x00\x01\x02" * 20})
    rep = account_loss(decode_stream(stream))
    assert rep.bytes_skipped == 60 and rep.wire_lost == 0 and rep.over_air == 1


def test_board_drops_with_no_matching_gap_are_unexplained():
    stream = status_rec(1, 0) + _csi_stream(range(20), bracket=False, device_time_s=1.5) + status_rec(2, 5)
    rep = account_loss(decode_stream(stream))
    assert rep.receiver_boots == 1
    assert rep.serial_dropped == 5 and rep.missing == 0
    assert rep.unexplained > 0 and rep.over_air == 0


# ---- the bound on wire_lost, and gaps no STATUS brackets ------------------------------------

def _closes(rep):
    return rep.missing == (rep.unwitnessed + rep.wire_lost + rep.over_air + rep.serial_dropped
                           - rep.unexplained)


def _rig_rec(seq, csi_len=128, src_class=0, device_time_s=None):
    """A CSI record whose total length is CSI_RECORD_OVERHEAD + csi_len (194 bytes for 128)."""
    rec = replace(SAMPLE_CSI, tx_seq=seq, csi_len=csi_len, csi=pattern_bytes(seq, csi_len), src_class=src_class)
    if device_time_s is not None:
        rec = replace(rec, cb_time_us=int(device_time_s * 1e6))
    return encode_record(T_CSI, rec.pack())


def _destroyed(raw):
    out = bytearray(raw)
    out[3] ^= 0x04                      # the version byte: the whole record becomes damage
    return bytes(out)


def _corrupt_status():
    bad = bytearray(status_rec(5, 0))
    bad[20] ^= 0x01
    return bytes(bad)


def _bracketed(*parts):
    return status_rec(1, 0) + b"".join(parts) + status_rec(8, 0)


def test_a_destroyed_status_and_a_little_garbage_in_a_gap_are_not_a_lost_194_byte_record():
    # 54 + 50 = 104 damaged bytes: nearest rounding of 104 / 194 gives 1, the bound floor(104 / 194) gives 0
    parts = [_rig_rec(s) for s in range(0, 10)] + [_corrupt_status(), b"\x00\x01\x02" * 16 + b"\x00\x01"]
    parts += [_rig_rec(s) for s in range(11, 20)]
    rep = account_loss(decode_stream(_bracketed(*parts)))
    assert rep.bytes_skipped == 104 and rep.missing == 1
    assert rep.wire_lost == 0 and rep.over_air == 1 and rep.unwitnessed == 0 and _closes(rep)


def test_a_gap_of_two_with_one_corrupted_record_and_junk_is_one_wire_loss_and_one_over_the_air():
    # 194 (destroyed record) + 54 (destroyed STATUS) + 60 garbage = 308 bytes: floor(308 / 194) = 1
    parts = [_rig_rec(s) for s in range(0, 10)] + [_corrupt_status(), b"\x00\x01\x02" * 20,
                                                     _destroyed(_rig_rec(11))]
    parts += [_rig_rec(s) for s in range(12, 20)]
    rep = account_loss(decode_stream(_bracketed(*parts)))
    assert rep.bytes_skipped == 308 and rep.gaps.tolist() == [[SAMPLE_CSI.tx_boot_id, 10, 2]]
    assert rep.wire_lost == 1 and rep.over_air == 1 and rep.unwitnessed == 0 and _closes(rep)


def test_a_destroyed_record_from_another_transmitter_is_counted_as_rig_wire_loss():
    # Documented behaviour, not the truth: the bound is not tight here. The 194 destroyed bytes are
    # another transmitter's record, the one rig packet really was lost over the air, yet damage of a
    # whole rig-record length is read as a rig record destroyed on the wire.
    parts = [_rig_rec(s) for s in range(0, 10)] + [_destroyed(_rig_rec(500, src_class=1))]
    parts += [_rig_rec(s) for s in range(11, 20)]
    rep = account_loss(decode_stream(_bracketed(*parts)))
    assert rep.bytes_skipped == 194 and rep.missing == 1
    assert rep.wire_lost == 1 and rep.over_air == 0 and rep.unwitnessed == 0 and _closes(rep)


def test_a_log_whose_last_status_is_destroyed_leaves_the_late_gap_unwitnessed():
    parts = [status_rec(1, 0)] + [csi_rec(s) for s in range(0, 5)] + [status_rec(7.5, 0)]
    parts += [csi_rec(s) for s in range(5, 10)] + [csi_rec(s) for s in range(13, 20)]
    parts += [_corrupt_status()]                    # would have said: 3 drops
    rep = account_loss(decode_stream(b"".join(parts)))
    assert rep.missing == 3 and rep.gaps.tolist() == [[SAMPLE_CSI.tx_boot_id, 10, 3]]
    assert rep.unwitnessed == 3 and rep.over_air == 0 and rep.serial_dropped == 0
    assert rep.wire_lost == 0 and rep.unexplained == 0 and _closes(rep)


def test_a_gap_before_the_first_status_is_unwitnessed():
    parts = [csi_rec(s) for s in range(0, 5)] + [csi_rec(s) for s in range(8, 12)] + [status_rec(8, 0)]
    rep = account_loss(decode_stream(b"".join(parts)))
    assert rep.missing == 3 and rep.unwitnessed == 3 and rep.over_air == 0 and _closes(rep)


def test_packets_lost_while_the_receiver_reboots_are_unwitnessed():
    parts = [status_rec(5, 0)] + [csi_rec(s, 6) for s in range(0, 5)] + [status_rec(7, 0),
             status_rec(0.5, 0)] + [csi_rec(s, 0.6) for s in range(9, 14)] + [status_rec(1.5, 0)]
    rep = account_loss(decode_stream(b"".join(parts)))
    assert rep.receiver_boots == 2 and rep.missing == 4
    assert rep.unwitnessed == 4 and rep.over_air == 0 and rep.wire_lost == 0 and _closes(rep)


def test_a_clean_bracketed_stream_has_nothing_unwitnessed():
    rep = account_loss(decode_stream(_csi_stream([s for s in range(20) if s != 10])))
    assert rep.missing == 1 and rep.unwitnessed == 0 and rep.over_air == 1 and _closes(rep)


def test_drops_inside_a_later_boot_are_witnessed_by_its_first_status():
    # the new boot's counter started at 0, so its first STATUS counts every drop since the reboot
    parts = [status_rec(5, 0)] + [csi_rec(s, 6) for s in range(0, 5)] + [status_rec(7, 0)]
    parts += [csi_rec(5, 0.2), status_rec(0.5, 3)] + [csi_rec(s, 0.6) for s in range(9, 13)] + [status_rec(1.5, 3)]
    rep = account_loss(decode_stream(b"".join(parts)))
    assert rep.receiver_boots == 2 and rep.missing == 3
    assert rep.serial_dropped == 3 and rep.unwitnessed == 0 and rep.over_air == 0 and rep.wire_lost == 0
    assert rep.unexplained == 0 and _closes(rep)


def test_drops_across_a_reboot_are_unwitnessed_and_also_in_serial_dropped():
    # The documented case: drops the board makes after a reboot but before the new boot's first LOGGED
    # packet fall in the gap across the reboot (unwitnessed) and are also in serial_dropped, so
    # unexplained is non-zero although nothing is wrong.
    parts = [status_rec(5, 0)] + [csi_rec(s, 6) for s in range(0, 5)] + [status_rec(7, 0), status_rec(0.5, 3)]
    parts += [csi_rec(s, 0.6) for s in range(8, 12)] + [status_rec(1.5, 3)]
    rep = account_loss(decode_stream(b"".join(parts)))
    assert rep.receiver_boots == 2 and rep.missing == 3
    assert rep.unwitnessed == 3 and rep.serial_dropped == 3 and rep.over_air == 0 and rep.unexplained == 3
    assert _closes(rep)


def test_a_log_with_no_status_reports_all_loss_as_unwitnessed():
    rep = account_loss(decode_stream(_csi_stream([s for s in range(20) if s != 10], bracket=False)))
    assert rep.missing == 1 and rep.unwitnessed == 1 and rep.over_air == 0 and rep.wire_lost == 0 and _closes(rep)


def test_unexplained_closes_the_account_too():
    stream = status_rec(1, 0) + _csi_stream(range(20), bracket=False, device_time_s=1.5) + status_rec(2, 5)
    rep = account_loss(decode_stream(stream))
    assert rep.receiver_boots == 1
    assert rep.unexplained > 0 and _closes(rep)


# ---- pattern verdict --------------------------------------------------------------------------

def _pattern_stream(counters, before=b"", sent=None, first_status=True):
    counters = list(counters)
    sent = len(counters) if sent is None else sent
    head = status_rec(0.5, 0, 0) if first_status else b""
    return (before + head + b"".join(pattern_rec(c, 1 + c * 0.001) for c in counters)
            + status_rec(5, 0, sent))


def test_pattern_with_a_witness_passes():
    rep = verify_pattern(decode_stream(_pattern_stream(range(100))))
    assert rep.passed and rep.first_counter == 0 and rep.board_sent == 100 and rep.bytes_skipped == 0


def test_pattern_that_does_not_start_at_zero_does_not_pass():
    rep = verify_pattern(decode_stream(_pattern_stream(range(50, 150))))
    assert not rep.passed and rep.first_counter == 50 and rep.missing == 0


def test_pattern_with_a_duplicate_does_not_pass():
    rep = verify_pattern(decode_stream(_pattern_stream(list(range(100)) + [40], sent=100)))
    assert not rep.passed and rep.duplicates == 1


def test_pattern_without_a_status_before_the_run_has_no_witness():
    rep = verify_pattern(decode_stream(_pattern_stream(range(100), first_status=False)))
    assert rep.board_sent == -1 and not rep.passed


def test_pattern_the_board_says_it_sent_more_than_arrived_at_the_end_does_not_pass():
    rep = verify_pattern(decode_stream(_pattern_stream(range(100), sent=103)))
    assert rep.missing == 0 and rep.board_sent == 103 and not rep.passed


def test_pattern_with_a_partial_record_before_the_run_still_passes():
    partial = pattern_rec(7)[200:]
    rep = verify_pattern(decode_stream(_pattern_stream(range(100), before=partial)))
    assert rep.passed and rep.bytes_skipped == 0


def test_pattern_damage_inside_the_run_does_not_pass_and_is_counted():
    stream = _pattern_stream(range(100))
    cut = len(status_rec(0.5)) + 50 * 556
    stream = stream[:cut] + b"\x00" * 7 + stream[cut:]
    rep = verify_pattern(decode_stream(stream))
    assert rep.bytes_skipped == 7 and not rep.passed
