import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import json

import pytest

from csi_rig import registry
from csi_rig.board import main as board_main
from csi_rig.registry import (KnownBoard, boards_with_identity, find_by_mac, find_by_name, is_registered,
                              load_registry, save_registry)
from csi_rig.serial_link import BoardLink
from tests.csi_fakes import FakeListed, patch_link, patch_ports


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


def test_find_by_mac_ignores_case_and_find_by_name():
    reg = [KnownBoard("rx_a", "0200000000aa", 1, 2, "s"), KnownBoard("rx_b", "0200000000bb", 1, 2, "s")]
    assert find_by_mac("0200000000AA", reg).name == "rx_a"
    assert find_by_mac("0200000000cc", reg) is None
    assert find_by_name("rx_b", reg).mac == "0200000000bb" and find_by_name("nope", reg) is None


def test_boards_with_identity_returns_every_board_sharing_a_usb_serial():
    reg = [KnownBoard("rx_a", "0200000000aa", 0x10C4, 0xEA60, "0001"),
           KnownBoard("rx_b", "0200000000bb", 0x10C4, 0xEA60, "0001"),
           KnownBoard("tx", "0200000000cc", 0x303A, 0x1001, "AA:01")]
    assert [b.name for b in boards_with_identity(0x10C4, 0xEA60, "0001", reg)] == ["rx_a", "rx_b"]
    assert boards_with_identity(0x10C4, 0xEA60, None, reg) == []


@pytest.mark.parametrize("field,value", [("name", "a"), ("mac", "020000000001")])
def test_a_registry_with_two_entries_of_one_name_or_one_mac_is_refused(tmp_path, field, value):
    path = tmp_path / "b.json"
    second = {**_ENTRY, "name": "b", "mac": "0200000000BB", field: value}
    path.write_text(json.dumps({"boards": [_ENTRY, second]}))
    with pytest.raises(ValueError, match=rf"b\.json.*{field}"):
        load_registry(path)


def test_two_entries_whose_macs_differ_only_in_case_are_one_board_twice(tmp_path):
    path = tmp_path / "b.json"
    first = {**_ENTRY, "mac": "0200000000aa"}
    path.write_text(json.dumps({"boards": [first, {**first, "name": "b", "mac": "0200000000AA"}]}))
    with pytest.raises(ValueError, match=r"b\.json.*mac"):
        load_registry(path)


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
    capsys.readouterr()
    assert board_main(["register", "--port", "COM8", "--name", "rx_b"]) == 0       # the same board (same MAC): renamed
    assert load_registry() == [KnownBoard("rx_b", "020000000001", 0x303A, 0x1001, "BB:02")]
    assert "replaced the entry rx_a" in capsys.readouterr().out


MAC_A, MAC_B = bytes.fromhex("020000000001"), bytes.fromhex("020000000002")
SHARED = [FakeListed("COM7", 0x10C4, 0xEA60, "0001"), FakeListed("COM8", 0x10C4, 0xEA60, "0001")]


def test_register_keeps_two_boards_that_share_a_usb_serial(monkeypatch, fake_rig, capsys):
    patch_ports(monkeypatch, fake_rig, {"COM7": MAC_A, "COM8": MAC_B})
    _patch_ports(monkeypatch, SHARED)
    assert board_main(["register", "--port", "COM7", "--name", "rx_a"]) == 0
    assert "same USB serial" not in capsys.readouterr().out
    assert board_main(["register", "--port", "COM8", "--name", "rx_b"]) == 0
    assert load_registry() == [KnownBoard("rx_a", "020000000001", 0x10C4, 0xEA60, "0001"),
                               KnownBoard("rx_b", "020000000002", 0x10C4, 0xEA60, "0001")]
    out = capsys.readouterr().out
    assert "rx_a" in out and "same USB serial" in out


def test_register_a_different_board_under_an_existing_name_replaces_it_and_says_so(monkeypatch, fake_rig, capsys):
    patch_ports(monkeypatch, fake_rig, {"COM7": MAC_A, "COM8": MAC_B})
    _patch_ports(monkeypatch, SHARED)
    assert board_main(["register", "--port", "COM7", "--name", "rx_a"]) == 0
    assert "replaced" not in capsys.readouterr().out
    assert board_main(["register", "--port", "COM8", "--name", "rx_a"]) == 0
    assert load_registry() == [KnownBoard("rx_a", "020000000002", 0x10C4, 0xEA60, "0001")]
    out = capsys.readouterr().out
    assert "replaced" in out and "020000000001" in out


@pytest.mark.parametrize("name", ["", "   "])
def test_register_refuses_an_empty_name_and_opens_nothing(monkeypatch, capsys, name):
    monkeypatch.setattr(BoardLink, "open", lambda *a, **k: pytest.fail("opened a port"))
    _patch_ports(monkeypatch, [FakeListed("COM7", 0x303A, 0x1001, "AA:01")])
    assert board_main(["register", "--port", "COM7", "--name", name]) == 2
    assert "name" in capsys.readouterr().out
    assert not registry.REGISTRY_PATH.exists()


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
