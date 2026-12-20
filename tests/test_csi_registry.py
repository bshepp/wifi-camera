import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import json

import pytest

from csi_rig import registry
from csi_rig.board import main as board_main
from csi_rig.registry import KnownBoard, is_registered, load_registry, save_registry
from csi_rig.serial_link import BoardLink
from tests.csi_fakes import FakeListed, patch_link


def test_save_then_load_round_trips_sorted_by_name(tmp_path):
    boards = [KnownBoard("rx_b", "020000000002", 0x303A, 0x1001, "B2"),
              KnownBoard("rx_a", "020000000001", 0x303A, 0x1001, "A1")]
    path = tmp_path / "b.json"
    save_registry(boards, path)
    assert load_registry(path) == sorted(boards, key=lambda b: b.name)
    assert [b["name"] for b in json.loads(path.read_text())["boards"]] == ["rx_a", "rx_b"]


def test_no_file_is_an_empty_registry(tmp_path):
    assert load_registry(tmp_path / "none.json") == []


def test_default_path_is_read_at_call_time():
    assert registry.REGISTRY_PATH.parent.name == "registry"      # the autouse fixture moved it
    assert load_registry() == []
    save_registry([KnownBoard("a", "00", 1, 2, "s")])
    assert load_registry()[0].name == "a"


@pytest.mark.parametrize("text", ["not json", "{}", '{"boards": [{"name": "a"}]}', '{"boards": 3}', "[]"])
def test_a_corrupt_file_raises_value_error_naming_the_path(tmp_path, text):
    path = tmp_path / "b.json"
    path.write_text(text)
    with pytest.raises(ValueError, match="b.json"):
        load_registry(path)


_ENTRY = {"name": "a", "mac": "020000000001", "vid": 12346, "pid": 4097, "usb_serial": "S1"}


@pytest.mark.parametrize("field,value", [("usb_serial", None), ("usb_serial", ""), ("name", 5), ("mac", ""),
                                         ("vid", "0x303a"), ("pid", None), ("vid", True), ("pid", 1.5)])
def test_a_wrongly_typed_field_raises_value_error_naming_path_and_field(tmp_path, field, value):
    path = tmp_path / "b.json"
    path.write_text(json.dumps({"boards": [{**_ENTRY, field: value}]}))
    with pytest.raises(ValueError, match=rf"b\.json.*{field}"):
        load_registry(path)


def test_board_list_with_a_null_usb_serial_is_2_not_a_crash(capsys):
    registry.REGISTRY_PATH.write_text(json.dumps({"boards": [{**_ENTRY, "usb_serial": None}]}))
    assert board_main(["list"]) == 2
    assert "usb_serial" in capsys.readouterr().out


def test_is_registered_ignores_case_and_refuses_a_missing_serial():
    reg = [KnownBoard("a", "00", 0x303A, 0x1001, "aa:bb")]
    assert is_registered(0x303A, 0x1001, "AA:BB", reg)
    assert not is_registered(0x303A, 0x1001, "CC", reg)
    assert not is_registered(0x303A, 0x1002, "aa:bb", reg)
    assert not is_registered(0x303A, 0x1001, None, reg)
    assert not is_registered(0x303A, 0x1001, "", [KnownBoard("a", "00", 0x303A, 0x1001, "")])


def _patch_ports(monkeypatch, ports):
    monkeypatch.setattr("csi_rig.board.all_ports",
                        lambda: [registry_port(p) for p in ports])


def registry_port(p):
    from csi_rig.serial_link import PortInfo
    return PortInfo(p.device, p.vid, p.pid, p.serial_number, p.description)


def test_register_writes_the_entry_and_replaces_by_name(monkeypatch, fake_board_factory, capsys):
    patch_link(monkeypatch, fake_board_factory())
    _patch_ports(monkeypatch, [FakeListed("COM7", 0x303A, 0x1001, "AA:01"), FakeListed("COM8", 0x303A, 0x1001, "BB:02")])
    assert board_main(["register", "--port", "COM7", "--name", "rx_a"]) == 0
    assert "rx_a" in capsys.readouterr().out
    assert load_registry() == [KnownBoard("rx_a", "020000000001", 0x303A, 0x1001, "AA:01")]
    assert board_main(["register", "--port", "COM8", "--name", "rx_a"]) == 0
    assert load_registry() == [KnownBoard("rx_a", "020000000001", 0x303A, 0x1001, "BB:02")]
    assert board_main(["register", "--port", "COM8", "--name", "rx_b"]) == 0       # same ids and serial: replaced
    assert load_registry() == [KnownBoard("rx_b", "020000000001", 0x303A, 0x1001, "BB:02")]


def test_register_a_port_without_a_serial_number_opens_and_writes_nothing(monkeypatch, capsys):
    monkeypatch.setattr(BoardLink, "open", lambda *a, **k: pytest.fail("opened a port"))
    _patch_ports(monkeypatch, [FakeListed("COM5", 0x303A, 0x1001, None)])
    assert board_main(["register", "--port", "COM5", "--name", "x"]) == 2
    assert "serial number" in capsys.readouterr().out
    assert board_main(["register", "--port", "COM99", "--name", "x"]) == 2      # not listed
    assert not registry.REGISTRY_PATH.exists()


def test_register_with_an_unreadable_registry_is_2_and_opens_nothing(monkeypatch):
    monkeypatch.setattr(BoardLink, "open", lambda *a, **k: pytest.fail("opened a port"))
    _patch_ports(monkeypatch, [FakeListed("COM7", 0x303A, 0x1001, "AA:01")])
    registry.REGISTRY_PATH.write_text("garbage")
    assert board_main(["register", "--port", "COM7", "--name", "x"]) == 2
    assert registry.REGISTRY_PATH.read_text() == "garbage"


def test_register_when_the_port_cannot_be_opened_is_2(monkeypatch):
    monkeypatch.setattr(BoardLink, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("busy")))
    _patch_ports(monkeypatch, [FakeListed("COM7", 0x303A, 0x1001, "AA:01")])
    assert board_main(["register", "--port", "COM7", "--name", "x"]) == 2
    assert not registry.REGISTRY_PATH.exists()
