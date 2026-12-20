import sys
import threading
import time
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import pytest
import serial

from csi_rig.protocol import Ack, PatternRecord, Status, T_ACK, T_LOG, T_PATTERN, T_STATUS, encode_record
from csi_rig.rawlog import RawWriter, read_raw
from csi_rig import serial_link
from csi_rig.registry import KnownBoard
from csi_rig.serial_link import (BoardLink, LinkClosed, LinkTimeout, candidate_ports, find_boards,
                                 unregistered_ports)
from csi_rig.testpattern import pattern_bytes
from tests.csi_fakes import FailingCloseRaw, FakeBoard, FakeClock, FakeListed, FakeSerial, wait_until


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
