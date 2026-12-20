"""The rig's own boards, by name. A port is opened only if it is listed here or the owner names it.

USB ids alone cannot say whose board a port is: 303A:1001 belongs to every ESP32 with native USB,
and a UART bridge's ids are shared with GPS modules and much else. So a board is registered once,
by `python -m csi_rig.board register`, with the USB serial number the system lists for its port.
"""
import json
from dataclasses import asdict, dataclass
from pathlib import Path

REGISTRY_PATH = Path(__file__).with_name("boards.json")


@dataclass
class KnownBoard:
    name: str            # the owner's name for it, e.g. "rx_a"
    mac: str             # 12 hex digits, as its HELLO reports
    vid: int
    pid: int
    usb_serial: str      # the port's USB serial number as the system lists it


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
    return boards


def save_registry(boards: list[KnownBoard], path: Path | None = None) -> None:
    path = Path(REGISTRY_PATH if path is None else path)
    doc = {"boards": [asdict(b) for b in sorted(boards, key=lambda b: b.name)]}
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def is_registered(vid, pid, serial_number, boards: list[KnownBoard]) -> bool:
    """True if a board has these ids and this USB serial number (case ignored). No serial number: never."""
    if not serial_number:
        return False
    return any(b.vid == vid and b.pid == pid and b.usb_serial.lower() == serial_number.lower() for b in boards)
