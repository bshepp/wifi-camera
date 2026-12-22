import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from tests.csi_fakes import FakeBoard, FakeClock, FakeRig, FakeSerial  # noqa: E402


def pytest_addoption(parser):
    parser.addoption("--csi-port", default=None, help="serial port of a real board; enables the hil tests")


def pytest_configure(config):
    config.addinivalue_line("markers", "hil: hardware-in-the-loop test, needs --csi-port")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--csi-port"):
        return
    skip = pytest.mark.skip(reason="needs --csi-port")
    for item in items:
        if "hil" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def isolated_registry(tmp_path, monkeypatch):
    """No test reads or writes the real csi_rig/boards.json."""
    from csi_rig import registry
    monkeypatch.setattr(registry, "REGISTRY_PATH", tmp_path / "registry" / "boards.json")
    (tmp_path / "registry").mkdir()


@pytest.fixture(autouse=True)
def no_real_ports(request, monkeypatch):
    """No test lists this machine's real serial ports, and none can open one: the listing is empty and
    opening a real port fails the test. Tests reach fake boards by replacing BoardLink.open.

    Hardware tests (marked hil, or using the csi_port fixture) are the exception: they are given a real
    port on purpose.
    """
    if request.node.get_closest_marker("hil") or "csi_port" in request.fixturenames:
        return
    import serial
    import serial.tools.list_ports

    def refuse(self, *args, **kwargs):
        raise AssertionError(f"a test tried to open the real serial port {self.port!r}")
    monkeypatch.setattr(serial.tools.list_ports, "comports", lambda: [])
    monkeypatch.setattr(serial.Serial, "open", refuse)


# ---- simulated board (no hardware) ----

@pytest.fixture
def fake_serial():
    return FakeSerial()


@pytest.fixture
def fake_clock():
    return FakeClock()


@pytest.fixture
def board_link(fake_clock):
    from csi_rig.serial_link import BoardLink
    ser = FakeSerial()
    FakeBoard(ser, clock=fake_clock)
    link = BoardLink(ser, clock=fake_clock)
    yield link
    link.close()


@pytest.fixture
def silent_link():
    from csi_rig.serial_link import BoardLink
    link = BoardLink(FakeSerial())
    yield link
    link.close()


@pytest.fixture
def fake_rig():
    return FakeRig()


@pytest.fixture
def fake_board_factory(fake_rig):
    """fake_board_factory(**faults) -> a link_factory(raw) backed by a FakeBoard on the shared fake clock."""
    return fake_rig.factory


@pytest.fixture
def fake_sleep(fake_rig):
    return fake_rig.sleep


# ---- real board (untested without hardware) ----

@pytest.fixture
def csi_port(request):
    port = request.config.getoption("--csi-port")
    if not port:
        pytest.skip("needs --csi-port")
    return port


@pytest.fixture
def link(csi_port):
    from csi_rig.serial_link import BoardLink
    board = BoardLink.open(csi_port)
    yield board
    board.close()


@pytest.fixture
def raw_write(link):
    """Write bytes straight to the board's port, bypassing the framing."""
    return lambda data: link._ser.write(data)


@pytest.fixture
def wait_for_port():
    """Return a function that waits until a port is listed again (e.g. after a reboot)."""
    from csi_rig.serial_link import all_ports

    def wait(port: str, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if any(p.device == port for p in all_ports()):
                return
            time.sleep(0.1)
        raise TimeoutError(f"{port} did not appear within {timeout_s} s")
    return wait
