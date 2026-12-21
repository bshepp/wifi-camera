"""Tests against a real board, selected with --csi-port. Skipped without it."""
import time

import numpy as np
import pytest

from csi_rig import protocol
from csi_rig.protocol import Cmd, Status, T_ACK, T_CMD, T_STATUS, encode_record
from csi_rig.serial_link import BoardLink, LinkTimeout

pytestmark = pytest.mark.hil


def test_hello_identifies_a_c5(link):
    h = link.hello()
    assert h.proto_version == 1 and h.chip_model == protocol.CHIP_ESP32C5
    assert h.flash_mb == 8 and h.psram_mb == 8 and h.mac != bytes(6)
    assert h.idf_version.startswith("v6.1.1") and h.fw_version == 0x00010000


def test_open_does_not_reset(csi_port):
    ids = []
    for _ in range(2):
        l = BoardLink.open(csi_port)
        try:
            ids.append(l.hello().boot_id)
        finally:
            l.close()
    assert ids[0] == ids[1]


def test_ping_and_unknown(link):
    assert (link.send_cmd("ping").status, link.send_cmd("ping").text) == (0, "pong")
    assert link.send_cmd("frobnicate").status == 1


def test_status_once_a_second(link):
    link.take_records()
    time.sleep(5.2)
    st = [Status.unpack(r.payload) for r in link.take_records() if r.rtype == T_STATUS]
    assert 4 <= len(st) <= 6 and all(s.dropped_rig == 0 for s in st)
    steps = np.diff([s.device_time_us for s in st])
    assert np.all(np.abs(steps - 1e6) < 5e4)


def test_garbled_command_is_ignored(link, raw_write):
    bad = bytearray(encode_record(T_CMD, Cmd(999, "ping").pack()))
    bad[-1] ^= 0xFF
    raw_write(bytes(bad))
    time.sleep(0.5)
    assert not [r for r in link.take_records() if r.rtype == T_ACK]
    assert link.send_cmd("ping").status == 0


def test_reboot_gives_a_new_boot_id(link):
    first = link.hello().boot_id
    assert link.send_cmd("reboot").status == 0
    # The port stays listed across the reset, so nothing on the host side marks it: ask until the boot_id
    # changes. The board needs about 2.2 s to boot; a command written meanwhile is answered afterwards.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            if link.hello(timeout=1).boot_id != first:
                return
        except LinkTimeout:
            pass
    pytest.fail("the boot_id did not change within 10 s of the reboot")


def test_status_and_hello_queue_their_record_before_the_ack(link):
    # The records are dispatched in stream order, so a record that came before the ACK is already collected
    # when send_cmd returns. A periodic STATUS can come by chance; 20 rounds cannot all be that.
    for _ in range(20):
        link.take_records()
        assert link.send_cmd("status").status == 0
        assert [r for r in link.take_records() if r.rtype == T_STATUS]
    for _ in range(5):
        link.take_records()
        assert link.send_cmd("hello").status == 0
        assert [r for r in link.take_records() if r.rtype == protocol.T_HELLO]


RING_BYTES = 64 * 1024              # the out ring in firmware/main/out.c
STATUS_RECORD = protocol.FRAME_OVERHEAD + 44
MAX_RECORD = protocol.FRAME_OVERHEAD + protocol.MAX_PAYLOAD


def test_queue_high_water_on_an_idle_board(link):
    link.take_records()
    assert link.send_cmd("status").status == 0
    st = [Status.unpack(r.payload) for r in link.take_records() if r.rtype == T_STATUS][-1]
    # At least the record just sent (a STATUS record) was once in the ring. An idle board has only HELLO,
    # STATUS and ACK records, a few at a time and none larger than the largest record: far under half the ring.
    # (Half the ring is 32,768, where a free-space reading taken from a NOSPLIT ring starts.)
    assert STATUS_RECORD <= st.queue_high_water <= 4 * MAX_RECORD < RING_BYTES // 2
