"""Host side of the board's serial port: which ports may be opened, and one open link.

Port safety: this machine is shared with other projects' serial devices (GPS
receivers, software radios, other ESP32s). USB ids alone are never enough: every
ESP32 with native USB has the ids in KNOWN_USB_IDS. A port is opened only if the
owner named it, or its USB ids and serial number match a registered board
(registry.py, added with `board register`, whatever its ids). Ports with ids in
KNOWN_USB_IDS that are not registered are reported and left alone. Nothing is
written to any other port, and a port that is busy is skipped, not retried.

Which board is on a port is decided by asking it: the MAC in its HELLO, looked up
in the registry. The USB serial number cannot decide that, because bridge chips
often report the same one on every board. Two consequences are enforced here:

- A port opened because it matches the registry is sent `hello` and nothing else.
  If the MAC that answers is not a registered board, the port is closed and
  reported, and no tool uses it.
- If more listed ports share a USB identity than there are registered boards with
  that identity, at least one of them is not a rig board and nothing but opening
  them could say which. None of them is opened until the owner names it.

What this cannot prevent: a device of another project that shares a registered
board's USB identity, plugged in while that board is away, is opened and sent one
`hello` before it is dropped.

BoardLink logs every byte exactly as read, to the raw log, before anything
decodes it.
"""
import threading
import time
from dataclasses import dataclass
from typing import Iterable, NamedTuple

import serial
import serial.tools.list_ports

from csi_rig.protocol import (Ack, Cmd, FrameReader, Hello, ProtocolError, Record, T_ACK, T_CMD,
                              T_HELLO, encode_record)
from csi_rig.rawlog import RawWriter
from csi_rig.registry import (KnownBoard, boards_with_identity, find_by_mac, is_registered, load_registry,
                              require_board)

KNOWN_USB_IDS: set[tuple[int, int]] = {(0x303A, 0x1001)}     # Espressif USB Serial/JTAG
READ_TIMEOUT_S = 0.05
WRITE_TIMEOUT_S = 2.0               # a board that takes no bytes must not hang the host (see BoardLink.open)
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


def _comports():
    """The system's port listing, looked up when called so that tests can replace it."""
    return serial.tools.list_ports.comports()


def _open_port(port: str, **kw) -> "BoardLink":
    """BoardLink.open, looked up when called so that tests can replace it."""
    return BoardLink.open(port, **kw)


def all_ports(_list=_comports) -> list[PortInfo]:
    """Every port the system lists. Opens nothing."""
    return [PortInfo(p.device, p.vid, p.pid, p.serial_number, p.description or "") for p in _list()]


def _known_ids(p: PortInfo) -> bool:
    return (p.vid, p.pid) in KNOWN_USB_IDS


def _usb_identity(vid, pid, serial_number) -> tuple:
    return vid, pid, (serial_number or "").lower()


def _crowded(listed: list[PortInfo], registry: list[KnownBoard]) -> list[PortInfo]:
    """Of these ports, the registered-looking ones that outnumber the boards registered with their USB identity."""
    matching = [p for p in listed if is_registered(p.vid, p.pid, p.serial_number, registry)]
    out = []
    for p in matching:
        identity = _usb_identity(p.vid, p.pid, p.serial_number)
        ports = sum(_usb_identity(q.vid, q.pid, q.serial_number) == identity for q in matching)
        if ports > len(boards_with_identity(p.vid, p.pid, p.serial_number, registry)):
            out.append(p)
    return out


def crowded_ports(_list=_comports, registry: list[KnownBoard] | None = None) -> list[PortInfo]:
    """Ports that match registered boards but outnumber them, so one of them is not a rig board. Opens nothing.

    Several boards may share one USB identity. If more listed ports have an identity than there are
    registered boards with it, nothing but opening them could say which is the stranger, so none of
    them is opened unless the owner names it.
    """
    registry = load_registry() if registry is None else registry
    return _crowded(all_ports(_list), registry)


def candidate_ports(extra: Iterable[str] = (), _list=_comports,
                    registry: list[KnownBoard] | None = None) -> list[PortInfo]:
    """Every listed port that may be opened: those matching a registered board, then those the owner named.

    The registry match (ids and USB serial number) is the test; KNOWN_USB_IDS does not gate it, so a
    registered UART-bridge board is found. Crowded ports (see crowded_ports) are left out unless named.
    A match says the port may be asked who it is, not which board is on it.
    """
    registry = load_registry() if registry is None else registry
    listed = all_ports(_list)
    crowded = {p.device for p in _crowded(listed, registry)}
    out = [p for p in listed
           if is_registered(p.vid, p.pid, p.serial_number, registry) and p.device not in crowded]
    for name in extra:
        if any(p.device.upper() == name.upper() for p in out):
            continue
        match = next((p for p in listed if p.device.upper() == name.upper()), None)
        out.append(match or PortInfo(name, None, None, None, "named by owner"))
    return out


def unregistered_ports(_list=_comports, registry: list[KnownBoard] | None = None) -> list[PortInfo]:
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
        self._reading = threading.Event()       # clear while the reader is paused
        self._reading.set()
        self.closed = False
        self.error: Exception | None = None
        self._thread = threading.Thread(target=self._read_loop, name="csi-reader", daemon=True)
        self._thread.start()

    @classmethod
    def open(cls, port: str, baud: int = 3_000_000, raw: RawWriter | None = None) -> "BoardLink":
        ser = serial.Serial()
        ser.port, ser.baudrate = port, baud
        ser.dtr = ser.rts = False       # held low before opening, so opening does not reset the board
        ser.write_timeout = WRITE_TIMEOUT_S     # without it a board that reads nothing blocks write() for ever
        ser.open()
        return cls(ser, raw)

    def _read_loop(self) -> None:
        try:
            while not self._stop:
                if not self._reading.is_set():
                    self._reading.wait(READ_TIMEOUT_S)      # paused: read nothing, still notice close()
                    continue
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
            except serial.SerialTimeoutException as exc:
                raise LinkTimeout(f"the board took no bytes for {line!r} within {WRITE_TIMEOUT_S} s") from exc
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

    def pause_reading(self) -> None:
        """Stop reading the port until resume_reading(); what the board sends meanwhile waits in the OS buffer
        or, once that is full, is dropped by the board and counted there. For tests of that loss."""
        self._reading.clear()

    def resume_reading(self) -> None:
        self._reading.set()

    def bytes_waiting(self) -> int:
        """Bytes the operating system holds for this port that the reader has not taken yet (pyserial's
        in_waiting). Safe to call from another thread, also while reading is paused. For tests of a host stall:
        when it stops growing during a pause, the OS has stopped taking data from the board."""
        return int(self._ser.in_waiting)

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


class FoundBoard(NamedTuple):
    port: PortInfo
    hello: Hello
    name: str | None        # the registry's name for the MAC that answered; None if that MAC is not registered


def _ask(info: PortInfo, _open) -> Hello | str:
    """Open one port, send `hello` and nothing else, close it. Returns the HELLO, or why there is none."""
    try:
        link = _open(info.device)
    except (serial.SerialException, OSError) as exc:
        return f"{info.device}: could not open ({exc})"
    try:
        return link.hello()
    except (LinkTimeout, LinkClosed) as exc:
        return f"{info.device}: no HELLO ({exc})"
    finally:
        link.close()


def _crowded_line(info: PortInfo) -> str:
    return (f"{info.device}: not opened (more ports than registered boards share its USB identity, "
            f"{info.vid:04x}:{info.pid:04x} serial {info.serial_number}, so one of them is not a rig board); "
            f"name it with --port to open it")


def find_boards(extra: Iterable[str] = (), _open=_open_port, _list=_comports,
                registry: list[KnownBoard] | None = None) -> tuple[list[FoundBoard], list[str]]:
    """Ask each candidate port for HELLO. Returns the boards found and one line per port skipped.

    Each board is named by looking its MAC up in the registry. A port that was opened only because it
    matches the registry, and answers with a MAC that is not registered, is not a rig board: it is
    reported as skipped. A port the owner named is returned whoever answers, with name None if the
    board is not registered. Ports with known USB ids that are not registered, and crowded ports, are
    listed as skipped and never opened.
    """
    registry = load_registry() if registry is None else registry
    extra = list(extra)
    named = {name.upper() for name in extra}
    boards: list[FoundBoard] = []
    skipped: list[str] = []
    for info in candidate_ports(extra, _list, registry):
        answer = _ask(info, _open)
        if isinstance(answer, str):
            skipped.append(answer)
            continue
        known = find_by_mac(answer.mac.hex(), registry)
        if known is None and info.device.upper() not in named:
            skipped.append(f"{info.device}: answered as mac {answer.mac.hex()}, which is not a registered board; "
                           f"closed, nothing more sent")
            continue
        boards.append(FoundBoard(info, answer, known.name if known else None))
    for info in crowded_ports(_list, registry):
        if info.device.upper() not in named:
            skipped.append(_crowded_line(info))
    for info in unregistered_ports(_list, registry):
        if info.device.upper() in named:
            continue                    # the owner named it, so it was opened above
        skipped.append(f"{info.device}: not opened (unregistered {info.vid:04x}:{info.pid:04x} device, "
                       f"serial {info.serial_number or 'none'}); name it with --port to open it")
    return boards, skipped


def port_of_board(name: str, _open=_open_port, _list=_comports,
                  registry: list[KnownBoard] | None = None) -> str:
    """The port the registered board `name` is on, found by asking. LookupError says why if it is not found.

    Only ports whose USB ids and serial number match that board's registry entry are opened. Each is
    sent `hello` and nothing else, and the board is the one whose HELLO carries the registered MAC.
    """
    registry = load_registry() if registry is None else registry
    entry = require_board(name, registry)
    identity = _usb_identity(entry.vid, entry.pid, entry.usb_serial)

    def could_be(p: PortInfo) -> bool:
        return _usb_identity(p.vid, p.pid, p.serial_number) == identity
    if any(could_be(p) for p in crowded_ports(_list, registry)):
        raise LookupError(f"board {name!r}: more ports than registered boards share its USB identity "
                          f"({entry.vid:04x}:{entry.pid:04x} serial {entry.usb_serial}), so one of them is not a "
                          f"rig board and none was opened; name the port with --port")
    tried: list[str] = []
    for info in candidate_ports((), _list, registry):
        if not could_be(info):
            continue
        answer = _ask(info, _open)
        if isinstance(answer, str):
            tried.append(answer)
        elif answer.mac.hex() == entry.mac.lower():
            return info.device
        else:
            tried.append(f"{info.device}: answered as mac {answer.mac.hex()}")
    detail = "; ".join(tried) if tried else "no listed port has its USB ids and serial number"
    raise LookupError(f"board {name!r} (mac {entry.mac}) was not found: {detail}")


def open_board(name: str, raw: RawWriter | None = None, _open=_open_port, _list=_comports,
               registry: list[KnownBoard] | None = None) -> "BoardLink":
    """Open the registered board `name` for use. LookupError says why if that cannot be done.

    Its port is found by asking (port_of_board), on a link that is then closed. So the port is opened
    again for use, and before anything else is sent the board is asked once more on that link: the
    link returned is one on which the registered MAC has answered. If something else answers, the
    link is closed with nothing but `hello` sent.
    """
    registry = load_registry() if registry is None else registry
    entry = require_board(name, registry)
    port = port_of_board(name, _open, _list, registry)
    link = _open(port, raw=raw)
    try:
        mac = link.hello().mac.hex()
    except (LinkTimeout, LinkClosed) as exc:
        link.close()
        raise LookupError(f"board {name!r}: {port} answered when asked, then gave no HELLO once opened "
                          f"for use ({exc})") from exc
    if mac != entry.mac.lower():
        link.close()
        raise LookupError(f"board {name!r}: {port} answered as mac {mac} once opened for use, not {entry.mac}; "
                          f"closed, nothing more sent")
    return link

