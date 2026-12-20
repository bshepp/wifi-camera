"""Look at the boards on this machine.

    python -m csi_rig.board list [--all]       registered boards found, and ports skipped (unregistered
                                               ports with known USB ids among them, never opened);
                                               --all lists every port and opens none
    python -m csi_rig.board register --port P --name N   open P, read its HELLO, add it to the registry
    python -m csi_rig.board hello --port P     print the board's HELLO
    python -m csi_rig.board cmd --port P "set channel=11"

A port is opened only if it is registered (USB ids and USB serial number) or named with --port.
Exit codes: 0 ok, 1 the board answered with a non-zero ACK status, 2 could not run.
"""
import argparse
import time

import serial

from csi_rig.protocol import T_LOG, T_SETTINGS, Hello, LogLine, ProtocolError, _text_in
from csi_rig.registry import KnownBoard, load_registry, save_registry
from csi_rig.serial_link import BoardLink, LinkClosed, LinkTimeout, all_ports, find_boards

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
    for info, hello in boards:
        print(f"{info.device}  {_hello_line(hello)}")
    for line in skipped:
        print(f"skipped {line}")
    if not boards and not skipped:
        print("no candidate ports")
    return 0


def _with_link(port: str, action) -> int:
    try:
        link = BoardLink.open(port)
    except (serial.SerialException, OSError) as exc:
        print(f"could not open {port}: {exc}")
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
    boards = [b for b in boards if b.name != new.name
              and (b.vid, b.pid, b.usb_serial.lower()) != (new.vid, new.pid, new.usb_serial.lower())]
    try:
        save_registry(boards + [new])
    except OSError as exc:
        print(f"could not write the registry: {exc}")
        return 2
    print(f"registered {new.name}: mac {new.mac}  usb {new.vid:04x}:{new.pid:04x}  serial {new.usb_serial}")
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
    sub.add_parser("hello").add_argument("--port", required=True)
    p_reg = sub.add_parser("register")
    p_reg.add_argument("--port", required=True)
    p_reg.add_argument("--name", required=True)
    p_cmd = sub.add_parser("cmd")
    p_cmd.add_argument("--port", required=True)
    p_cmd.add_argument("line")
    args = ap.parse_args(argv)
    if args.what == "list":
        return _list(args.all)
    if args.what == "register":
        return _register(args.port, args.name)
    if args.what == "hello":
        return _with_link(args.port, lambda link: print(_hello_line(link.hello())) or 0)
    return _with_link(args.port, lambda link: _cmd(link, args.line))


if __name__ == "__main__":
    raise SystemExit(main())
