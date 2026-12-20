"""Test doubles for csi_rig: an in-memory serial port, a scripted board, a fake clock."""
import threading
import time

import serial

from csi_rig.protocol import (Ack, Cmd, FrameReader, Hello, PatternRecord, Status, T_ACK, T_CMD,
                              T_HELLO, T_PATTERN, T_STATUS, encode_record)
from csi_rig.testpattern import pattern_bytes

NS_PER_S = 1_000_000_000


class FakeClock:
    """Fake time in nanoseconds. Pass it as BoardLink(clock=...) and to FakeBoard."""

    def __init__(self, start_ns: int = 1_000_000_000):
        self._now = start_ns
        self._lock = threading.Lock()

    @property
    def now_ns(self) -> int:
        with self._lock:
            return self._now

    def __call__(self) -> int:
        return self.now_ns

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._now += round(seconds * NS_PER_S)


class FakeListed:
    """Stands in for one entry of serial.tools.list_ports.comports()."""

    def __init__(self, device, vid=None, pid=None, serial_number=None, description=""):
        self.device, self.vid, self.pid = device, vid, pid
        self.serial_number, self.description = serial_number, description


class FailingCloseRaw:
    """A raw-log stand-in whose close() fails, as on a failing disk."""

    def __init__(self):
        self.close_calls = 0

    def write(self, data, mono_ns, wall):
        pass

    def close(self):
        self.close_calls += 1
        raise OSError("disk error on close")


class FakeSerial:
    """The part of a pyserial port that BoardLink uses, in memory."""

    def __init__(self):
        self.timeout = None
        self.written = bytearray()          # everything the host wrote
        self.everything_sent = b""          # everything delivered to the reader so far
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._fail_at: int | None = None
        self._closed = False
        self._on_write = None               # set by FakeBoard
        self._pump = None                   # set by FakeBoard: queue whatever is due

    def inject(self, data: bytes) -> None:
        with self._lock:
            self._buf += data

    def fail_after(self, n_bytes: int) -> None:
        with self._lock:
            self._fail_at = n_bytes

    @property
    def in_waiting(self) -> int:
        if self._pump:
            self._pump()
        with self._lock:
            return len(self._buf)

    def read(self, n: int = 1) -> bytes:
        if self._pump:
            self._pump()
        with self._lock:
            if self._closed:
                raise serial.SerialException("port is closed")
            delivered = len(self.everything_sent)
            if self._fail_at is not None and delivered >= self._fail_at:
                raise serial.SerialException("device disconnected")
            limit = n if self._fail_at is None else min(n, self._fail_at - delivered)
            out = bytes(self._buf[:limit])
            del self._buf[:limit]
            self.everything_sent += out
        if not out:
            time.sleep(0.002)               # a real read would wait out its timeout
        return out

    def write(self, data: bytes) -> int:
        with self._lock:
            if self._closed:
                raise serial.SerialException("port is closed")
            self.written += data
        if self._on_write:
            self._on_write(bytes(data))
        return len(data)

    def close(self) -> None:
        with self._lock:
            self._closed = True


class FakeBoard:
    """Answers commands, sends one STATUS per fake second from boot, and streams PATTERN once started.

    Records are delivered by read() up to the fake clock's time. STATUS pattern_sent counts every pattern
    record generated, dropped ones included. A counter listed in drop_at is skipped and counted in STATUS
    dropped_rig. With drop_above_rate=N, whenever the pattern rate is above N every tenth counter
    (9, 19, 29, ...) is skipped and counted the same way. dropped_before starts dropped_rig at that value
    (drops from before the log began). With clamp_size=N, `pattern start` takes any size but records are
    at most N bytes: a board that ignores the size it was asked for. From silent_loss_from on, records are generated and counted in
    pattern_sent but never reach the wire and are not counted as drops: loss the board does not know about.
    """
    PATTERN_SIZE = 64

    def __init__(self, ser: FakeSerial, rate_hz: float = 200, drop_at=(), drop_above_rate=None,
                 clock: FakeClock | None = None, rate_scale: float = 1.0,
                 dropped_before: int = 0, silent_loss_from: int | None = None,
                 clamp_size: int | None = None, mac: bytes = b"\x02\x00\x00\x00\x00\x01"):
        self.ser, self.clock = ser, clock or FakeClock()
        self.rate_hz, self.size = rate_hz, self.PATTERN_SIZE
        self.drop_at, self.drop_above_rate = set(drop_at), drop_above_rate
        self.rate_scale = rate_scale        # delivers at rate_hz * rate_scale, with an unbroken counter
        self.silent_loss_from = silent_loss_from
        self.clamp_size = clamp_size        # a board that ignores or clamps size= in `pattern start`
        self.dropped_rig, self.pattern_sent, self.records_sent = dropped_before, 0, 0
        self._boot_ns = self.clock.now_ns
        self._running = False
        self._counter = self._k = 0
        self._start_ns = 0
        self._status_ns = self._boot_ns + NS_PER_S
        self._lock = threading.RLock()
        self._frames = FrameReader()
        self._hello = Hello(mac, 1, 9, 2, 8, 8, 1, "fake", "v6.1.1", 0xFA4EB0A7)
        ser._on_write, ser._pump = self._on_write, self.service

    def _emit(self, rtype: int, payload: bytes) -> None:
        self.ser.inject(encode_record(rtype, payload))
        self.records_sent += 1

    def _dev_us(self, ns: int) -> int:
        return (ns - self._boot_ns) // 1000

    def _next_pattern_ns(self) -> int:
        return self._start_ns + round((self._k + 1) * NS_PER_S / (self.rate_hz * self.rate_scale))

    def service(self) -> None:
        """Queue every record due up to the fake clock's present, in time order."""
        with self._lock:
            now = self.clock.now_ns
            while True:
                t_pat = self._next_pattern_ns() if self._running else float("inf")
                t_stat = self._status_ns
                if min(t_pat, t_stat) > now:
                    return
                if t_pat <= t_stat:
                    self._pattern_due(t_pat)
                else:
                    self._status_due(t_stat)

    def _pattern_due(self, due_ns: int) -> None:
        c = self._counter
        self._counter, self._k = c + 1, self._k + 1
        self.pattern_sent += 1
        if self.silent_loss_from is not None and c >= self.silent_loss_from:
            return
        skip = c in self.drop_at or (self.drop_above_rate is not None
                                     and self.rate_hz > self.drop_above_rate and c % 10 == 9)
        if skip:
            self.dropped_rig += 1
            return
        data = pattern_bytes(c, self.size)
        self._emit(T_PATTERN, PatternRecord(c, self._dev_us(due_ns), data).pack())

    def _status_due(self, due_ns: int) -> None:
        self._status_ns += NS_PER_S
        self._emit_status(due_ns)

    def _emit_status(self, at_ns: int) -> None:
        uptime_s = (at_ns - self._boot_ns) // NS_PER_S
        self._emit(T_STATUS, Status(self._dev_us(at_ns), uptime_s, 0, 0, self.records_sent, self.dropped_rig,
                                    0, 0, 200_000, 4000, self.pattern_sent).pack())

    def _on_write(self, data: bytes) -> None:
        with self._lock:
            self.service()                  # earlier records first
            for rec in self._frames.feed(data):
                if rec.rtype == T_CMD:
                    cmd = Cmd.unpack(rec.payload)
                    self._answer(cmd.cmd_seq, cmd.line.split())

    def _ack(self, seq: int, status: int, text: str) -> None:
        self._emit(T_ACK, Ack(seq, status, text).pack())

    def _answer(self, seq: int, words: list[str]) -> None:
        if words == ["hello"]:
            self._emit(T_HELLO, self._hello.pack())
            self._ack(seq, 0, "ok")
        elif words == ["status"]:
            self._emit_status(self.clock.now_ns)
            self._ack(seq, 0, "ok")
        elif words == ["ping"]:
            self._ack(seq, 0, "pong")
        elif words[:2] == ["pattern", "start"]:
            self._pattern_start(seq, words[2:])
        elif words == ["pattern", "stop"]:
            self._running = False
            self._ack(seq, 0, "ok")
        else:
            self._ack(seq, 1, "unknown command")

    def _pattern_start(self, seq: int, args: list[str]) -> None:
        try:
            opts = dict(a.split("=", 1) for a in args)
            size, rate = int(opts.get("size", self.size)), float(opts.get("rate", self.rate_hz))
            if not 0 < size <= 1012 or rate <= 0:
                raise ValueError
        except ValueError:
            self._ack(seq, 2, "bad value")
            return
        self.size, self.rate_hz = (size if self.clamp_size is None else min(size, self.clamp_size)), rate
        self._counter = self._k = 0
        self._start_ns = self.clock.now_ns
        self._running = True
        self._ack(seq, 0, "ok")


def wait_until(pred, timeout: float = 2.0):
    """Poll until pred() is truthy and return its value; fail the test after timeout."""
    deadline = time.monotonic() + timeout
    while True:
        value = pred()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError("condition not met within %.1f s" % timeout)
        time.sleep(0.002)


class FakeRig:
    """A shared fake clock plus every fake board linked to it, so sleeping advances them all.

    sleep() moves the clock in steps of at most STEP_S and, after each step, waits until every open
    link has read and logged all the bytes its board queued. Arrival stamps are taken at read time, so
    this keeps them spread across the run instead of piling up at its end.
    """
    STEP_S = 0.01

    def __init__(self):
        self.clock = FakeClock()
        self._boards = []                   # (serial, board, raw, link)

    def factory(self, unplug_after_bytes=None, **faults):
        """Return a link_factory(raw) backed by a FakeBoard; faults go to FakeBoard."""
        from csi_rig.serial_link import BoardLink

        def link_factory(raw):
            ser = FakeSerial()
            board = FakeBoard(ser, clock=self.clock, **faults)
            if unplug_after_bytes is not None:
                ser.fail_after(unplug_after_bytes)
            link = BoardLink(ser, raw, clock=self.clock)
            self._boards.append((ser, board, raw, link))
            return link
        link_factory.sleep = self.sleep
        return link_factory

    def sleep(self, seconds: float) -> None:
        steps = max(1, -(-round(seconds * 1e6) // round(self.STEP_S * 1e6)))
        for _ in range(steps):
            self.clock.advance(seconds / steps)
            for ser, board, raw, link in self._boards:
                if not link.closed:
                    board.service()
                    wait_until(lambda: link.closed or self._drained(ser, raw), timeout=5.0)

    @staticmethod
    def _drained(ser, raw) -> bool:
        return ser.in_waiting == 0 and (raw is None or raw.bytes_written == len(ser.everything_sent))


def patch_link(monkeypatch, factory) -> None:
    """Make csi_rig.soak and csi_rig.board open ports through factory and sleep on its fake clock."""
    from csi_rig import board, soak
    from csi_rig.serial_link import BoardLink
    monkeypatch.setattr(BoardLink, "open", lambda port, baud=3_000_000, raw=None: factory(raw))
    monkeypatch.setattr(soak, "SLEEP", factory.sleep)
    monkeypatch.setattr(board, "SLEEP", factory.sleep)


def patch_ports(monkeypatch, rig: "FakeRig", macs: dict) -> dict:
    """Make BoardLink.open(port) reach a fake board whose MAC is macs[port]; any other port cannot be opened.

    Returns what was opened: {port: [the FakeSerial of each open, in order]}, so a test can see which
    ports were touched and exactly what was written to each.
    """
    from csi_rig import board, soak
    from csi_rig.serial_link import BoardLink
    opened: dict = {}

    def open_port(port, baud=3_000_000, raw=None):
        if port not in macs:
            raise serial.SerialException(f"could not open port {port!r}")
        link = rig.factory(mac=macs[port])(raw)
        opened.setdefault(port, []).append(rig._boards[-1][0])
        return link
    monkeypatch.setattr(BoardLink, "open", open_port)
    monkeypatch.setattr(soak, "SLEEP", rig.sleep)
    monkeypatch.setattr(board, "SLEEP", rig.sleep)
    return opened


def patch_listing(monkeypatch, ports: list) -> None:
    """Make the system's port listing return these FakeListed ports, for every tool that lists ports."""
    import serial.tools.list_ports
    monkeypatch.setattr(serial.tools.list_ports, "comports", lambda: list(ports))
