"""What happened to every packet: loss accounting for CSI streams and the serial soak verdict.

Two kinds of number appear in a report. Evidence is counted directly from the log and is exact
(``missing``, ``unwitnessed``, ``crc_failures``, ``unpack_failures``, ``bytes_skipped``), except
``serial_dropped``, which is exact only as the increase of the board's counter between STATUS records:
drops after a boot's last STATUS are not in it. Attributions are bounds: ``wire_lost`` is an upper
bound on the rig packets destroyed on the wire, so ``over_air`` is exact when ``wire_lost`` is 0 and
every board drop lies in a witnessed gap, and otherwise a lower bound
(``over_air + wire_lost`` is the upper). Missing packets in gaps no STATUS brackets cannot be split
between the air and the board; they are reported as ``unwitnessed``. ``unexplained`` is non-zero when
the board reported more drops than there are gaps to hold them (or, with nothing wrong, when drops
were made after a reboot but before the boot's first logged packet: they are also in the unwitnessed
gap across it); it is 0 for a split that is wrong, too. It is never hidden.
"""
from dataclasses import dataclass

import numpy as np

from csi_rig.boots import board_boots
from csi_rig.decode import Decoded
from csi_rig.protocol import CSI_RECORD_OVERHEAD, PATTERN_RECORD_OVERHEAD


@dataclass
class LossReport:
    sent: int                   # from sequence numbers: first to last logged, per sender boot
    logged: int
    missing: int
    duplicates: int
    out_of_order: int
    serial_dropped: int         # increase over the log of STATUS dropped_rig, between STATUS records only
    crc_failures: int           # d.frame.crc_failures (evidence, whole log)
    unpack_failures: int        # d.unpack_failures (evidence, whole log)
    bytes_skipped: int          # d.damage[:, 1].sum() (evidence, whole log)
    wire_lost: int              # UPPER bound on rig packets destroyed on the wire (see _split_gaps); exact only
                                # if the sole damage inside the gaps is destroyed rig records of their length
    unwitnessed: int            # missing packets in gaps no STATUS brackets: not split, exact as a count
    over_air: int               # max(remaining - serial_dropped, 0), remaining = missing - unwitnessed - wire_lost.
                                # Exact when wire_lost == 0 and every board drop lies in a witnessed gap, else a
                                # LOWER bound; over_air + wire_lost is the upper
    unexplained: int            # max(serial_dropped - remaining, 0); missing == unwitnessed + wire_lost
                                # + over_air + serial_dropped - unexplained. 0 does NOT show the split is right:
                                # only that the board did not report more drops than there are witnessed gaps.
                                # It can be non-zero with nothing wrong: drops after a reboot but before the new
                                # boot's first logged packet are in the unwitnessed gap across it AND in serial_dropped
    sender_boots: int
    receiver_boots: int
    gaps: np.ndarray            # shape (n, 3): tx_boot_id, first missing tx_seq, run length


@dataclass
class PatternReport:
    received: int
    first_counter: int          # lowest counter received; -1 if none
    expected: int               # highest - lowest + 1; 0 if none
    missing: int
    duplicates: int
    bad_content: int
    crc_failures: int           # whole log, for information only: not part of `passed`
    bytes_skipped: int          # damage bytes within the run of pattern records
    serial_dropped: int
    board_sent: int             # increase over the log of pattern_sent; -1 if no witness
    duration_s: float
    bytes_per_s: float
    passed: bool


def _counter_increase(d: Decoded, column: str) -> int:
    """Increase over the log of a cumulative STATUS counter (dropped_rig, pattern_sent).

    The first STATUS row adds 0 if it is in board boot 0 (the board may have been running before
    the log began, so its count so far is not ours), otherwise its value. Each later row adds
    ``cur - prev`` if it is in the same boot as the previous row and ``cur >= prev``, otherwise
    ``cur`` (the counter restarted). No STATUS rows: 0.
    """
    status = d.status
    if not len(status):
        return 0
    cur = status[column].astype(np.int64)
    boot = board_boots(d).index_of(status["raw_offset"])
    add = np.empty(len(cur), dtype=np.int64)
    add[0] = 0 if boot[0] == 0 else cur[0]
    same = (boot[1:] == boot[:-1]) & (cur[1:] >= cur[:-1])
    add[1:] = np.where(same, cur[1:] - cur[:-1], cur[1:])
    return int(add.sum())


def _split_gaps(d: Decoded, rig: np.ndarray) -> tuple[int, int]:
    """(unwitnessed, wire_lost) from the damage inside each sequence gap.

    A gap is two consecutive distinct tx_seq a < b of one sender boot with run = b - a - 1 packets
    missing; its stream interval runs from the first logged row with seq a to the first logged row
    with seq b. It is WITNESSED when both rows lie in the same receiver boot k, a STATUS of boot k
    lies at or after the later row, and EITHER k > 0 (the boot began inside the log, so its counter
    started from 0 and its first STATUS counts everything since the boot began) OR a STATUS of boot
    0 lies at or before the earlier row (boot 0's counter may have been running before the log, so
    only the increase between STATUS records is ours). Only then is the board's drop counter known
    on both sides, so the gap can be split between the air and the board. A gap between rows of
    different receiver boots is not witnessed. The run of a gap that is not witnessed is counted in
    ``unwitnessed`` and contributes nothing to the wire loss. A log with no STATUS records has every
    gap unwitnessed.

    Not hidden: drops a board makes after a reboot but before that boot's first LOGGED packet fall
    in the gap across the reboot (unwitnessed) and are also in ``serial_dropped``, so ``unexplained``
    can then be non-zero without anything being wrong.

    A witnessed gap contributes min(run, B // L). B is the total size of the damage runs inside
    its interval and L the shorter of the record lengths of its two neighbours
    (CSI_RECORD_OVERHEAD + csi_len). A destroyed rig record turns exactly its own length into
    damage, so, provided every destroyed rig record is at least as long as the shorter neighbour,
    no more than B // L rig records can have been destroyed there.

    The result is therefore an UPPER bound on the rig packets destroyed on the wire. It is exact
    when the only damage inside a gap is destroyed rig records of the neighbours' length. Damage
    from anything else in the same gap (a destroyed record from another transmitter, STATUS
    records, garbage) is counted as rig loss once it adds up to a whole record length. So the
    over-the-air figure that follows is exact when the wire loss is 0 AND every board drop lies in
    a witnessed gap, and otherwise a lower bound, with over_air + wire_lost the upper.
    """
    if not len(rig):
        return 0, 0
    boots = board_boots(d)
    st_off = d.status["raw_offset"].astype(np.int64)
    st_boot = boots.index_of(st_off)
    first_st = np.full(boots.count, np.iinfo(np.int64).max, dtype=np.int64)
    last_st = np.full(boots.count, -1, dtype=np.int64)
    np.minimum.at(first_st, st_boot, st_off)
    np.maximum.at(last_st, st_boot, st_off)
    rig_boot = boots.index_of(rig["raw_offset"])
    d_off = d.damage[:, 0]
    d_cum = np.concatenate(([0], np.cumsum(d.damage[:, 1])))
    unwitnessed = wire = 0
    for boot in np.unique(rig["tx_boot_id"]):
        mask = rig["tx_boot_id"] == boot
        rows, row_boot = rig[mask], rig_boot[mask]
        seqs, first = np.unique(rows["tx_seq"].astype(np.int64), return_index=True)
        step = np.diff(seqs)
        for i in np.flatnonzero(step > 1):
            ia, ib = first[i], first[i + 1]
            a, b = rows[ia], rows[ib]
            run = int(step[i]) - 1
            lo, hi = sorted((int(a["raw_offset"]), int(b["raw_offset"])))
            k = int(row_boot[ia])
            if not (row_boot[ia] == row_boot[ib] and last_st[k] >= hi and (k > 0 or first_st[k] <= lo)):
                unwitnessed += run
                continue
            inside = int(d_cum[np.searchsorted(d_off, hi, "left")] - d_cum[np.searchsorted(d_off, lo, "left")])
            length = CSI_RECORD_OVERHEAD + min(int(a["csi_len"]), int(b["csi_len"]))
            wire += min(run, inside // length)
    return unwitnessed, wire


def account_loss(d: Decoded) -> LossReport:
    rig = d.csi_meta[d.csi_meta["src_class"] == 0]
    boots = rig["tx_boot_id"].astype(np.int64)
    seqs = rig["tx_seq"].astype(np.int64)
    serial_dropped = _counter_increase(d, "dropped_rig")

    sent = logged = out_of_order = 0
    gaps = []
    boot_ids = np.unique(boots)
    for boot in boot_ids:
        s = seqs[boots == boot]
        distinct = np.unique(s)
        sent += int(distinct[-1] - distinct[0]) + 1
        logged += len(distinct)
        first = np.zeros(len(s), dtype=bool)
        first[np.unique(s, return_index=True)[1]] = True
        seen_max = np.maximum.accumulate(s)
        out_of_order += int(np.count_nonzero(first[1:] & (s[1:] < seen_max[:-1])))
        step = np.diff(distinct)
        for i in np.flatnonzero(step > 1):
            gaps.append((int(boot), int(distinct[i]) + 1, int(step[i]) - 1))
    missing = sent - logged
    unwitnessed, wire_lost = _split_gaps(d, rig)
    remaining = missing - unwitnessed - wire_lost
    return LossReport(
        sent=sent, logged=logged, missing=missing, duplicates=len(rig) - logged,
        out_of_order=out_of_order, serial_dropped=serial_dropped,
        crc_failures=d.frame.crc_failures, unpack_failures=d.unpack_failures,
        bytes_skipped=int(d.damage[:, 1].sum()), wire_lost=wire_lost, unwitnessed=unwitnessed,
        over_air=max(remaining - serial_dropped, 0),
        unexplained=max(serial_dropped - remaining, 0),
        sender_boots=len(boot_ids), receiver_boots=board_boots(d).count,
        gaps=np.array(gaps, dtype=np.int64).reshape(-1, 3))


def verify_pattern(d: Decoded) -> PatternReport:
    p = d.pattern
    received = len(p)
    serial_dropped = _counter_increase(d, "dropped_rig")
    board_sent = -1
    bytes_skipped = 0
    if received:
        counters = p["counter"].astype(np.int64)
        distinct = len(np.unique(counters))
        first_counter = int(counters.min())
        expected = int(counters.max()) - first_counter + 1
        arrivals = p["arrival_mono_ns"]
        duration_s = float(arrivals.max() - arrivals.min()) / 1e9
        total_bytes = int(p["data_len"].astype(np.int64).sum()) + PATTERN_RECORD_OVERHEAD * received
        bytes_per_s = total_bytes / duration_s if duration_s > 0 else 0.0
        first_off = int(p["raw_offset"].min())
        last = int(p["raw_offset"].argmax())
        last_end = int(p["raw_offset"][last]) + PATTERN_RECORD_OVERHEAD + int(p["data_len"][last])
        within = (d.damage[:, 0] >= first_off) & (d.damage[:, 0] < last_end)
        bytes_skipped = int(d.damage[within, 1].sum())
        st_off = d.status["raw_offset"]
        if np.any(st_off < first_off) and np.any(st_off >= last_end):
            board_sent = _counter_increase(d, "pattern_sent")
    else:
        distinct = expected = 0
        first_counter = -1
        duration_s = bytes_per_s = 0.0
    missing = expected - distinct
    duplicates = received - distinct
    bad_content = int(np.count_nonzero(~p["data_ok"]))
    passed = (received > 0 and first_counter == 0 and missing == 0 and duplicates == 0
              and bad_content == 0 and bytes_skipped == 0 and serial_dropped == 0
              and board_sent == received)
    return PatternReport(
        received=received, first_counter=first_counter, expected=expected, missing=missing,
        duplicates=duplicates, bad_content=bad_content, crc_failures=d.frame.crc_failures,
        bytes_skipped=bytes_skipped, serial_dropped=serial_dropped, board_sent=board_sent,
        duration_s=duration_s, bytes_per_s=bytes_per_s, passed=passed)
