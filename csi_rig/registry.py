"""The rig's own boards, by name. A port is opened only if it is listed here or the owner names it.

A board IS its MAC, the one its HELLO reports. The registry gives each MAC a name, and records the
USB ids and USB serial number of the port it was registered on. Those USB details only decide which
ports may be opened to ask; they never say which board is there. USB ids alone cannot say whose
board a port is (303A:1001 belongs to every ESP32 with native USB, a UART bridge's ids are shared
with GPS modules and much else), and the serial number is often no better: bridge chips commonly
report the same one on every board. So several registered boards may share one USB identity, and a
board is told apart from its neighbours only by asking it. Register a board once with
`python -m csi_rig.board register`.
"""
import json
from dataclasses import asdict, dataclass
from pathlib import Path

REGISTRY_PATH = Path(__file__).with_name("boards.json")


@dataclass
class KnownBoard:
    name: str            # the owner's name for it, e.g. "rx_a"; one board per name
    mac: str             # 12 hex digits, as its HELLO reports; this is the board's identity
    vid: int
    pid: int
    usb_serial: str      # the port's USB serial number as the system lists it; boards may share one


def load_registry(path: Path | None = None) -> list[KnownBoard]:
    """The registered boards. No file: none. A file that cannot be read as a registry: ValueError."""
    path = Path(REGISTRY_PATH if path is None else path)
    if not path.exists():
        return []
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["boards"]
        boards = [KnownBoard(e["name"], e["mac"], e["vid"], e["pid"], e["usb_serial"]) for e in entries]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"board registry {path} is unreadable: {exc!r}") from exc
    for n, b in enumerate(boards):
        for field in ("name", "mac", "usb_serial"):
            value = getattr(b, field)
            if not isinstance(value, str) or not value:
                raise ValueError(f"board registry {path}: entry {n}: {field} must be a non-empty string, got {value!r}")
        for field in ("vid", "pid"):
            value = getattr(b, field)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"board registry {path}: entry {n}: {field} must be an integer, got {value!r}")
    for field in ("name", "mac"):
        seen: set[str] = set()
        for n, b in enumerate(boards):
            value = getattr(b, field).lower() if field == "mac" else getattr(b, field)
            if value in seen:
                raise ValueError(f"board registry {path}: entry {n}: {field} {getattr(b, field)!r} appears twice")
            seen.add(value)
    return boards


def save_registry(boards: list[KnownBoard], path: Path | None = None) -> None:
    path = Path(REGISTRY_PATH if path is None else path)
    doc = {"boards": [asdict(b) for b in sorted(boards, key=lambda b: b.name)]}
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def boards_with_identity(vid, pid, serial_number, boards: list[KnownBoard]) -> list[KnownBoard]:
    """The boards registered with these ids and this USB serial number (case ignored). No serial number: none."""
    if not serial_number:
        return []
    return [b for b in boards if b.vid == vid and b.pid == pid and b.usb_serial.lower() == serial_number.lower()]


def is_registered(vid, pid, serial_number, boards: list[KnownBoard]) -> bool:
    """True if a board has these ids and this USB serial number (case ignored). No serial number: never.

    This says a port may be opened and asked. It does not say which board is on it.
    """
    return bool(boards_with_identity(vid, pid, serial_number, boards))


def find_by_mac(mac: str, boards: list[KnownBoard]) -> KnownBoard | None:
    """The registered board with this MAC (12 hex digits, case ignored), or None."""
    return next((b for b in boards if b.mac.lower() == mac.lower()), None)


def find_by_name(name: str, boards: list[KnownBoard]) -> KnownBoard | None:
    return next((b for b in boards if b.name == name), None)


def require_board(name: str, boards: list[KnownBoard]) -> KnownBoard:
    """The registered board with this name. LookupError names the registered boards if there is none."""
    entry = find_by_name(name, boards)
    if entry is None:
        known = ", ".join(sorted(b.name for b in boards)) or "none"
        raise LookupError(f"no board named {name!r} is registered (registered: {known})")
    return entry
