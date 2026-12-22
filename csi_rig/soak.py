"""Serial soak: the board streams a pseudo-random test pattern, the host logs it, and the verdict
is computed from the file on disk. A run that was cut short, ran slow, lost anything, or whose count the
board did not confirm (its own STATUS count of pattern records generated, before and after the run) does
not pass, and the report says why.

    python -m csi_rig.soak --port P --size 534 --rate 400 --duration 600 [--out DIR]
    python -m csi_rig.soak --port P --ramp [--step SECONDS] [--out DIR]     (--duration is not allowed with --ramp)

In place of --port P, --board N runs on the registered board named N; its port is found by asking.

Exit codes: 0 passed, 1 failed, 2 could not run. With --ramp: 0 if at least one step passed, else 1.
"""
import argparse
import json
import shutil
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import serial

from csi_rig.accounting import PatternReport, verify_pattern
from csi_rig.decode import decode_file
from csi_rig.protocol import PATTERN_RECORD_OVERHEAD, Hello
from csi_rig.rawlog import RawWriter
from csi_rig.registry import load_registry, require_board
from csi_rig.serial_link import BoardLink, LinkClosed, LinkTimeout, open_board

SLEEP = time.sleep                  # looked up when main runs, so tests can substitute a fake clock
HELLO_TIMEOUT_S = 2.0
STOP_SETTLE_S = 0.5
STOP_TIMEOUT_S = 0.5                # for the best-effort stop after an abort
MIN_RATE_FRACTION = 0.99            # delivered record rate must reach this share of the requested rate
MIN_DURATION_FRACTION = 0.99        # a run shorter than this share of the request is cut short
POLL_S = 0.5                        # during a run, how often the host drains the link's records
DEFAULT_RATES = (100, 200, 400, 600, 800, 1000, 1500, 2000)


class SoakError(RuntimeError):
    """The soak could not be run (as opposed to running and failing)."""


@dataclass
class SoakReport(PatternReport):
    reasons: list[str]                  # one sentence for each thing wrong; empty exactly when passed
    link_error: str | None
    requested_duration_s: float
    size: int
    rate: float
    hello: dict
    measured_rate_hz: float


def check_disk(path: Path, need_bytes: int) -> None:
    """Raise OSError unless the disk holding path has at least twice need_bytes free."""
    probe = Path(path).resolve()
    while not probe.exists():
        probe = probe.parent
    free = shutil.disk_usage(probe)[2]
    if free < 2 * need_bytes:
        raise OSError(f"not enough disk: {free} bytes free on {probe}, need at least "
                      f"{2 * need_bytes} (twice the expected {need_bytes})")


def _hello_dict(hello: Hello) -> dict:
    out = asdict(hello)
    out["mac"] = hello.mac.hex()
    return out


def _check_ack(ack, what: str) -> None:
    if ack.status != 0:
        raise SoakError(f"{what} refused: status {ack.status} ({ack.text})")


def _best_effort_stop(link) -> None:
    """Tell the board to stop streaming after an abort. Any failure is ignored: the link may be gone."""
    try:
        link.send_cmd("pattern stop", STOP_TIMEOUT_S)
    except Exception:
        pass


def _reasons(rep: PatternReport, link_error: str | None, duration_s: float, rate: float,
             measured_rate: float, size: int, sizes: list[int]) -> list[str]:
    reasons = []
    if rep.received == 0:
        reasons.append("no pattern records were logged")
    else:
        if rep.first_counter != 0:
            reasons.append(f"the first counter logged was {rep.first_counter}, not 0: the start of the run is missing")
        if rep.missing:
            reasons.append(f"{rep.missing} records are missing from the sequence")
        if rep.duplicates:
            reasons.append(f"{rep.duplicates} records were logged more than once")
        if rep.bad_content:
            reasons.append(f"{rep.bad_content} records had wrong content")
        if rep.bytes_skipped:
            reasons.append(f"{rep.bytes_skipped} bytes inside the run could not be decoded")
        if any(n != size for n in sizes):
            reasons.append(f"records are not the requested size (asked {size}, got {', '.join(map(str, sizes))})")
    if rep.serial_dropped:
        reasons.append(f"the board dropped {rep.serial_dropped} records")
    if rep.board_sent < 0:
        reasons.append("no board count: a STATUS from before and one from after the run were not both logged")
    elif rep.board_sent != rep.received:
        reasons.append(f"the board generated {rep.board_sent} records and the host logged {rep.received}")
    if link_error:
        reasons.append(f"link error: {link_error}")
    if rep.duration_s < MIN_DURATION_FRACTION * duration_s:
        reasons.append(f"the run lasted {rep.duration_s:.2f} s of the requested {duration_s:g} s")
    if measured_rate < MIN_RATE_FRACTION * rate:
        reasons.append(f"the measured rate was {measured_rate:.1f} records/s, under the requested {rate:g}")
    if not reasons and not rep.passed:
        reasons.append("the pattern check did not pass")
    return reasons


def soak(link_factory, size: int, rate: float, duration_s: float, out_dir: Path, sleep=time.sleep) -> SoakReport:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = out_dir / "board"
    raw = RawWriter(stem)
    try:
        link = link_factory(raw)
    except BaseException as exc:
        raw.close()
        if isinstance(exc, (serial.SerialException, OSError)):
            raise SoakError(f"could not open the board: {exc}") from exc
        raise
    stop_error = None
    try:
        try:
            hello = link.hello(HELLO_TIMEOUT_S)
            _check_ack(link.send_cmd("status"), "status")           # STATUS before the run
            _check_ack(link.send_cmd(f"pattern start size={size} rate={rate:g}"), "pattern start")
        except (LinkTimeout, LinkClosed) as exc:
            _best_effort_stop(link)             # a start that timed out may still have taken effect
            raise SoakError(f"board did not answer: {exc}") from exc
        try:
            remaining = duration_s              # counted by what was asked of sleep, not by a clock
            while remaining > 1e-9 and not link.closed:
                step = min(POLL_S, remaining)
                sleep(step)
                remaining -= step
                link.take_records()             # the verdict comes from disk; draining keeps memory flat
        except KeyboardInterrupt:
            _best_effort_stop(link)             # no report: the run was abandoned
            raise
        try:
            _check_ack(link.send_cmd("pattern stop"), "pattern stop")
        except (LinkTimeout, LinkClosed, SoakError) as exc:
            stop_error = f"pattern stop failed: {exc}"
        sleep(STOP_SETTLE_S)
        link.take_records()
        try:
            _check_ack(link.send_cmd("status"), "status")           # STATUS after the run
        except (LinkTimeout, LinkClosed, SoakError) as exc:
            stop_error = stop_error or f"final status failed: {exc}"
    finally:
        link.close()
    error = link.error or stop_error
    decoded = decode_file(stem)
    rep = verify_pattern(decoded)
    sizes = sorted(int(n) for n in set(decoded.pattern["data_len"].tolist()))
    link_error = None if error is None else str(error) or repr(error)
    measured_rate = (rep.received - 1) / rep.duration_s if rep.received >= 2 and rep.duration_s > 0 else 0.0
    reasons = _reasons(rep, link_error, duration_s, rate, measured_rate, size, sizes)
    report = SoakReport(**{**asdict(rep), "passed": not reasons}, reasons=reasons, link_error=link_error,
                        requested_duration_s=duration_s, size=size, rate=rate, hello=_hello_dict(hello),
                        measured_rate_hz=measured_rate)
    (out_dir / "soak_report.json").write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
    return report


def ramp(link_factory, out_dir: Path, size: int = 534, rates=DEFAULT_RATES, step_s: float = 20.0,
         sleep=time.sleep) -> dict:
    """One soak per rate, each into out_dir/rate_<n>/, stopping at the first that does not pass.

    ramp_report.json is rewritten after every step. A SoakError on a step after the first is recorded as
    that step and ends the ramp. limit_found is True only if a step RAN and failed its verdict. It is False
    if every rate passed, and False if a step could not run (stopped_by_error then holds the text): the link
    was not measured at that rate, so capacity is only a lower bound.
    """
    out_dir = Path(out_dir)
    steps, highest, capacity, limit_found, stopped_by_error = [], None, 0.0, False, None

    def write_report() -> dict:
        result = {"steps": steps, "highest_clean_rate": highest, "capacity_bytes_per_s": capacity,
                  "limit_found": limit_found, "stopped_by_error": stopped_by_error}
        (out_dir / "ramp_report.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result

    for rate in rates:
        try:
            rep = soak(link_factory, size, rate, step_s, out_dir / f"rate_{rate}", sleep=sleep)
        except SoakError as exc:
            if not steps:
                raise
            steps.append({"rate": rate, "passed": False, "error": str(exc)})
            stopped_by_error = str(exc)
            return write_report()
        steps.append({"rate": rate, "passed": rep.passed, "received": rep.received, "missing": rep.missing,
                      "bytes_per_s": rep.bytes_per_s, "measured_rate_hz": rep.measured_rate_hz,
                      "link_error": rep.link_error, "reasons": rep.reasons})
        if not rep.passed:
            limit_found = True
            return write_report()
        highest, capacity = rate, rep.bytes_per_s
        write_report()
    return write_report()


def _summary(rep: SoakReport) -> str:
    verdict = "PASSED" if rep.passed else "FAILED"
    lines = [f"{verdict}: {rep.received} of {rep.expected} records, {rep.missing} missing, "
             f"{rep.bad_content} bad content, {rep.bytes_skipped} bytes skipped in the run, "
             f"{rep.crc_failures} CRC failures (whole log), {rep.serial_dropped} dropped by the board",
             f"  {rep.duration_s:.1f} s of the requested {rep.requested_duration_s:g} s, {rep.bytes_per_s:.0f} bytes/s, "
             f"{rep.measured_rate_hz:.1f} records/s of the requested {rep.rate:g}"]
    if rep.board_sent >= 0:
        lines.append(f"  the board generated {rep.board_sent} records")
    lines += [f"  - {reason}" for reason in rep.reasons]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m csi_rig.soak", description=__doc__.split("\n\n")[0])
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("--port", help="the port to open")
    which.add_argument("--board", help="a registered board's name; its port is found by asking")
    ap.add_argument("--size", type=int, default=534)
    ap.add_argument("--rate", type=float, default=400)
    ap.add_argument("--duration", type=float, default=None, help="seconds (default 600); not with --ramp")
    ap.add_argument("--ramp", action="store_true", help="step the rate up until the first failure")
    ap.add_argument("--step", type=float, default=20.0, help="seconds per ramp step (default 20)")
    ap.add_argument("--out", type=Path, help="default: data/soak_<timestamp>")
    args = ap.parse_args(argv)
    if args.ramp and args.duration is not None:
        print("--duration cannot be used with --ramp: each ramp step lasts --step seconds")
        return 2
    duration = 600.0 if args.duration is None else args.duration
    out_dir = args.out or Path("data") / f"soak_{datetime.now():%Y%m%d_%H%M%S}"
    need = ((args.size + PATTERN_RECORD_OVERHEAD) * sum(DEFAULT_RATES) * args.step if args.ramp
            else (args.size + PATTERN_RECORD_OVERHEAD) * args.rate * duration)
    if args.board is not None:
        try:
            require_board(args.board, load_registry())      # a name that is not registered: say so before anything
        except (LookupError, ValueError) as exc:
            print(f"could not run: {exc}")
            return 2

    def factory(raw):
        if args.board is None:
            return BoardLink.open(args.port, raw=raw)
        try:
            return open_board(args.board, raw=raw)          # finds the port by asking, each time it is opened
        except (LookupError, ValueError) as exc:
            raise SoakError(str(exc)) from exc
    try:
        check_disk(out_dir, int(need))
        if args.ramp:
            result = ramp(factory, out_dir, args.size, step_s=args.step, sleep=SLEEP)
            for s in result["steps"]:
                if "error" in s:
                    print(f"rate {s['rate']}: FAIL, {s['error']}")
                    continue
                print(f"rate {s['rate']}: {'pass' if s['passed'] else 'FAIL'}, "
                      f"{s['received']} received, {s['missing']} missing, {s['bytes_per_s']:.0f} bytes/s")
                if not s["passed"]:
                    for reason in s["reasons"]:
                        print(f"  - {reason}")
            if result["limit_found"]:
                print(f"capacity {result['capacity_bytes_per_s']:.0f} bytes/s (the highest rate that passed)")
            elif result["stopped_by_error"]:
                print(f"capacity at least {result['capacity_bytes_per_s']:.0f} bytes/s "
                      f"(the next rate could not be run: {result['stopped_by_error']})")
            else:
                print(f"capacity at least {result['capacity_bytes_per_s']:.0f} bytes/s "
                      f"(every rate passed, no limit found)")
            print(f"report: {out_dir / 'ramp_report.json'}")
            return 0 if result["highest_clean_rate"] is not None else 1
        rep = soak(factory, args.size, args.rate, duration, out_dir, sleep=SLEEP)
    except (SoakError, OSError) as exc:
        print(f"could not run: {exc}")
        return 2
    except KeyboardInterrupt:
        print("interrupted: the board was told to stop, no report written")
        return 2
    print(_summary(rep))
    print(f"report: {out_dir / 'soak_report.json'}")
    return 0 if rep.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
