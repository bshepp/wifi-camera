import sys
import threading
import time
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import pytest
import serial

from csi_rig.protocol import (Ack, Cmd, FrameReader, PatternRecord, Status, T_ACK, T_CMD, T_LOG, T_PATTERN,
                              T_STATUS, encode_record)
from csi_rig.rawlog import RawWriter, read_raw
from csi_rig import serial_link
from csi_rig.registry import KnownBoard
from csi_rig.serial_link import (BoardLink, LinkClosed, LinkTimeout, candidate_ports, crowded_ports, find_boards,
                                 open_board, port_of_board, unregistered_ports)
from csi_rig.testpattern import pattern_bytes
from tests.csi_fakes import (FailingCloseRaw, FakeBoard, FakeClock, FakeListed, FakeSerial, patch_listing,
                             patch_ports, wait_until)


REG7 = [KnownBoard("rx_a", "020000000001", 0x303A, 0x1001, "AA:BB:01")]


def test_candidate_ports_only_known_ids():
    ports = [FakeListed("COM3", 0x1546, 0x01A7), FakeListed("COM4", 0x1D50, 0x6089),
             FakeListed("COM7", 0x303A, 0x1001, "AA:BB:01"), FakeListed("COM8", None, None)]
    assert [x.device for x in candidate_ports(_list=lambda: ports, registry=REG7)] == ["COM7"]
    assert [x.device for x in candidate_ports(extra=["COM8"], _list=lambda: ports, registry=REG7)] == ["COM7", "COM8"]


TWO_ESP32 = [FakeListed("COM7", 0x303A, 0x1001, "AA:BB:01"), FakeListed("COM9", 0x303A, 0x1001, "FF:EE:02")]


def test_only_the_registered_port_among_two_same_id_ports_is_a_candidate():
    assert [p.device for p in candidate_ports(_list=lambda: TWO_ESP32, registry=REG7)] == ["COM7"]
    assert [p.device for p in unregistered_ports(_list=lambda: TWO_ESP32, registry=REG7)] == ["COM9"]


def test_a_registered_port_is_a_candidate_whatever_its_usb_ids():
    reg = [KnownBoard("bridge", "020000000009", 0x10C4, 0xEA60, "UART:01")]       # a UART-bridge board
    ports = [FakeListed("COM3", 0x10C4, 0xEA60, "UART:01"), FakeListed("COM4", 0x10C4, 0xEA60, "UART:99"),
             FakeListed("COM7", 0x303A, 0x1001, "AA:BB:01")]
    assert [p.device for p in candidate_ports(_list=lambda: ports, registry=reg)] == ["COM3"]
    assert [p.device for p in unregistered_ports(_list=lambda: ports, registry=reg)] == ["COM7"]


def test_find_boards_opens_only_the_registered_port():
    opened = []

    def opener(port, **kw):
        opened.append(port)
        raise serial.SerialException("busy")
    boards, skipped = find_boards(_open=opener, _list=lambda: TWO_ESP32, registry=REG7)
    assert opened == ["COM7"] and boards == []
    assert "COM7: could not open" in skipped[0]
    assert skipped[1] == ("COM9: not opened (unregistered 303a:1001 device, serial FF:EE:02); "
                          "name it with --port to open it")


def test_a_port_with_known_ids_and_no_serial_number_is_never_a_candidate():
    ports = [FakeListed("COM5", 0x303A, 0x1001, None), FakeListed("COM6", 0x303A, 0x1001, "")]
    reg = [KnownBoard("x", "000000000000", 0x303A, 0x1001, "")]
    assert candidate_ports(_list=lambda: ports, registry=reg) == []
    boards, skipped = find_boards(_open=lambda *a, **k: pytest.fail("opened"), _list=lambda: ports, registry=reg)
    assert boards == [] and "serial none" in skipped[0] and len(skipped) == 2


def test_a_named_unregistered_port_is_opened_and_not_listed_as_unopened():
    opened = []

    def opener(port, **kw):
        opened.append(port)
        raise serial.SerialException("busy")
    _, skipped = find_boards(extra=["COM9"], _open=opener, _list=lambda: TWO_ESP32, registry=REG7)
    assert opened == ["COM7", "COM9"] and not any("not opened" in line for line in skipped)


# ---- identity comes from the board's answer, not from its port ----
# Bridge chips often report the same USB serial number on every board, so several registered boards may
# share one USB identity. They are told apart by the MAC in their HELLO.

MAC_A, MAC_B, MAC_C, MAC_Z = (bytes.fromhex(h) for h in ("020000000001", "020000000002", "0200000000cc",
                                                         "0200000000ff"))
SHARED_REG = [KnownBoard("rx_a", MAC_A.hex(), 0x10C4, 0xEA60, "0001"),
              KnownBoard("rx_b", MAC_B.hex(), 0x10C4, 0xEA60, "0001")]


def _shared(*devices):
    return [FakeListed(d, 0x10C4, 0xEA60, "0001") for d in devices]


def _commands(written) -> list[str]:
    """The command lines the host wrote to a port."""
    return [Cmd.unpack(r.payload).line for r in FrameReader().feed(bytes(written)) if r.rtype == T_CMD]


def test_boards_sharing_a_usb_serial_are_all_asked_and_named_by_their_mac(monkeypatch, fake_rig):
    opened = patch_ports(monkeypatch, fake_rig, {"COM7": MAC_B, "COM8": MAC_A})
    patch_listing(monkeypatch, _shared("COM7", "COM8"))
    boards, skipped = find_boards(registry=SHARED_REG)
    assert [(b.port.device, b.name) for b in boards] == [("COM7", "rx_b"), ("COM8", "rx_a")]
    assert skipped == [] and sorted(opened) == ["COM7", "COM8"]


def test_more_ports_than_registered_boards_with_one_usb_identity_opens_none(monkeypatch, fake_rig):
    opened = patch_ports(monkeypatch, fake_rig, {"COM7": MAC_A, "COM8": MAC_B, "COM9": MAC_Z})
    patch_listing(monkeypatch, _shared("COM7", "COM8", "COM9"))
    assert candidate_ports(registry=SHARED_REG) == []
    assert [p.device for p in crowded_ports(registry=SHARED_REG)] == ["COM7", "COM8", "COM9"]
    boards, skipped = find_boards(registry=SHARED_REG)
    assert boards == [] and opened == {}
    assert len(skipped) == 3 and all("not opened" in line and "--port" in line for line in skipped)


def test_a_crowded_port_the_owner_names_is_opened_and_only_that_one(monkeypatch, fake_rig):
    opened = patch_ports(monkeypatch, fake_rig, {"COM7": MAC_A, "COM8": MAC_B, "COM9": MAC_Z})
    patch_listing(monkeypatch, _shared("COM7", "COM8", "COM9"))
    boards, skipped = find_boards(extra=["COM8"], registry=SHARED_REG)
    assert [(b.port.device, b.name) for b in boards] == [("COM8", "rx_b")] and list(opened) == ["COM8"]
    assert len(skipped) == 2 and not any("COM8" in line for line in skipped)


def test_a_registered_looking_port_with_another_board_on_it_gets_one_hello_and_is_dropped(monkeypatch, fake_rig):
    """A registered board is unplugged and a device of another project, with the same USB identity, is in."""
    reg = [KnownBoard("rx_a", MAC_A.hex(), 0x10C4, 0xEA60, "0001")]
    opened = patch_ports(monkeypatch, fake_rig, {"COM7": MAC_Z})
    patch_listing(monkeypatch, _shared("COM7"))
    boards, skipped = find_boards(registry=reg)
    assert boards == []
    assert len(skipped) == 1 and "0200000000ff" in skipped[0] and "not a registered board" in skipped[0]
    (ser,) = opened["COM7"]
    assert _commands(ser.written) == ["hello"]


def test_a_named_port_with_an_unregistered_board_is_returned_without_a_name(monkeypatch, fake_rig):
    patch_ports(monkeypatch, fake_rig, {"COM9": MAC_Z})
    boards, skipped = find_boards(extra=["COM9"], registry=SHARED_REG)
    assert [(b.port.device, b.name, b.hello.mac) for b in boards] == [("COM9", None, MAC_Z)] and skipped == []


def test_named_ports_may_be_given_as_any_iterable(monkeypatch, fake_rig):
    patch_ports(monkeypatch, fake_rig, {"COM9": MAC_Z})
    patch_listing(monkeypatch, [FakeListed("COM9", 0x303A, 0x1001, "ZZ")])
    boards, skipped = find_boards(extra=iter(["COM9"]), registry=SHARED_REG)
    assert [b.port.device for b in boards] == ["COM9"] and skipped == []       # named, so not "not opened"


def test_port_of_board_asks_only_the_ports_with_that_boards_usb_identity(monkeypatch, fake_rig):
    reg = SHARED_REG + [KnownBoard("tx", MAC_C.hex(), 0x303A, 0x1001, "AA:CC")]
    opened = patch_ports(monkeypatch, fake_rig, {"COM5": MAC_C, "COM7": MAC_B, "COM8": MAC_A})
    patch_listing(monkeypatch, [FakeListed("COM5", 0x303A, 0x1001, "AA:CC")] + _shared("COM7", "COM8"))
    assert port_of_board("rx_a", registry=reg) == "COM8"
    assert sorted(opened) == ["COM7", "COM8"]
    assert all(_commands(ser.written) == ["hello"] for sers in opened.values() for ser in sers)
    assert port_of_board("tx", registry=reg) == "COM5"


def test_port_of_board_says_why_it_cannot_find_a_board(monkeypatch, fake_rig):
    opened = patch_ports(monkeypatch, fake_rig, {"COM7": MAC_B, "COM8": MAC_A, "COM9": MAC_Z})
    patch_listing(monkeypatch, _shared("COM7"))
    with pytest.raises(LookupError, match="no board named 'nope'.*rx_a, rx_b"):
        port_of_board("nope", registry=SHARED_REG)
    with pytest.raises(LookupError, match="'rx_a'.*was not found.*COM7.*020000000002"):
        port_of_board("rx_a", registry=SHARED_REG)              # only rx_b is plugged in
    opened.clear()
    patch_listing(monkeypatch, _shared("COM7", "COM8", "COM9"))
    with pytest.raises(LookupError, match="--port"):
        port_of_board("rx_a", registry=SHARED_REG)              # three ports for two registered boards
    assert opened == {}


def test_crowding_compares_usb_serial_numbers_without_regard_to_case():
    reg = [KnownBoard("rx_a", MAC_A.hex(), 0x10C4, 0xEA60, "AbC")]
    ports = [FakeListed("COM7", 0x10C4, 0xEA60, "abc"), FakeListed("COM8", 0x10C4, 0xEA60, "ABC")]
    assert candidate_ports(_list=lambda: ports, registry=reg) == []
    assert [p.device for p in crowded_ports(_list=lambda: ports, registry=reg)] == ["COM7", "COM8"]


def test_one_crowded_usb_identity_does_not_hold_back_another():
    reg = SHARED_REG[:1] + [KnownBoard("tx", MAC_C.hex(), 0x303A, 0x1001, "AA:CC")]
    ports = _shared("COM7", "COM8") + [FakeListed("COM5", 0x303A, 0x1001, "AA:CC")]
    assert [p.device for p in candidate_ports(_list=lambda: ports, registry=reg)] == ["COM5"]
    assert [p.device for p in crowded_ports(_list=lambda: ports, registry=reg)] == ["COM7", "COM8"]


def test_open_board_returns_a_link_on_which_the_registered_mac_has_answered(monkeypatch, fake_rig):
    opened = patch_ports(monkeypatch, fake_rig, {"COM7": MAC_B, "COM8": MAC_A})
    patch_listing(monkeypatch, _shared("COM7", "COM8"))
    link = open_board("rx_a", registry=SHARED_REG)
    try:
        assert link.hello().mac == MAC_A
        assert [_commands(ser.written) for ser in opened["COM7"]] == [["hello"]]       # rx_b: asked, nothing more
        assert len(opened["COM8"]) == 2                                                 # asked, then opened for use
        assert _commands(opened["COM8"][1].written)[0] == "hello"                       # asked again on that link
    finally:
        link.close()


def test_open_board_refuses_a_port_that_answers_differently_once_opened_for_use(fake_rig):
    """The answer that found the port came from a link that was closed. A different device may be there now."""
    reg = [KnownBoard("rx_a", MAC_A.hex(), 0x10C4, 0xEA60, "0001")]
    answers = iter([MAC_A, MAC_Z])
    sers = []

    def opener(port, **kw):
        link = fake_rig.factory(mac=next(answers))(kw.get("raw"))
        sers.append(fake_rig._boards[-1][0])
        return link
    with pytest.raises(LookupError, match="0200000000ff.*nothing more sent"):
        open_board("rx_a", _open=opener, _list=lambda: _shared("COM7"), registry=reg)
    assert [_commands(ser.written) for ser in sers] == [["hello"], ["hello"]]
    wait_until(lambda: sers[1]._closed)


def test_a_test_cannot_open_a_real_serial_port():
    with pytest.raises(AssertionError, match="real serial port"):
        BoardLink.open("COM_NOT_A_REAL_PORT")


def test_the_default_listing_and_opener_are_looked_up_when_called(monkeypatch, fake_rig):
    """Tools that call find_boards() with no arguments must see a patched listing, never this machine's ports."""
    patch_ports(monkeypatch, fake_rig, {"COM7": MAC_A})
    patch_listing(monkeypatch, _shared("COM7"))
    boards, _ = find_boards(registry=[KnownBoard("rx_a", MAC_A.hex(), 0x10C4, 0xEA60, "0001")])
    assert [b.name for b in boards] == ["rx_a"]


def test_close_reports_a_reader_that_does_not_stop(monkeypatch, fake_serial):
    monkeypatch.setattr(serial_link, "JOIN_TIMEOUT_S", 0.05)
    release = threading.Event()
    blocking, inside = [False], threading.Event()
    real_read = fake_serial.read

    def read(n=1):
        if blocking[0]:
            inside.set()
            release.wait(2.0)
        return real_read(n)
    fake_serial.read = read
    link = BoardLink(fake_serial)
    blocking[0] = True
    assert inside.wait(2.0)                     # the reader is now stuck inside read()
    link.close()
    assert isinstance(link.error, TimeoutError) and "did not stop" in str(link.error)
    release.set()


def test_send_cmd_returns_matching_ack(board_link):
    assert board_link.send_cmd("ping").text == "pong"
    assert board_link.send_cmd("bogus").status == 1


def test_send_cmd_times_out(silent_link):
    t0 = time.monotonic()
    with pytest.raises(LinkTimeout):
        silent_link.send_cmd("ping", timeout=0.3)
    assert time.monotonic() - t0 < 1.0


def test_send_cmd_to_a_board_that_takes_no_bytes_times_out(fake_serial):
    def stuck(data):
        raise serial.SerialTimeoutException("Write timeout")
    fake_serial._on_write = stuck
    link = BoardLink(fake_serial)
    with pytest.raises(LinkTimeout):
        link.send_cmd("ping")
    link.close()


def test_open_gives_the_port_a_write_timeout(monkeypatch):
    seen = {}

    def fake_open(self):
        seen["timeout"] = self.write_timeout
        raise serial.SerialException("stop here")
    monkeypatch.setattr(serial.Serial, "open", fake_open)
    with pytest.raises(serial.SerialException):
        BoardLink.open("COM_FAKE")
    assert seen["timeout"] is not None and seen["timeout"] > 0


def test_every_byte_reaches_the_raw_log(tmp_path, fake_serial):
    fake_serial.inject(b"\x00\x01garbage" + encode_record(T_LOG, b"\x03hi"))
    link = BoardLink(fake_serial, raw=RawWriter(tmp_path / "rx")); wait_until(lambda: link.take_records()); link.close()
    assert read_raw(tmp_path / "rx")[0].tobytes() == fake_serial.everything_sent


def test_unplug_mid_stream(tmp_path, fake_serial):
    fake_serial.inject(b"x" * 5000); fake_serial.fail_after(3000)
    link = BoardLink(fake_serial, raw=RawWriter(tmp_path / "rx")); wait_until(lambda: link.closed)
    assert isinstance(link.error, serial.SerialException)
    raw, index = read_raw(tmp_path / "rx")
    assert len(raw) == 3000 and index["offset"][-1] < 3000
    del raw                                     # Windows keeps the file open while the memmap lives
    with pytest.raises(LinkClosed):
        link.send_cmd("ping")


def test_busy_port_is_skipped():
    def busy(port, **kw): raise serial.SerialException("Access is denied")
    boards, skipped = find_boards(extra=["COM9"], _open=busy, _list=lambda: [], registry=[])
    assert boards == [] and "COM9" in skipped[0] and "denied" in skipped[0]


def test_unmatched_ack_is_kept_and_matched_ack_is_not(fake_serial):
    link = BoardLink(fake_serial)
    stray = encode_record(T_ACK, Ack(999, 0, "stray").pack())
    fake_serial.inject(stray)
    records = wait_until(link.take_records)
    assert [r.rtype for r in records] == [T_ACK]
    assert link.take_records() == []
    link.close()


def test_matched_ack_does_not_appear_in_take_records(board_link):
    board_link.send_cmd("ping")
    assert board_link.take_records() == []


def test_hello_returns_the_reply_not_a_stale_record(fake_clock):
    ser = FakeSerial()
    board = FakeBoard(ser, clock=fake_clock)
    stale = board._hello.__class__(b"\xAA" * 6, 1, 9, 2, 8, 8, 1, "stale", "v0", 1)
    ser.inject(encode_record(1, stale.pack()))
    link = BoardLink(ser, clock=fake_clock)
    wait_until(lambda: link._hello_count)
    reply = link.hello()
    assert reply.mac == board._hello.mac and reply.build == "fake"
    link.close()


def test_command_numbers_wrap_after_65535(board_link):
    board_link._seq = 65534
    assert board_link.send_cmd("ping").cmd_seq == 65535
    assert board_link.send_cmd("ping").cmd_seq == 1


def test_close_twice_closes_the_raw_log(tmp_path, fake_serial):
    raw = RawWriter(tmp_path / "rx")
    link = BoardLink(fake_serial, raw=raw)
    link.close(); link.close()
    assert link.closed and link.error is None
    with pytest.raises(ValueError):             # writing to a closed file
        raw.write(b"x", 1, 1.0)
    with pytest.raises(LinkClosed):
        link.send_cmd("ping")


def test_raw_close_failure_on_port_loss_still_ends_the_link(fake_serial):
    raw = FailingCloseRaw()
    fake_serial.inject(b"x" * 100); fake_serial.fail_after(50)
    link = BoardLink(fake_serial, raw=raw)
    wait_until(lambda: link.closed)
    assert isinstance(link.error, serial.SerialException)   # the port failure is kept, not the close failure
    with pytest.raises(LinkClosed):
        link.send_cmd("ping")
    link.close()                                # must not raise either
    assert raw.close_calls >= 1


def test_raw_close_failure_alone_is_recorded(fake_serial):
    link = BoardLink(fake_serial, raw=FailingCloseRaw())
    link.close()                                # must not raise
    assert link.closed and isinstance(link.error, OSError)


def test_waiting_send_cmd_gets_linkclosed_when_port_dies(fake_serial):
    link = BoardLink(fake_serial, raw=FailingCloseRaw())
    threading.Timer(0.2, lambda: fake_serial.fail_after(0)).start()
    t0 = time.monotonic()
    with pytest.raises(LinkClosed):
        link.send_cmd("ping", timeout=10.0)
    assert time.monotonic() - t0 < 1.0
    link.close()


def test_arrival_stamps_follow_the_injected_clock(tmp_path, fake_serial):
    clock = FakeClock(5_000_000_000)
    link = BoardLink(fake_serial, raw=RawWriter(tmp_path / "rx"), clock=clock)
    fake_serial.inject(b"abc"); wait_until(lambda: fake_serial.everything_sent)
    link.close()
    raw, index = read_raw(tmp_path / "rx")
    assert index["mono_ns"][0] == 5_000_000_000
    del raw


def test_fake_board_streams_pattern_and_status_by_fake_time(fake_clock):
    ser = FakeSerial()
    FakeBoard(ser, clock=fake_clock)
    link = BoardLink(ser, clock=fake_clock)
    assert link.send_cmd("pattern start size=16 rate=10").status == 0
    fake_clock.advance(2.0)
    records = wait_until(lambda: link.take_records())
    link.close()
    patterns = [PatternRecord.unpack(r.payload) for r in records if r.rtype == T_PATTERN]
    assert [p.counter for p in patterns] == list(range(20))
    assert all(p.data == pattern_bytes(p.counter, 16) for p in patterns)
    assert len([r for r in records if r.rtype == T_STATUS]) == 2


def test_fake_board_drops_are_counted(fake_clock):
    ser = FakeSerial()
    FakeBoard(ser, drop_at=(3, 4), drop_above_rate=None, clock=fake_clock)
    link = BoardLink(ser, clock=fake_clock)
    link.send_cmd("pattern start size=8 rate=10")
    fake_clock.advance(1.0)
    records = wait_until(lambda: link.take_records())
    link.close()
    counters = [PatternRecord.unpack(r.payload).counter for r in records if r.rtype == T_PATTERN]
    status = [Status.unpack(r.payload) for r in records if r.rtype == T_STATUS][-1]
    assert counters == [0, 1, 2, 5, 6, 7, 8, 9] and status.dropped_rig == 2


def test_fake_board_drops_above_rate(fake_clock):
    ser = FakeSerial()
    FakeBoard(ser, drop_above_rate=50, clock=fake_clock)
    link = BoardLink(ser, clock=fake_clock)
    link.send_cmd("pattern start size=8 rate=100")
    fake_clock.advance(1.0)
    records = wait_until(lambda: link.take_records())
    link.close()
    counters = [PatternRecord.unpack(r.payload).counter for r in records if r.rtype == T_PATTERN]
    assert len(counters) == 90 and 9 not in counters and 99 not in counters


def test_a_paused_reader_reads_nothing_until_resumed(fake_serial):
    link = BoardLink(fake_serial)
    try:
        link.pause_reading()
        time.sleep(0.05)                    # a read already under way may still finish
        link.take_records()
        fake_serial.inject(encode_record(T_LOG, b"\x03while paused"))
        time.sleep(0.1)
        assert link.take_records() == [] and fake_serial.in_waiting > 0
        link.resume_reading()
        wait_until(lambda: [r for r in link.take_records() if r.rtype == T_LOG])
    finally:
        link.close()


def test_bytes_waiting_counts_what_the_paused_reader_has_not_taken(fake_serial):
    link = BoardLink(fake_serial)
    try:
        link.pause_reading()
        time.sleep(0.05)                    # a read already under way may still finish
        link.take_records()
        record = encode_record(T_LOG, b"\x03while paused")
        fake_serial.inject(record)
        assert link.bytes_waiting() == len(record)
        link.resume_reading()
        wait_until(lambda: link.bytes_waiting() == 0)
    finally:
        link.close()


def test_close_works_while_the_reader_is_paused(fake_serial):
    link = BoardLink(fake_serial)
    link.pause_reading()
    link.close()
    assert link.closed and link.error is None
