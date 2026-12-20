"""Host side of the board's serial port: which ports may be opened, and one open link.

Port safety: this machine is shared with other projects' serial devices (GPS
receivers, software radios, other ESP32s). USB ids alone are never enough: every
ESP32 with native USB has the ids in KNOWN_USB_IDS. A port is opened only if it is
registered (registry.py: ids plus USB serial number, added with `board register`,
whatever its ids), or the owner named it. Ports with ids in KNOWN_USB_IDS that are
not registered are reported and left alone. Nothing is written to any
other port, and a port that is busy is skipped, not retried.

BoardLink logs every byte exactly as read, to the raw log, before anything
decodes it.
"""
import threading
import time
from dataclasses import dataclass
from typing import Iterable

import serial
import serial.tools.list_ports

from csi_rig.protocol import (Ack, Cmd, FrameReader, Hello, ProtocolError, Record, T_ACK, T_CMD,
                              T_HELLO, encode_record)
from csi_rig.rawlog import RawWriter
from csi_rig.registry import KnownBoard, is_registered, load_registry

KNOWN_USB_IDS: set[tuple[int, int]] = {(0x303A, 0x1001)}     # Espressif USB Serial/JTAG
READ_TIMEOUT_S = 0.05
JOIN_TIMEOUT_S = 2.0                # how long close() waits for the reader thread


class LinkTimeout(TimeoutError):
    pass


class LinkClosed(ConnectionError):
    pass


@dataclass
class PortInfo:
    device: str
    vid: int | None
    pid: int | None
    serial_number: str | None
    description: str


def all_ports(_list=serial.tools.list_ports.comports) -> list[PortInfo]:
    """Every port the system lists. Opens nothing."""
    return [PortInfo(p.device, p.vid, p.pid, p.serial_number, p.description or "") for p in _list()]


def _known_ids(p: PortInfo) -> bool:
    return (p.vid, p.pid) in KNOWN_USB_IDS


def candidate_ports(extra: Iterable[str] = (), _list=serial.tools.list_ports.comports,
                    registry: list[KnownBoard] | None = None) -> list[PortInfo]:
    """Every listed port that is registered, then the ports the owner named. Nothing else.

    The registry match (ids and USB serial number) is the test; KNOWN_USB_IDS does not gate it, so a
    registered UART-bridge board is found.
    """
    registry = load_registry() if registry is None else registry
    listed = all_ports(_list)
    out = [p for p in listed if is_registered(p.vid, p.pid, p.serial_number, registry)]
    for name in extra:
        if any(p.device.upper() == name.upper() for p in out):
            continue
        match = next((p for p in listed if p.device.upper() == name.upper()), None)
        out.append(match or PortInfo(name, None, None, None, "named by owner"))
    return out


def unregistered_ports(_list=serial.tools.list_ports.comports,
                       registry: list[KnownBoard] | None = None) -> list[PortInfo]:
    """Ports with known USB ids that are not registered. Opens nothing."""
    registry = load_registry() if registry is None else registry
    return [p for p in all_ports(_list)
            if _known_ids(p) and not is_registered(p.vid, p.pid, p.serial_number, registry)]


class BoardLink:
    """One open port. Every byte read goes to the raw log first.

    Records accumulate until take_records() is called; anything that runs for long must drain them.
    """

    def __init__(self, ser, raw: RawWriter | None = None, clock=time.monotonic_ns, wall=time.time):
        self._ser, self._raw, self._clock, self._wall = ser, raw, clock, wall
        ser.timeout = READ_TIMEOUT_S
        self._cond = threading.Condition()
        self._write_lock = threading.Lock()
        self._frames = FrameReader()
        self._records: list[Record] = []
        self._pending: dict[int, Ack | None] = {}       # cmd_seq -> ACK once it arrives
        self._seq = 0
        self._hello_count = 0
        self._last_hello: Hello | None = None
        self._stop = False
        self.closed = False
        self.error: Exception | None = None
        self._thread = threading.Thread(target=self._read_loop, name="csi-reader", daemon=True)
        self._thread.start()

    @classmethod
    def open(cls, port: str, baud: int = 3_000_000, raw: RawWriter | None = None) -> "BoardLink":
        ser = serial.Serial()
        ser.port, ser.baudrate = port, baud
        ser.dtr = ser.rts = False       # held low before opening, so opening does not reset the board
        ser.open()
        return cls(ser, raw)

    def _read_loop(self) -> None:
        try:
            while not self._stop:
                data = self._ser.read(self._ser.in_waiting or 1)
                mono_ns, wall = self._clock(), self._wall()
                if not data:
                    continue
                if self._raw is not None:
                    self._raw.write(data, mono_ns, wall)
                self._dispatch(self._frames.feed(data))
        except Exception as exc:        # SerialException, OSError, or anything else: never escapes the thread
            self.error = exc
        finally:
            self._close_raw()
            with self._cond:
                self.closed = True
                self._cond.notify_all()

    def _close_raw(self) -> None:
        """Close the raw log; a failure is recorded in error and never raised."""
        if self._raw is None:
            return
        try:
            self._raw.close()
        except Exception as exc:
            self.error = self.error or exc

    def _dispatch(self, records: list[Record]) -> None:
        with self._cond:
            for rec in records:
                if rec.rtype == T_ACK:
                    try:
                        ack = Ack.unpack(rec.payload)
                    except ProtocolError:
                        ack = None
                    if ack is not None and self._pending.get(ack.cmd_seq, False) is None:
                        self._pending[ack.cmd_seq] = ack
                        continue
                elif rec.rtype == T_HELLO:
                    try:
                        self._last_hello = Hello.unpack(rec.payload)
                        self._hello_count += 1
                    except ProtocolError:
                        pass
                self._records.append(rec)
            self._cond.notify_all()

    def send_cmd(self, line: str, timeout: float = 2.0) -> Ack:
        with self._cond:
            if self.closed:
                raise LinkClosed("link is closed") from self.error
            self._seq = self._seq % 65535 + 1
            seq = self._seq
            self._pending[seq] = None
        try:
            try:
                with self._write_lock:
                    self._ser.write(encode_record(T_CMD, Cmd(seq, line).pack()))
            except (serial.SerialException, OSError) as exc:
                raise LinkClosed(f"write failed: {exc}") from exc
            with self._cond:
                self._cond.wait_for(lambda: self._pending[seq] is not None or self.closed, timeout)
                ack = self._pending[seq]
                if ack is not None:
                    return ack
                if self.closed:
                    raise LinkClosed("link closed while waiting for ACK") from self.error
                raise LinkTimeout(f"no ACK for {line!r} within {timeout} s")
        finally:
            with self._cond:
                self._pending.pop(seq, None)

    def hello(self, timeout: float = 2.0) -> Hello:
        deadline = time.monotonic() + timeout
        with self._cond:
            before = self._hello_count
        self.send_cmd("hello", timeout)
        with self._cond:
            self._cond.wait_for(lambda: self._hello_count > before or self.closed,
                                max(0.0, deadline - time.monotonic()))
            if self._hello_count > before:
                return self._last_hello
            if self.closed:
                raise LinkClosed("link closed while waiting for HELLO") from self.error
            raise LinkTimeout(f"no HELLO record within {timeout} s")

    def take_records(self) -> list[Record]:
        with self._cond:
            out, self._records = self._records, []
        return out

    def close(self) -> None:
        self._stop = True
        self._thread.join(timeout=JOIN_TIMEOUT_S)
        if self._thread.is_alive():
            self.error = self.error or TimeoutError("reader thread did not stop")
        try:
            self._ser.close()
        except (serial.SerialException, OSError):
            pass                        # the port is already gone
        if not self._thread.is_alive():     # never close the log under a reader that may still write
            self._close_raw()
        with self._cond:
            self.closed = True
            self._cond.notify_all()


def find_boards(extra: Iterable[str] = (), _open=BoardLink.open, _list=serial.tools.list_ports.comports,
                registry: list[KnownBoard] | None = None) -> tuple[list[tuple[PortInfo, Hello]], list[str]]:
    """Ask each candidate port for HELLO. Returns the boards found and one line per port skipped.

    Ports with known USB ids that are not registered are listed as skipped and never opened.
    """
    registry = load_registry() if registry is None else registry
    boards: list[tuple[PortInfo, Hello]] = []
    skipped: list[str] = []
    for info in candidate_ports(extra, _list, registry):
        try:
            link = _open(info.device)
        except (serial.SerialException, OSError) as exc:
            skipped.append(f"{info.device}: could not open ({exc})")
            continue
        try:
            boards.append((info, link.hello()))
        except (LinkTimeout, LinkClosed) as exc:
            skipped.append(f"{info.device}: no HELLO ({exc})")
        finally:
            link.close()
    named = {name.upper() for name in extra}
    for info in unregistered_ports(_list, registry):
        if info.device.upper() in named:
            continue                    # the owner named it, so it was opened above
        skipped.append(f"{info.device}: not opened (unregistered {info.vid:04x}:{info.pid:04x} device, "
                       f"serial {info.serial_number or 'none'}); name it with --port to open it")
    return boards, skipped
