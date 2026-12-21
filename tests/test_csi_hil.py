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


def reboot_and_wait(link):
    """Restart the board and return once its new boot has answered a hello (fails after 10 s)."""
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


def test_reboot_gives_a_new_boot_id(link):
    reboot_and_wait(link)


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


DEFAULT_SETTINGS = "role=idle;band=2g;channel=6;mode=ht20;named="


def settings_of(link):
    """Send get and return the text of the SETTINGS record that came before its ACK."""
    link.take_records()
    assert link.send_cmd("get").status == 0
    texts = [r.payload.decode("ascii") for r in link.take_records() if r.rtype == protocol.T_SETTINGS]
    assert texts, "no SETTINGS record followed get"
    return texts[-1]


def test_defaults_and_round_trip(link):
    link.send_cmd("set role=idle band=2g channel=6 mode=ht20 named=")
    assert settings_of(link) == DEFAULT_SETTINGS
    assert link.send_cmd("set channel=11 mode=he20").status == 0
    assert "channel=11;mode=he20" in settings_of(link)
    link.send_cmd("set channel=6 mode=ht20")


def test_bad_values_change_nothing(link):
    before = settings_of(link)
    for line in ("set channel=14", "set band=5g channel=52", "set mode=vht80", "set colour=blue",
                 "set channel=1 mode=bogus", "set named=zz:zz"):
        link.take_records()
        assert link.send_cmd(line).status == 2
        assert not [r for r in link.take_records() if r.rtype == protocol.T_SETTINGS]
    assert settings_of(link) == before


def test_five_ghz_accepts_only_non_dfs(link):
    try:
        for ch in (36, 40, 44, 48, 149, 153, 157, 161, 165):
            assert link.send_cmd(f"set band=5g channel={ch}").status == 0
    finally:
        link.send_cmd("set band=2g channel=6")


def test_settings_survive_a_reboot(link):
    try:
        assert link.send_cmd("set channel=3 named=aa:bb:cc:dd:ee:ff").status == 0
        reboot_and_wait(link)
        text = settings_of(link)
        assert "channel=3" in text and "named=aa:bb:cc:dd:ee:ff" in text
    finally:
        link.send_cmd("set channel=6 named=")
