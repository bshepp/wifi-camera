import json
import shutil
import sys
import threading
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import pytest  # noqa: E402

from csi_rig.board import main as board_main  # noqa: E402
from csi_rig.protocol import T_SETTINGS, encode_record  # noqa: E402
from csi_rig.serial_link import BoardLink, LinkTimeout  # noqa: E402
from csi_rig.soak import SoakError, check_disk, main as soak_main, ramp, soak  # noqa: E402
from csi_rig.protocol import Cmd, FrameReader, T_CMD  # noqa: E402
from csi_rig.registry import KnownBoard, save_registry  # noqa: E402
from tests.csi_fakes import FakeListed, patch_link, patch_listing, patch_ports  # noqa: E402


def test_soak_passes_on_a_clean_board(tmp_path, fake_board_factory, fake_sleep):
    rep = soak(fake_board_factory(), size=534, rate=400, duration_s=3, out_dir=tmp_path / "s", sleep=fake_sleep)
    assert rep.passed and abs(rep.received - 1200) <= 2
    saved = json.loads((tmp_path / "s" / "soak_report.json").read_text())
    assert saved["passed"] is True and saved["size"] == 534 and saved["hello"]["proto_version"] == 1
    assert (tmp_path / "s" / "board.raw").stat().st_size > 1190 * 556
    assert saved["link_error"] is None and saved["requested_duration_s"] == 3 and saved["rate"] == 400
    assert saved["hello"]["mac"] == "020000000001"


def test_soak_fails_on_dropped_records(tmp_path, fake_board_factory, fake_sleep):
    rep = soak(fake_board_factory(drop_at=(100, 101, 102, 103, 104)), 534, 400, 3, tmp_path / "s", sleep=fake_sleep)
    assert not rep.passed and rep.missing == 5


def test_soak_fails_when_the_board_is_unplugged_midway(tmp_path, monkeypatch, fake_board_factory):
    factory = fake_board_factory(unplug_after_bytes=100_000)
    rep = soak(factory, 534, 400, 3, tmp_path / "s", sleep=factory.sleep)
    assert rep.missing == 0 and rep.serial_dropped == 0         # the received part is intact...
    assert not rep.passed                                        # ...but the run was cut short
    saved = json.loads((tmp_path / "s" / "soak_report.json").read_text())
    assert saved["passed"] is False and saved["link_error"]
    assert saved["duration_s"] < 0.99 * saved["requested_duration_s"]
    patch_link(monkeypatch, factory)
    assert soak_main(["--port", "COM7", "--duration", "3", "--out", str(tmp_path / "u")]) == 1


def test_main_exit_codes(tmp_path, monkeypatch, fake_board_factory):
    patch_link(monkeypatch, fake_board_factory(drop_at=(5,)))
    assert soak_main(["--port", "COM7", "--size", "534", "--rate", "400", "--duration", "2", "--out", str(tmp_path / "a")]) == 1
    monkeypatch.setattr(shutil, "disk_usage", lambda p: (10**12, 10**12, 1000))
    assert soak_main(["--port", "COM7", "--duration", "600", "--out", str(tmp_path / "b")]) == 2
    assert not (tmp_path / "b").exists()


def test_main_returns_0_on_a_clean_run(tmp_path, monkeypatch, fake_board_factory, capsys):
    patch_link(monkeypatch, fake_board_factory())
    out = tmp_path / "ok"
    assert soak_main(["--port", "COM7", "--duration", "2", "--out", str(out)]) == 0
    assert str(out / "soak_report.json") in capsys.readouterr().out


def test_refused_pattern_start_is_could_not_run(tmp_path, monkeypatch, fake_board_factory):
    patch_link(monkeypatch, fake_board_factory())
    assert soak_main(["--port", "COM7", "--size", "5000", "--duration", "2", "--out", str(tmp_path / "x")]) == 2


def test_silent_board_is_could_not_run(tmp_path, monkeypatch):
    from tests.csi_fakes import FakeSerial
    monkeypatch.setattr(BoardLink, "open", lambda port, baud=3_000_000, raw=None: BoardLink(FakeSerial(), raw))
    monkeypatch.setattr("csi_rig.soak.HELLO_TIMEOUT_S", 0.1)
    assert soak_main(["--port", "COM7", "--duration", "2", "--out", str(tmp_path / "x")]) == 2


def test_check_disk_names_both_figures(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda p: (10**12, 10**12, 1500))
    with pytest.raises(OSError, match=r"1000.*1500|1500.*1000"):
        check_disk(tmp_path, 1000)
    check_disk(tmp_path, 750)


def test_ramp_reports_highest_clean_rate(tmp_path, fake_board_factory, fake_sleep):
    out = ramp(fake_board_factory(drop_above_rate=800), tmp_path / "r", step_s=2, sleep=fake_sleep)
    assert out["highest_clean_rate"] == 800 and [s["rate"] for s in out["steps"]] == [100, 200, 400, 600, 800, 1000]
    assert abs(out["capacity_bytes_per_s"] - 556 * 800) < 0.02 * 556 * 800


def test_ramp_with_a_failing_first_step(tmp_path, fake_board_factory, fake_sleep):
    out = ramp(fake_board_factory(drop_at=(3,)), tmp_path / "r", step_s=2, sleep=fake_sleep)
    assert out["highest_clean_rate"] is None and out["capacity_bytes_per_s"] == 0.0
    assert [s["rate"] for s in out["steps"]] == [100]


def test_board_list_all_opens_nothing(capsys, monkeypatch):
    monkeypatch.setattr(BoardLink, "open", lambda *a, **k: pytest.fail("opened a port"))
    assert board_main(["list", "--all"]) == 0


def test_board_hello_and_cmd(monkeypatch, fake_board_factory, capsys):
    patch_link(monkeypatch, fake_board_factory())
    assert board_main(["hello", "--port", "COM7"]) == 0
    assert "020000000001" in capsys.readouterr().out
    assert board_main(["cmd", "--port", "COM7", "ping"]) == 0
    assert "pong" in capsys.readouterr().out
    assert board_main(["cmd", "--port", "COM7", "bogus"]) == 1
    assert "unknown command" in capsys.readouterr().out


def test_board_cmd_prints_settings_that_arrive(monkeypatch, fake_board_factory, capsys):
    inner = fake_board_factory()

    def factory(raw):
        link = inner(raw)
        link._ser.inject(encode_record(T_SETTINGS, b"role=idle;band=2g"))
        return link
    factory.sleep = inner.sleep
    patch_link(monkeypatch, factory)
    assert board_main(["cmd", "--port", "COM7", "ping"]) == 0
    assert "role=idle;band=2g" in capsys.readouterr().out


def test_board_could_not_run_is_2(monkeypatch, capsys):
    monkeypatch.setattr(BoardLink, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("busy")))
    assert board_main(["hello", "--port", "COM7"]) == 2


def _interrupting_sleep(rig, after_s):
    """A sleep that runs on the fake clock, then raises Ctrl-C once more than after_s has been slept in all."""
    slept = [0.0]

    def sleep(seconds):
        rig.sleep(seconds)
        slept[0] += seconds
        if slept[0] > after_s:
            raise KeyboardInterrupt
    return sleep


def test_ctrl_c_stops_the_board_and_writes_no_report(tmp_path, monkeypatch, fake_rig):
    factory = fake_rig.factory()
    with pytest.raises(KeyboardInterrupt):
        soak(factory, 534, 400, 600, tmp_path / "s", sleep=_interrupting_sleep(fake_rig, 1.0))
    _, board, _, link = fake_rig._boards[-1]
    assert not board._running and link.closed
    assert not (tmp_path / "s" / "soak_report.json").exists()
    patch_link(monkeypatch, factory)
    monkeypatch.setattr("csi_rig.soak.SLEEP", _interrupting_sleep(fake_rig, 1.0))
    assert soak_main(["--port", "COM7", "--out", str(tmp_path / "m")]) == 2
    assert not fake_rig._boards[-1][1]._running and not (tmp_path / "m" / "soak_report.json").exists()


def test_a_timed_out_pattern_start_still_sends_stop(tmp_path, monkeypatch, fake_rig):
    inner = fake_rig.factory()

    def factory(raw):
        link = inner(raw)
        real = link.send_cmd

        def send_cmd(line, timeout=2.0):
            ack = real(line, timeout)
            if line.startswith("pattern start"):
                raise LinkTimeout("no ACK")            # the board did start; its ACK was lost
            return ack
        link.send_cmd = send_cmd
        return link
    factory.sleep = inner.sleep
    patch_link(monkeypatch, factory)
    assert soak_main(["--port", "COM7", "--duration", "2", "--out", str(tmp_path / "x")]) == 2
    _, board, _, link = fake_rig._boards[-1]
    assert not board._running and link.closed


def test_soak_fails_when_the_board_delivers_at_half_the_requested_rate(tmp_path, monkeypatch, fake_board_factory):
    factory = fake_board_factory(rate_scale=0.5)
    rep = soak(factory, 534, 400, 4, tmp_path / "s", sleep=factory.sleep)
    assert not rep.passed and rep.missing == 0 and rep.bad_content == 0 and rep.serial_dropped == 0
    assert abs(rep.measured_rate_hz - 200) < 4
    assert json.loads((tmp_path / "s" / "soak_report.json").read_text())["measured_rate_hz"] == rep.measured_rate_hz
    patch_link(monkeypatch, factory)
    assert soak_main(["--port", "COM7", "--duration", "4", "--out", str(tmp_path / "m")]) == 1


# ---- the record size asked for is the size logged ----

def test_a_board_that_clamps_the_record_size_does_not_pass(tmp_path, fake_board_factory, fake_sleep):
    rep = soak(fake_board_factory(clamp_size=16), 64, 400, 3, tmp_path / "s", sleep=fake_sleep)
    assert not rep.passed and rep.missing == 0 and rep.bad_content == 0
    assert "records are not the requested size (asked 64, got 16)" in rep.reasons


def test_a_board_that_sends_the_requested_size_has_no_size_reason(tmp_path, fake_board_factory, fake_sleep):
    rep = soak(fake_board_factory(), 64, 400, 3, tmp_path / "s", sleep=fake_sleep)
    assert rep.passed and not any("requested size" in r for r in rep.reasons)


# ---- the summary says what is in the run and what is the whole log ----

def test_summary_labels_whole_log_crc_failures_and_prints_bytes_skipped_in_the_run(tmp_path, fake_rig, capsys):
    from csi_rig.soak import _summary
    inner = fake_rig.factory()

    def factory(raw):
        link = inner(raw)
        bad = bytearray(encode_record(T_SETTINGS, b"x" * 40))
        bad[10] ^= 0x01                                                 # a damaged record before the run
        link._ser.inject(bytes(bad))
        return link
    factory.sleep = inner.sleep
    rep = soak(factory, 534, 400, 3, tmp_path / "s", sleep=factory.sleep)
    text = _summary(rep)
    assert rep.passed and rep.crc_failures >= 1 and rep.bytes_skipped == 0
    assert "(whole log)" in text and "0 bytes skipped in the run" in text
    assert f"{rep.crc_failures} CRC failures (whole log)" in text


# ---- the verdict needs the board's own count ----

def _board_of(rig):
    return rig._boards[-1][1]


def test_a_clean_run_has_no_reasons_and_the_board_agrees(tmp_path, fake_rig):
    factory = fake_rig.factory()
    rep = soak(factory, 534, 400, 3, tmp_path / "s", sleep=factory.sleep)
    assert rep.passed and rep.reasons == []
    assert rep.board_sent == rep.received == _board_of(fake_rig).pattern_sent and rep.first_counter == 0
    saved = json.loads((tmp_path / "s" / "soak_report.json").read_text())
    assert saved["reasons"] == [] and saved["board_sent"] == rep.received


def test_drops_from_before_the_log_began_do_not_fail_a_clean_run(tmp_path, fake_board_factory, fake_sleep):
    rep = soak(fake_board_factory(dropped_before=5), 534, 400, 3, tmp_path / "s", sleep=fake_sleep)
    assert rep.passed and rep.serial_dropped == 0


def test_dropped_records_give_reasons(tmp_path, fake_board_factory, fake_sleep):
    rep = soak(fake_board_factory(drop_at=(100, 101)), 534, 400, 3, tmp_path / "s", sleep=fake_sleep)
    assert not rep.passed and any("missing" in r for r in rep.reasons) and any("dropped" in r for r in rep.reasons)


def test_silent_loss_at_the_end_is_caught_by_the_boards_count(tmp_path, fake_rig):
    factory = fake_rig.factory(silent_loss_from=1100)
    rep = soak(factory, 534, 400, 3, tmp_path / "s", sleep=factory.sleep)
    sent = _board_of(fake_rig).pattern_sent
    assert rep.missing == 0 and rep.serial_dropped == 0         # no gap in the counters, no drops reported
    assert not rep.passed and sent > rep.received == 1100
    assert any(str(sent) in r and str(rep.received) in r for r in rep.reasons)


def test_unplugged_midway_stops_the_soak_early(tmp_path, fake_rig):
    factory = fake_rig.factory(unplug_after_bytes=100_000)
    t0 = fake_rig.clock.now_ns
    rep = soak(factory, 534, 400, 60, tmp_path / "s", sleep=factory.sleep)
    assert (fake_rig.clock.now_ns - t0) / 1e9 < 10          # not the 60 s asked for
    assert not rep.passed and rep.link_error


def test_memory_stays_flat_on_a_long_run(tmp_path, fake_rig):
    inner, links = fake_rig.factory(), []

    def factory(raw):
        links.append(inner(raw))
        return links[-1]
    rep = soak(factory, 534, 400, 4, tmp_path / "s", sleep=inner.sleep)
    assert rep.passed and rep.received >= 1590
    assert len(links[0]._records) < 100             # not the ~1600 generated


def test_a_factory_that_raises_closes_the_raw_log(tmp_path):
    seen = []

    def factory(raw):
        seen.append(raw)
        raise RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        soak(factory, 534, 400, 2, tmp_path / "s")
    for f in (tmp_path / "s").iterdir():
        f.unlink()                                  # fails on Windows if a file is still open
    assert seen


def test_a_reader_that_does_not_stop_is_a_link_error(tmp_path, monkeypatch, fake_rig):
    monkeypatch.setattr("csi_rig.serial_link.JOIN_TIMEOUT_S", 0.05)
    inner, release = fake_rig.factory(), threading.Event()
    blocking, inside = [False], threading.Event()

    def factory(raw):
        link = inner(raw)
        real_read, real_close = link._ser.read, link.close

        def read(n=1):
            if blocking[0]:
                inside.set()
                release.wait(5.0)
            return real_read(n)

        def close():
            blocking[0] = True
            inside.wait(2.0)                        # the reader is stuck inside read()
            real_close()
        link._ser.read, link.close = read, close
        return link
    factory.sleep = inner.sleep
    try:
        rep = soak(factory, 534, 400, 2, tmp_path / "s", sleep=inner.sleep)
    finally:
        release.set()
    assert not rep.passed and "did not stop" in rep.link_error


# ---- ramp ----

def _second_step_refuses(inner):
    calls = []

    def factory(raw):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("port vanished")
        return inner(raw)
    factory.sleep = inner.sleep
    return factory


def test_ramp_keeps_the_first_step_when_the_second_cannot_run(tmp_path, fake_board_factory):
    factory = _second_step_refuses(fake_board_factory())
    out = ramp(factory, tmp_path / "r", step_s=2, sleep=factory.sleep)
    assert [s["rate"] for s in out["steps"]] == [100, 200] and out["steps"][0]["passed"]
    assert out["steps"][1] == {"rate": 200, "passed": False, "error": "could not open the board: port vanished"}
    assert out["highest_clean_rate"] == 100 and out["limit_found"] is False
    assert out["stopped_by_error"] == "could not open the board: port vanished"
    assert json.loads((tmp_path / "r" / "ramp_report.json").read_text()) == out


def test_ramp_still_raises_when_the_first_step_cannot_run(tmp_path):
    def factory(raw):
        raise OSError("no port")
    with pytest.raises(SoakError):
        ramp(factory, tmp_path / "r", step_s=2)


def test_ramp_limit_found_is_false_when_every_rate_passes(tmp_path, fake_board_factory, fake_sleep):
    out = ramp(fake_board_factory(), tmp_path / "r", rates=(100, 200), step_s=2, sleep=fake_sleep)
    assert out["limit_found"] is False and out["highest_clean_rate"] == 200 and out["stopped_by_error"] is None
    out = ramp(fake_board_factory(drop_above_rate=100), tmp_path / "q", rates=(100, 200), step_s=2, sleep=fake_sleep)
    assert out["limit_found"] is True and out["highest_clean_rate"] == 100


def test_ramp_report_is_written_after_every_step(tmp_path, fake_board_factory, fake_sleep):
    seen = []

    def sleep(seconds):
        report = tmp_path / "r" / "ramp_report.json"
        seen.append(len(json.loads(report.read_text())["steps"]) if report.exists() else 0)
        fake_sleep(seconds)
    ramp(fake_board_factory(), tmp_path / "r", rates=(100, 200, 400), step_s=1, sleep=sleep)
    assert sorted(set(seen)) == [0, 1, 2]           # while step n ran, the report held steps 1..n-1


def test_ramp_step_length_is_honoured_and_summarised(tmp_path, monkeypatch, fake_board_factory, capsys):
    patch_link(monkeypatch, fake_board_factory(drop_above_rate=100))
    assert soak_main(["--port", "COM7", "--ramp", "--step", "1", "--out", str(tmp_path / "r")]) == 0
    for n in (100, 200):
        saved = json.loads((tmp_path / "r" / f"rate_{n}" / "soak_report.json").read_text())
        assert saved["requested_duration_s"] == 1
    assert "the highest rate that passed" in capsys.readouterr().out


def test_ramp_summary_says_lower_bound_when_no_limit_found(tmp_path, monkeypatch, fake_board_factory, capsys):
    monkeypatch.setattr("csi_rig.soak.DEFAULT_RATES", (100, 200))
    monkeypatch.setattr("csi_rig.soak.ramp", lambda f, o, size, step_s, sleep:
                        ramp(f, o, size, rates=(100, 200), step_s=step_s, sleep=sleep))
    patch_link(monkeypatch, fake_board_factory())
    assert soak_main(["--port", "COM7", "--ramp", "--step", "1", "--out", str(tmp_path / "r")]) == 0
    assert "capacity at least" in capsys.readouterr().out


def test_ramp_summary_says_the_next_rate_could_not_be_run(tmp_path, monkeypatch, fake_board_factory, capsys):
    monkeypatch.setattr("csi_rig.soak.ramp", lambda f, o, size, step_s, sleep:
                        ramp(_second_step_refuses(fake_board_factory()), o, size, rates=(100, 200),
                             step_s=step_s, sleep=sleep))
    patch_link(monkeypatch, fake_board_factory())
    assert soak_main(["--port", "COM7", "--ramp", "--step", "1", "--out", str(tmp_path / "r")]) == 0
    text = capsys.readouterr().out
    assert ("capacity at least" in text and "(the next rate could not be run: could not open the board: "
            "port vanished)" in text)
    assert "no limit found" not in text and "the highest rate that passed" not in text


def test_duration_with_ramp_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(BoardLink, "open", lambda *a, **k: pytest.fail("opened a port"))
    assert soak_main(["--port", "COM7", "--ramp", "--duration", "30", "--out", str(tmp_path / "r")]) == 2
    assert "--duration" in capsys.readouterr().out and not (tmp_path / "r").exists()


# ---- the tools, by board name ----

_MAC_A, _MAC_B = bytes.fromhex("020000000001"), bytes.fromhex("020000000002")


def _two_boards_sharing_a_usb_serial(monkeypatch, fake_rig):
    """rx_a and rx_b registered, both bridges reporting serial 0001; rx_b is on COM7 and rx_a on COM8."""
    save_registry([KnownBoard("rx_a", _MAC_A.hex(), 0x10C4, 0xEA60, "0001"),
                   KnownBoard("rx_b", _MAC_B.hex(), 0x10C4, 0xEA60, "0001")])
    patch_listing(monkeypatch, [FakeListed("COM7", 0x10C4, 0xEA60, "0001"), FakeListed("COM8", 0x10C4, 0xEA60, "0001")])
    return patch_ports(monkeypatch, fake_rig, {"COM7": _MAC_B, "COM8": _MAC_A})


def _commands(written) -> list[str]:
    return [Cmd.unpack(r.payload).line for r in FrameReader().feed(bytes(written)) if r.rtype == T_CMD]


def test_board_list_names_each_board_by_the_mac_it_reports(monkeypatch, fake_rig, capsys):
    _two_boards_sharing_a_usb_serial(monkeypatch, fake_rig)
    assert board_main(["list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("COM7  rx_b  mac 020000000002")
    assert lines[1].startswith("COM8  rx_a  mac 020000000001")


def test_board_hello_and_cmd_by_board_name(monkeypatch, fake_rig, capsys):
    opened = _two_boards_sharing_a_usb_serial(monkeypatch, fake_rig)
    assert board_main(["hello", "--board", "rx_a"]) == 0
    assert "mac 020000000001" in capsys.readouterr().out
    assert board_main(["cmd", "--board", "rx_b", "ping"]) == 0
    assert "pong" in capsys.readouterr().out
    assert _commands(opened["COM7"][-1].written) == ["hello", "ping"]      # asked again on the link used, then the command
    assert board_main(["hello", "--board", "nope"]) == 2
    assert "no board named" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["hello", "--port", "COM7", "--board", "rx_a"], ["hello"], ["cmd", "ping"]])
def test_board_needs_exactly_one_of_port_and_board(argv):
    with pytest.raises(SystemExit) as stop:
        board_main(argv)
    assert stop.value.code == 2


def test_soak_by_board_name_runs_on_that_boards_port(tmp_path, monkeypatch, fake_rig, capsys):
    opened = _two_boards_sharing_a_usb_serial(monkeypatch, fake_rig)
    assert soak_main(["--board", "rx_a", "--duration", "2", "--out", str(tmp_path / "s")]) == 0
    assert len(opened["COM8"]) == 2                 # asked who it is, then used for the run
    assert [_commands(ser.written) for ser in opened["COM7"]] == [["hello"]]       # rx_b: asked, nothing more
    assert "pattern" in " ".join(_commands(opened["COM8"][1].written))
    assert soak_main(["--board", "nope", "--out", str(tmp_path / "t")]) == 2
    assert "no board named" in capsys.readouterr().out
    assert not (tmp_path / "t").exists()


def test_soak_by_board_name_opens_nothing_when_the_disk_check_refuses(tmp_path, monkeypatch, fake_rig):
    opened = _two_boards_sharing_a_usb_serial(monkeypatch, fake_rig)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: (10**12, 10**12, 1000))
    assert soak_main(["--board", "rx_a", "--duration", "600", "--out", str(tmp_path / "b")]) == 2
    assert opened == {} and not (tmp_path / "b").exists()


def test_soak_by_board_name_when_the_board_is_not_plugged_in_is_could_not_run(tmp_path, monkeypatch, fake_rig, capsys):
    _two_boards_sharing_a_usb_serial(monkeypatch, fake_rig)
    patch_listing(monkeypatch, [FakeListed("COM7", 0x10C4, 0xEA60, "0001")])         # only rx_b is plugged in
    assert soak_main(["--board", "rx_a", "--duration", "2", "--out", str(tmp_path / "s")]) == 2
    assert "was not found" in capsys.readouterr().out


def test_soak_needs_exactly_one_of_port_and_board(tmp_path):
    for argv in (["--out", str(tmp_path / "x")], ["--port", "COM7", "--board", "rx_a"]):
        with pytest.raises(SystemExit) as stop:
            soak_main(argv)
        assert stop.value.code == 2
