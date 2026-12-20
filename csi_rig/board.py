"""Look at the boards on this machine.

    python -m csi_rig.board list [--all]       registered boards found, each with its name, and ports
                                               skipped (with the reason); --all lists every port and
                                               opens none
    python -m csi_rig.board register --port P --name N   open P, read its HELLO, add it to the registry
    python -m csi_rig.board hello --port P     print the board's HELLO
    python -m csi_rig.board hello --board N    the same, for the registered board named N
    python -m csi_rig.board cmd --port P "set channel=11"      (or --board N)

A port is opened only if it is named with --port, or its USB ids and serial number match a registered
board. Which board is on a port is decided by asking it (the MAC in its HELLO), never by its USB
serial number: --board N finds N's port that way.
Exit codes: 0 ok, 1 the board answered with a non-zero ACK status, 2 could not run.
"""
import argparse
import time

import serial

from csi_rig.protocol import T_LOG, T_SETTINGS, Hello, LogLine, ProtocolError, _text_in
from csi_rig.registry import KnownBoard, load_registry, save_registry
from csi_rig.serial_link import BoardLink, LinkClosed, LinkTimeout, all_ports, find_boards, open_board

SLEEP = time.sleep                  # looked up when main runs, so tests can substitute a fake clock
LISTEN_S = 0.5


def _hello_line(h: Hello) -> str:
    return (f"mac {h.mac.hex()}  chip {h.chip_model} rev {h.chip_rev // 100}.{h.chip_rev % 100}  "
            f"flash {h.flash_mb} MB  psram {h.psram_mb} MB  firmware {h.fw_version} build {h.build}  "
            f"idf {h.idf_version}  protocol {h.proto_version}  boot_id {h.boot_id:08x}")


def _list(show_all: bool) -> int:
    if show_all:
        for p in all_ports():
            ids = "no USB ids" if p.vid is None else f"{p.vid:04x}:{p.pid:04x}"
            print(f"{p.device}  {ids}  {p.description}")
        return 0
    try:
        boards, skipped = find_boards()
    except ValueError as exc:
        print(f"could not run: {exc}")
        return 2
    for found in boards:
        print(f"{found.port.device}  {found.name or '(not registered)'}  {_hello_line(found.hello)}")
    for line in skipped:
        print(f"skipped {line}")
    if not boards and not skipped:
        print("no candidate ports")
    return 0


def _with_link(port: str | None, action, board: str | None = None) -> int:
    """Run action on an open link: to the port, or to the registered board named `board` once it has answered."""
    try:
        link = BoardLink.open(port) if board is None else open_board(board)
    except (LookupError, ValueError) as exc:
        print(f"could not run: {exc}")
        return 2
    except (serial.SerialException, OSError) as exc:
        print(f"could not open {port or board}: {exc}")
        return 2
    try:
        return action(link)
    except (LinkTimeout, LinkClosed) as exc:
        print(f"could not run: {exc}")
        return 2
    finally:
        link.close()


def _register(port: str, name: str) -> int:
    """Open the named port, read its HELLO and record the board under name. Opens nothing it cannot identify."""
    if not name.strip():
        print("the board's name is empty; nothing opened")
        return 2
    listed = next((p for p in all_ports() if p.device.upper() == port.upper()), None)
    if listed is None:
        print(f"{port} is not a listed port; nothing opened")
        return 2
    if not listed.serial_number:
        print(f"{port} has no USB serial number, so it cannot be told apart from other devices; "
              f"nothing opened. Name it with --port each time instead.")
        return 2
    try:
        boards = load_registry()
    except ValueError as exc:
        print(f"could not run: {exc}")
        return 2
    entry: list[KnownBoard] = []

    def read_hello(link: BoardLink) -> int:
        mac = link.hello().mac.hex()
        entry.append(KnownBoard(name, mac, listed.vid, listed.pid, listed.serial_number))
        return 0
    code = _with_link(listed.device, read_hello)
    if code != 0:
        return code
    new = entry[0]
    # A board is its MAC, and a name means one board: an entry with this name or this MAC gives way.
    # Entries that merely share the USB serial number are other boards and stay.
    replaced = [b for b in boards if b.name == new.name or b.mac.lower() == new.mac.lower()]
    kept = [b for b in boards if b not in replaced]
    try:
        save_registry(kept + [new])
    except OSError as exc:
        print(f"could not write the registry: {exc}")
        return 2
    print(f"registered {new.name}: mac {new.mac}  usb {new.vid:04x}:{new.pid:04x}  serial {new.usb_serial}")
    for b in replaced:
        if b != new:
            print(f"replaced the entry {b.name}: mac {b.mac}  usb {b.vid:04x}:{b.pid:04x}  serial {b.usb_serial}")
    sharing = [b.name for b in kept
               if (b.vid, b.pid, b.usb_serial.lower()) == (new.vid, new.pid, new.usb_serial.lower())]
    if sharing:
        print(f"note: {', '.join(sharing)} has the same USB serial number, so these boards are told apart by "
              f"asking them (their MAC), not by their port")
    return 0


def _cmd(link: BoardLink, line: str) -> int:
    ack = link.send_cmd(line)
    print(f"ACK status {ack.status}: {ack.text}")
    SLEEP(LISTEN_S)
    for rec in link.take_records():
        if rec.rtype == T_SETTINGS:
            print(f"SETTINGS {_text_in(rec.payload)}")
        elif rec.rtype == T_LOG:
            try:
                log = LogLine.unpack(rec.payload)
            except ProtocolError:
                continue
            print(f"LOG level {log.level}: {log.text}")
    return 0 if ack.status == 0 else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m csi_rig.board", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="what", required=True)
    p_list = sub.add_parser("list")
    p_list.add_argument("--all", action="store_true", help="list every port, open none")
    p_hello = sub.add_parser("hello")
    p_reg = sub.add_parser("register")
    p_reg.add_argument("--port", required=True)
    p_reg.add_argument("--name", required=True)
    p_cmd = sub.add_parser("cmd")
    for p in (p_hello, p_cmd):
        which = p.add_mutually_exclusive_group(required=True)
        which.add_argument("--port", help="the port to open")
        which.add_argument("--board", help="a registered board's name; its port is found by asking")
    p_cmd.add_argument("line")
    args = ap.parse_args(argv)
    if args.what == "list":
        return _list(args.all)
    if args.what == "register":
        return _register(args.port, args.name)
    if args.what == "hello":
        return _with_link(args.port, lambda link: print(_hello_line(link.hello())) or 0, board=args.board)
    return _with_link(args.port, lambda link: _cmd(link, args.line), board=args.board)


if __name__ == "__main__":
    raise SystemExit(main())
