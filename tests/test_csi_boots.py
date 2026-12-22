"""Boot detection from hand-made streams, so these tests do not depend on the simulator."""
import sys
from dataclasses import replace
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import numpy as np

from csi_rig.boots import REBOOT_FALL_US, BoardBoots, board_boots
from csi_rig.decode import decode_stream
from csi_rig.protocol import T_CSI, T_HELLO, T_STATUS, Hello, Status, encode_record
from tests.csi_helpers import SAMPLE_CSI

HELLO = Hello(b"\x24\x6f\x28\x00\x00\x01", 1, 1, 301, 4, 2, 1, "t", "v6.1.1", 0xB0070001)
STATUS = Status(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)


def hello(boot_id=0xB0070001):
    return encode_record(T_HELLO, replace(HELLO, boot_id=boot_id).pack())


def status(t_s):
    return encode_record(T_STATUS, replace(STATUS, device_time_us=int(t_s * 1e6)).pack())


def csi(t_s, rx_us=0):
    return encode_record(T_CSI, replace(SAMPLE_CSI, cb_time_us=int(t_s * 1e6), rx_timestamp_us=rx_us % 2**32).pack())


def boots_of(*records):
    """Returns (BoardBoots, byte offset of each record)."""
    offsets, at = [], 0
    for r in records:
        offsets.append(at); at += len(r)
    return board_boots(decode_stream(b"".join(records))), offsets


def test_no_hello_at_all_is_one_boot():
    b, _ = boots_of(status(1), csi(1.1), status(2), csi(2.1))
    assert b.count == 1 and list(b.starts) == [0]


def test_empty_decode_is_one_boot():
    assert board_boots(decode_stream(b"")).count == 1


def test_hello_on_request_mid_boot_is_one_boot():
    b, _ = boots_of(hello(), status(1), status(2), hello(), status(3), csi(3.1))
    assert b.count == 1


def test_first_hello_ever_seen_among_rising_status_is_one_boot():
    b, _ = boots_of(status(1), hello(), status(2), status(3))
    assert b.count == 1


def test_reboot_announced_by_a_new_boot_id_starts_at_the_hello():
    b, off = boots_of(hello(1), status(100), status(101), hello(2), status(0.5), status(1.5))
    assert b.count == 2 and int(b.starts[1]) == off[3]


def test_reboot_with_lost_hello_starts_at_the_first_record_of_the_new_boot():
    b, off = boots_of(hello(1), status(499), status(500), csi(0.2), status(1.2))
    assert b.count == 2 and int(b.starts[1]) == off[3]


def test_hello_then_falling_time_is_one_boundary_at_the_hello():
    b, off = boots_of(status(499), status(500), hello(7), status(0.2), status(1.2))
    assert b.count == 2 and int(b.starts[1]) == off[2]
    # and the HELLO's boot_id is the new boot's: a repeat of it starts nothing
    b2, _ = boots_of(status(499), status(500), hello(7), status(0.2), hello(7), status(1.2))
    assert b2.count == 2


def test_reboot_above_2_pow_31_in_the_32_bit_clock_is_two_boots():
    t = 2**31 / 1e6 + 100               # 32-bit rx_timestamp_us is above 2**31 here
    b, off = boots_of(csi(t, int(t * 1e6)), csi(t + 0.005, int((t + 0.005) * 1e6)),
                      csi(0.3, 300_000), csi(0.305, 305_000))
    assert b.count == 2 and int(b.starts[1]) == off[2]


def test_rx_timestamp_wrapping_through_2_pow_32_is_one_boot():
    t = 2**32 / 1e6 - 0.01
    recs = [csi(t + 0.005 * i, int((t + 0.005 * i) * 1e6)) for i in range(6)]
    d = decode_stream(b"".join(recs))
    assert d.csi_meta["rx_timestamp_us"][0] > 2**31 > d.csi_meta["rx_timestamp_us"][-1]
    assert board_boots(d).count == 1


def test_small_fall_is_jitter_not_a_reboot():
    b, _ = boots_of(status(10), status(10 - REBOOT_FALL_US / 1e6), status(11))
    assert b.count == 1


def test_two_reboots_are_found_and_the_first_small_time_after_a_hello_starts_nothing():
    b, _ = boots_of(hello(1), status(300), hello(2), status(0.1), status(5.1), status(0.2), status(1.2))
    assert b.count == 3


def test_index_of_and_slices_on_a_csi_table_spanning_two_boots():
    d = decode_stream(b"".join([hello(1), csi(500), csi(500.005), csi(500.01), hello(2), csi(0.1), csi(0.105)]))
    b = board_boots(d)
    assert b.count == 2
    assert list(b.index_of(d.csi_meta["raw_offset"])) == [0, 0, 0, 1, 1]
    assert b.slices(d.csi_meta["raw_offset"]) == [slice(0, 3), slice(3, 5)]
    assert b.slices(np.zeros(0, dtype=np.uint64)) == []
    assert BoardBoots(np.array([0], dtype=np.uint64)).slices(np.array([5, 9], dtype=np.uint64)) == [slice(0, 2)]


def test_on_request_hello_before_a_reboot_with_a_lost_hello_is_not_the_boundary():
    b, off = boots_of(hello(1), status(100), status(101), hello(1), status(0.3), status(1.3), hello(2), status(2.3))
    assert b.count == 2 and int(b.starts[1]) == off[4]
