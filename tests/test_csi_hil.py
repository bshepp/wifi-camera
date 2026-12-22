"""Tests against a real board, selected with --csi-port. Skipped without it."""
import time

import numpy as np
import pytest

from csi_rig import protocol
from csi_rig.accounting import verify_pattern
from csi_rig.decode import decode_file
from csi_rig.protocol import Cmd, PatternRecord, Status, T_ACK, T_CMD, T_PATTERN, T_STATUS, encode_record
from csi_rig.rawlog import RawWriter
from csi_rig.serial_link import BoardLink, LinkTimeout
from csi_rig.testpattern import pattern_bytes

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
    # dropped_rig counts since boot, and an earlier test may have made the board drop: an idle board drops nothing more
    assert 4 <= len(st) <= 6 and len({s.dropped_rig for s in st}) == 1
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


def last_status(link):
    """Ask for a STATUS and return the newest one that came before its ACK."""
    link.take_records()
    assert link.send_cmd("status").status == 0
    return [Status.unpack(r.payload) for r in link.take_records() if r.rtype == T_STATUS][-1]


def collect_pattern(link, size, rate, seconds):
    """Start the pattern, let it run for `seconds`, stop it, and return the PatternRecords that came."""
    link.take_records()
    try:
        assert link.send_cmd(f"pattern start size={size} rate={rate}").status == 0
        time.sleep(seconds)
    finally:
        assert link.send_cmd("pattern stop").status == 0
    time.sleep(0.3)         # what was queued before the stop is still on its way
    return [PatternRecord.unpack(r.payload) for r in link.take_records() if r.rtype == T_PATTERN]


def test_pattern_matches_python_on_the_wire(link):
    recs = collect_pattern(link, size=8, rate=10, seconds=1.0)
    assert len(recs) >= 5 and all(r.data == pattern_bytes(r.counter, 8) for r in recs)
    assert recs[0].counter == 0


def test_pattern_rate_and_continuity(link):
    recs = collect_pattern(link, size=534, rate=400, seconds=5.0)
    counters = [r.counter for r in recs]
    assert abs(len(recs) - 2000) <= 40 and counters == list(range(counters[0], counters[0] + len(recs)))
    assert all(len(r.data) == 534 and r.data == pattern_bytes(r.counter, 534) for r in recs)


def test_pattern_refuses_bad_arguments(link):
    try:
        assert link.send_cmd("pattern start size=2000 rate=10").status == 2
        assert link.send_cmd("pattern start size=0 rate=10").status == 2
        assert link.send_cmd("pattern start size=8 rate=0").status == 2
        assert link.send_cmd("pattern start size=8 rate=4001").status == 2
        assert link.send_cmd("pattern start size=8").status == 2
        assert link.send_cmd("pattern start size=8 rate=ten").status == 2
        assert link.send_cmd("pattern bogus").status == 2
        assert link.send_cmd("pattern start size=8 rate=10").status == 0
        assert link.send_cmd("pattern start size=8 rate=10").status == 3
    finally:
        assert link.send_cmd("pattern stop").status == 0
    assert link.send_cmd("pattern start size=1012 rate=1").status == 0      # the largest size and the lowest rate
    assert link.send_cmd("pattern stop").status == 0


def test_counter_restarts_at_zero_and_pattern_sent_keeps_counting(link):
    first = collect_pattern(link, size=8, rate=50, seconds=0.5)
    sent_after_first = last_status(link).pattern_sent
    second = collect_pattern(link, size=8, rate=50, seconds=0.5)
    assert first[0].counter == 0 and second[0].counter == 0
    assert last_status(link).pattern_sent == sent_after_first + len(second)     # idle board: nothing dropped


def test_reboot_stops_a_running_pattern(link):
    try:
        assert link.send_cmd("pattern start size=534 rate=400").status == 0
        reboot_and_wait(link)
        link.take_records()
        time.sleep(1.5)
        records = link.take_records()
        assert not [r for r in records if r.rtype == T_PATTERN]
        assert last_status(link).pattern_sent == 0
    finally:
        link.send_cmd("pattern stop")


def test_commands_are_answered_under_the_heaviest_load(link):
    before = last_status(link).dropped_rig
    try:
        assert link.send_cmd("pattern start size=1012 rate=4000").status == 0
        time.sleep(2.0)
        assert link.send_cmd("pattern stop").status == 0        # within the link's normal command timeout (2 s)
    finally:
        link.send_cmd("pattern stop")
    time.sleep(0.5)
    assert last_status(link).dropped_rig > before       # 4 MB/s does not fit the link: the loss is counted


def drops_seen_by_host(rep):
    """Records the board made and the host never saw: gaps in the counters plus the tail. The pattern's own
    counter and the board's `pattern_sent` must agree, so this is comparable with the board's `dropped_rig`."""
    assert rep.board_sent >= 0 and rep.first_counter == 0 and rep.duplicates == 0
    # The second term: records generated after the last one that arrived are never a gap in `missing`; at an
    # overload the run ends with the ring full, so the last records are dropped and no later record shows it.
    return rep.missing + (rep.board_sent - (rep.first_counter + rep.expected))


def finish_run(link, stem):
    """Stop the pattern, take the final STATUS, close the link and decode the raw file. Returns (report, decoded)."""
    try:
        link.resume_reading()
        stop_ack = link.send_cmd("pattern stop")
        time.sleep(0.5)
        assert stop_ack.status == 0
        assert link.send_cmd("status").status == 0                          # a STATUS after the run
        link.take_records()
    finally:
        link.close()
    d = decode_file(stem)
    return verify_pattern(d), d


def overload_run(port, tmp_path, size, rate, seconds):
    """Run the pattern for `seconds` with the reader never paused, at a load above what the link carries."""
    stem = tmp_path / "board"
    link = BoardLink.open(port, raw=RawWriter(stem))
    try:
        assert link.send_cmd("status").status == 0                          # a STATUS before the run
        assert link.send_cmd(f"pattern start size={size} rate={rate}").status == 0
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(0.25)
            link.take_records()                                             # the raw file has them; keep memory flat
    except BaseException:
        link.resume_reading()
        link.send_cmd("pattern stop")
        link.close()
        raise
    return finish_run(link, stem)


# The load is above what the link carries (about 800 records/s of this size), so the board's ring overflows for
# the whole run and drops are certain. Every drop must be counted by the board and none may hide in the file.
def test_overload_is_counted_not_hidden(csi_port, tmp_path):
    rep, d = overload_run(csi_port, tmp_path, size=1012, rate=1500, seconds=5.0)
    drops_counted_by_board = int(d.status["dropped_rig"][-1] - d.status["dropped_rig"][0])
    assert drops_seen_by_host(rep) > 0 and drops_seen_by_host(rep) == drops_counted_by_board
    assert rep.bad_content == 0


HOST_STALL_LIMIT_BYTES = 4 * 2**20


# "Stall" here means Windows itself stops reading from the board: the program stops reading, Windows' receive
# buffer for the port fills, and the driver stops taking data from the USB endpoint, so the board's transmit
# side blocks. That stop is the one thing a host stall adds to an overload; it is where the unfixed firmware lost
# bytes, at most such stops at this load (1012 B x 1500/s) and at few of them at 534 B x 400/s. So this is the
# heaviest load. Each overflow doubles Windows' buffer (3 x 2^k bytes) until the board is unplugged and plugged
# in again (measured 2026-12-21: about 96 KB after plug-in, 25 MB by the end of the day), which doubles the time
# and kernel memory the next run needs. Hence the limit: when Windows has held more than 4 MB and is still
# taking data, the test gives up and skips, after stopping the pattern. Each passing run therefore leaves the
# buffer twice as large; replug the board to reset it.
def test_host_stall_is_counted_not_hidden(csi_port, tmp_path):
    stem = tmp_path / "board"
    link = BoardLink.open(csi_port, raw=RawWriter(stem))
    too_big = False
    try:
        assert link.send_cmd("status").status == 0                          # a STATUS before the run
        assert link.send_cmd("pattern start size=1012 rate=1500").status == 0
        time.sleep(2.0)
        link.take_records()
        link.pause_reading()
        last, same_since = -1, time.monotonic()
        while True:
            time.sleep(0.25)
            held = link.bytes_waiting()
            now = time.monotonic()
            if held != last:
                last, same_since = held, now
            elif now - same_since >= 1.0:
                time.sleep(1.0)                          # Windows has stopped reading: the stall has reached the board
                break
            if held > HOST_STALL_LIMIT_BYTES:
                too_big = True
                break
        link.resume_reading()
        if not too_big:
            deadline = time.monotonic() + 60
            while link.bytes_waiting() >= 65536 and time.monotonic() < deadline:
                time.sleep(0.1)
            time.sleep(2.0)
            link.take_records()
    except BaseException:
        link.resume_reading()
        link.send_cmd("pattern stop")
        link.close()
        raise
    if too_big:
        link.send_cmd("pattern stop")
        link.close()
        pytest.skip("Windows is holding more than 4 MB for this port without pushing back, so a stall cannot reach "
                    "the board. Unplug the board and plug it in again to reset Windows' buffer, then run this test "
                    "again.")
    rep, d = finish_run(link, stem)
    drops_counted_by_board = int(d.status["dropped_rig"][-1] - d.status["dropped_rig"][0])
    assert drops_seen_by_host(rep) > 0 and drops_seen_by_host(rep) == drops_counted_by_board
    assert rep.bad_content == 0


def two_producer_run(port, tmp_path, size, rate, seconds):
    """Run the pattern while `status` commands are sent back to back, so the command task queues a STATUS and
    an ACK while the pattern task is producing. Returns (pattern report, decoded log, ACK statuses, board drops)."""
    stem = tmp_path / "board"
    link = BoardLink.open(port, raw=RawWriter(stem))
    statuses = []
    try:
        assert link.send_cmd("status").status == 0                          # a STATUS before the run
        assert link.send_cmd(f"pattern start size={size} rate={rate}").status == 0
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            statuses.append(link.send_cmd("status").status)
            link.take_records()                                             # the raw file has them; keep memory flat
    finally:
        stop_ack = link.send_cmd("pattern stop")
        time.sleep(0.5)
    try:
        assert stop_ack.status == 0
        assert link.send_cmd("status").status == 0                          # a STATUS after the run
        link.take_records()
    finally:
        link.close()
    d = decode_file(stem)
    board_dropped = int(d.status["dropped_rig"][-1] - d.status["dropped_rig"][0])
    return verify_pattern(d), d, statuses, board_dropped


TWO_PRODUCER_RATE = 600             # below what the link carries, so the ring never fills and commands run fast
TWO_PRODUCER_SECONDS = 10


def test_two_producers_never_send_an_unfinished_record(csi_port, tmp_path):
    rep, d, statuses, board_dropped = two_producer_run(csi_port, tmp_path, size=1012, rate=TWO_PRODUCER_RATE,
                                                       seconds=TWO_PRODUCER_SECONDS)
    assert rep.crc_failures == 0 and rep.bytes_skipped == 0 and rep.bad_content == 0
    assert statuses and all(s in (0, 3) for s in statuses)
    assert statuses.count(0) >= 0.9 * len(statuses)
    assert drops_seen_by_host(rep) == board_dropped     # drops are allowed, and every one is counted by the board
