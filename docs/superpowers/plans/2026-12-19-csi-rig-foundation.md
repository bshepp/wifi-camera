# CSI Rig Foundation (steps 0 and 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Build the record format, decoder, loss accounting and clock fit for the CSI rig and prove them against a simulated receiver, then bring up one ESP32-C5 far enough to pass a bit-exact ten-minute serial soak.

**Architecture:** A Python package `csi_rig/` owns the wire format and everything downstream of the serial port: verbatim raw logging, decoding, accounting, clock fitting, and the soak tool. One ESP-IDF firmware project `csi_rig/firmware/` emits the same framed binary records. The firmware is checked against the Python side by known-answer vectors and by hardware-in-the-loop tests, never by a second copy of the logic.

**Tech Stack:** Python 3.12+ with numpy, pyserial and pytest (all already in `requirements.txt`). ESP-IDF v6.1.1 in C, target `esp32c5`. esptool 5.3.1.

**Spec:** `docs/superpowers/specs/2026-12-19-csi-rig-design.md`. This plan covers the spec's step 0 and step 1 only. Steps 2 to 6 (sender, real CSI capture, camera, first light, labels, ambient logging) get their own plans, written after step 1 has measured the serial capacity and exercised the real API.

## Global Constraints

- **Raw first.** Bytes from a board go to disk verbatim before anything decodes them. Decoding is a separate, re-runnable step. Every verdict is computed from the file on disk.
- **No processing in firmware.** No scaling, averaging, filtering or gain compensation before logging.
- **No silent loss.** A record is sent whole or dropped and counted. Nothing partial goes on the wire.
- **The board does not transmit in this plan.** No ESP-NOW send, no scan, no connect.
- **Privacy.** Nothing about a device that is not on the named list leaves the board. Ambient logging is not implemented here. The repo is public (owner's choice, 2026-12-20): the MAC and network name of the owner's access point never go into a tracked file, a commit message or a pull request, because an access point's MAC can be looked up to a street address. `csi_rig/boards.json` is git-ignored.
- **Serial ports.** Open a port only if the owner names it, or if its USB ids and USB serial number are in the board registry (`csi_rig/boards.json`, written by `python -m csi_rig.board register`). USB ids alone are never enough: `303A:1001` is every ESP32 with native USB. `KNOWN_USB_IDS` only marks a port as a likely board to tell the owner about; it opens nothing. Never write to any other port. A busy port is skipped, not retried. A board is identified by the MAC in its HELLO, never by its USB serial number, which several boards may share: send a port nothing but `hello` until a registered MAC has answered, and open none of a group of ports that outnumbers the registered boards sharing its USB identity unless the owner names it.
- **Shared machine.** Check free disk before writing; refuse below twice the expected size. Stop only processes this work started. Offline jobs use few threads.
- **Out of bounds.** Do not modify `capture.py`, anything under `radar_test_915mhz/`, `F:\utility-projects\machines`, or the inventory.
- **Do not name anything `lib/`, `build/` or `*.raw` inside the source tree.** The repo's `.gitignore` ignores them.
- **Wire format:** little-endian throughout, protocol version 1, as defined below. `csi_rig/protocol.py` is the single source of truth; the C structs carry `_Static_assert` on their sizes.
- **ESP-IDF v6.1.1, pinned.** API names in this plan are recalled from v5.x documentation and Espressif's `csi_recv` example. Where v6.1.1 differs, v6.1.1 wins; note the difference in `csi_rig/firmware/TOOLCHAIN.md`.
- **Thresholds are never tuned to make a result pass.** A failed gate is reported with its numbers.
- **Commits.** Each task ends with a commit line. Run it only if the owner has asked for commits, and then on branch `csi-rig`, never on `main`.
- **Test command:** from the repo root, `python -m pytest tests -q`. The 19 existing tests must keep passing.

## Review Focus

Conditions the spec implies that are most likely to bite, and where each is pinned:

1. **The board is unplugged or resets mid-capture.** The tool stops cleanly, the raw file and index stay valid up to the last byte, and the failure is reported. Task 7, `test_unplug_mid_stream`.
2. **A raw file ends mid-record, or garbage near the end looks like the start of a long record.** Decoding returns every complete record and says how many tail bytes it gave up on. Task 1, `test_finish_recovers_records_behind_a_false_start`; Task 4, `test_truncated_tail`.
3. **The host stalls and the board's queue overflows.** The drops are counted as serial drops by two independent witnesses, not reported as radio loss. Task 5, `test_every_injected_fault_is_recovered_exactly`; Task 12, `test_host_stall_is_counted_not_hidden`.
4. **A board clock wraps or restarts mid-session.** The 32-bit receive timestamp wraps every 71.6 minutes, and a reboot sends device time back to zero. Task 6, `test_wrap_then_fit`; after the step 0 review, `tests/test_csi_boots.py` (`test_reboot_above_2_pow_31_in_the_32_bit_clock_is_two_boots`, `test_rx_timestamp_wrapping_through_2_pow_32_is_one_boot`).
5. **Another project's serial device is on the machine** (GPS, HackRF, another ESP32). The port scan never opens it. Task 7, `test_candidate_ports_only_known_ids`; after the step 0 review, `test_only_the_registered_port_among_two_same_id_ports_is_a_candidate` and `test_find_boards_opens_only_the_registered_port`.

## Corrections after the step 0 review (2026-12-19)

Tasks 1 to 8 are built. A whole-step review then found defects in this plan's own
definitions. The code was corrected; the task text below was NOT rewritten, so where a
task's text and this section disagree, this section and the code are right.

- **A HELLO is not a reboot marker.** It is also the reply to `hello`. Board reboots are
  decided in one place, `csi_rig/boots.py`, from the board's 64-bit clock in every STATUS,
  CSI and PATTERN record (a fall of more than 1 s) and from a change of HELLO `boot_id`.
  `clockfit.split_boots` is gone; `unwrap_u32` is applied within one boot. (Task 5's
  "a HELLO starts a new segment" and Task 6's `split_boots` were wrong: the first would
  have failed the step 1 gate after a ramp, the second took a reboot from above 2**31 for
  a clock wrap.)
- **STATUS counters are read as their increase over the log.** The first STATUS of the
  first boot is the baseline, because the board may have been running before the log
  began; a boot that starts inside the log counts from 0.
- **Loss is attributed by where the stream was damaged, not by counting CRC failures.**
  `Decoded.damage` lists the byte runs that gave no usable record. `LossReport` has
  `wire_lost` (an estimate: damage bytes inside a gap's stretch of the stream, in record
  lengths), `over_air = missing − wire_lost − serial_dropped`, and `unexplained`, which is
  never clamped away. `unpack_failures` and `bytes_skipped` are reported beside
  `crc_failures`.
- **The simulator no longer spares what the accounting could not count.** Bit flips land
  anywhere, headers included; STATUS records can be corrupted; garbage may contain 0xC5;
  the board may have dropped records before the log began; a HELLO may arrive on request.
  The step 0 gate test was redefined to match and is stricter: 42 serial drops, 11 records
  lost on the wire, the over-the-air count equal to the truth, nothing unexplained. Its old
  `crc_failures == 11` held only because headers were spared (the same stream now gives 14).
- **The pattern verdict uses the board's own count.** `pattern_sent` is the number of
  pattern records the board GENERATED, dropped ones included. The soak asks for `status`
  before `pattern start` and after `pattern stop`; a pass needs the first counter to be 0,
  no gaps, no duplicates, no damage inside the run, no board drops, and the board's count
  equal to the records logged, as well as the duration and rate checks.
- **Ports are opened by registry, not by USB ids alone** (see Global Constraints).
- **A board is identified by asking it** (added 2026-12-20, owner's instruction). The
  inventory records that all three of the owner's ESP32 devkits report USB serial `0001`,
  so a USB serial number cannot tell boards apart. The registry is keyed by MAC, several
  boards may share a USB identity, `find_boards` and `port_of_board` name a board by the
  MAC in its HELLO, and `board hello`, `board cmd` and `soak` take `--board <name>` in
  place of `--port`. A registry-matched port whose HELLO carries an unregistered MAC is
  closed after that one `hello`; a group of ports that outnumbers the registered boards
  sharing its USB identity is not opened unless named. `open_board` asks again on the
  link it returns, so nothing but `hello` is sent until the registered MAC has answered
  on the link in use. Tests can neither list nor open a real port.
- `ClockFit.resid_mad_ns` is now `envelope_mad_ns`: it says how straight the lower
  envelope is, not how accurate the mapping is.
- **Task 8b** (added after the re-review of those corrections): `wire_lost` is an upper
  bound (`B // L`) and is documented as one; missing packets in gaps that no STATUS
  brackets are reported as `unwitnessed` instead of being folded into `over_air`; the
  soak checks the record size it asked for; a ramp step that could not run is not a
  found limit; saved decodes carry a format version. Its brief and report are in the
  run's workspace, `.superpowers/sdd/2026-12-19-csi-rig-foundation/`.

**Firmware builds** (added 2026-12-20, from Task 9 steps 1 to 4). Every later task
that builds or flashes must honour these: each build directory has its own `sdkconfig`
and the configuration lives only in the tracked `sdkconfig.defaults` and `sdkconfig.uart`
(a change made in `menuconfig` does not last); the UART variant's directory is
`csi_rig/firmware/build_uart`, written in full after `-B`; the firmware puts nothing but
records on the record port, and `app_main.c` keeps the compile-time check that refuses a
configuration which breaks that (the chip's ROM is outside this: at every reset it prints
about 3 kB of text on the USB Serial/JTAG port before any firmware runs, which the host's
reader counts as skipped bytes; only an eFuse could silence it, and that is not to be
burned without the owner's decision); the ESP-IDF environment carries esptool 5.7.0 while the
machine's own Python has the 5.3.1 this plan names, so say which one printed a result.
Where an API or option name in a later task is not in v6.1.1, v6.1.1 wins and the
difference goes in `csi_rig/firmware/TOOLCHAIN.md`.

What Tasks 9 to 13 must honour: `status` makes the board emit a STATUS record at once and
then its ACK; `pattern_sent` counts generated records; HELLO carries the same `boot_id`
for the whole boot; after the genuineness check the board is registered with
`python -m csi_rig.board register --port <P> --name <name>`.

---

## Wire format (decided here; Tasks 1, 2, 10, 11, 12 and 13 all implement it)

```
sync     2   C5 1D
type     1
version  1   = 1
length   2   payload bytes, 0..1024
payload  length bytes
crc32    4   zlib CRC-32 of type, version, length, payload
```

| Code | Name | Direction | Payload |
|---|---|---|---|
| 0x01 | HELLO | board→host | `<6sBBHBBI8s16sI`: mac, proto_version, chip_model, chip_rev, flash_mb, psram_mb, fw_version, build, idf_version, boot_id |
| 0x02 | STATUS | board→host | `<QIIIIIIHIhI`: device_time_us, uptime_s, frames_heard, frames_accepted, records_sent, dropped_rig, dropped_ambient, queue_high_water, free_heap, temp_c_x100, pattern_sent |
| 0x03 | SETTINGS | board→host | ASCII `key=value` pairs joined by `;` |
| 0x04 | LOG | board→host | level u8 (1 error, 2 warning, 3 info), then ASCII text |
| 0x05 | ACK | board→host | `<HB`: cmd_seq, status (0 ok, 1 unknown command, 2 bad value, 3 busy), then ASCII message |
| 0x06 | CMD | host→board | `<H`: cmd_seq, then an ASCII command line |
| 0x10 | CSI | board→host | `<BB8sIQbbBBBBHhhfIIQH` then `csi_len` bytes: src_class, flags, src_id, rx_timestamp_us, cb_time_us, rssi, noise_floor, channel, second, rate, bb_format, sig_len, agc_gain, fft_gain, comp_gain, tx_seq, tx_boot_id, tx_time_us, csi_len |
| 0x20 | PATTERN | board→host | `<IQ`: counter, device_time_us, then data |


`queue_high_water` is the most bytes of record data that have waited in the board's output ring at one time since boot (decided 2026-12-21; the format did not say). A command whose record could not be queued answers ACK status 3 (busy), never 0; protocol version 1 has no counter for a dropped control record, and a missed periodic STATUS shows as a gap in the 1 Hz cadence.

Fixed payload sizes: HELLO 44, STATUS 44, CSI 56, PATTERN 12.

- `build` and `idf_version` are ASCII, NUL-padded. `chip_rev` is major×100 + minor. `boot_id` is random at each power-up.
- CSI `src_class`: 0 rig sender, 1 named device, 2 ambient. `src_id`: the MAC followed by two zero bytes, or an 8-byte pseudonym.
- CSI `flags`: bit 0 first_word_invalid, bit 1 estimate valid, bit 2 sender LED lit, bit 3 gain frozen.
- CSI `rx_timestamp_us` is the 32-bit MAC timer at reception and wraps. `cb_time_us` is the 64-bit `esp_timer` reading taken in the callback.
- CSI bytes are as delivered: signed 8-bit pairs, imaginary first.
- A full HE20 record is 10 + 56 + 490 = 556 bytes; 200 per second is 111,200 bytes/s.

**Commands:** `hello`, `ping`, `status`, `get`, `set <key>=<value> ...`, `pattern start size=<n> rate=<hz>`, `pattern stop`, `reboot`.

**Settings in this plan:** `role` (`idle`, `receiver`), `band` (`2g`, `5g`), `channel`, `mode` (`ht20`, `ht40`, `he20`), `named` (up to four MACs, comma-separated). Defaults: `role=idle;band=2g;channel=6;mode=ht20;named=`. Valid channels: 1 to 11 on `2g`; 36, 40, 44, 48, 149, 153, 157, 161, 165 on `5g`.

**Test pattern.** Byte `i` of the data for record `counter`, all arithmetic modulo 2³²:

```
x = counter*0x9E3779B1 + i*0x85EBCA6B + 0x165667B1
x ^= x >> 15;  x *= 0x2C1B3C6D
x ^= x >> 12;  x *= 0x297A2D39
x ^= x >> 15;  byte = x & 0xFF
```

Known answers, used on both sides:

| Input | Result (hex) |
|---|---|
| CRC-32 of `b"123456789"` | `CBF43926` |
| `encode_record(0x04, b"\x02hi")` | `c51d0401030002686925be117f` |
| `encode_record(0x02, b"")` | `c51d02010000a07d8f8a` |
| pattern(0, 8) | `53cb3dd9df42ed56` |
| pattern(1, 8) | `92a25a95230e20df` |
| pattern(4294967295, 4) | `901c6580` |
| pattern(12345, 16) | `9301ba974bef7b82910264fa8deb9ff6` |

## File structure

```
csi_rig/
├── __init__.py        empty
├── README.md          what this is, commands, pointer to the spec
├── BOARDS.md          one row per board: MAC, chip, revision, flash, PSRAM, USB ids, verdict
├── protocol.py        framing, CRC, typed records            Task 1
├── testpattern.py     pattern_bytes                           Task 2
├── simulator.py       simulated receiver with faults          Task 2
├── rawlog.py          verbatim bytes + read-time index        Task 3
├── decode.py          raw → arrays                            Task 4
├── accounting.py      loss report, pattern verdict            Task 5
├── clockfit.py        device clock → host clock               Task 6
├── serial_link.py     port filter, BoardLink                  Task 7
├── board.py           CLI: list, hello, cmd                   Task 8
├── soak.py            CLI: soak and capacity ramp             Task 8
└── firmware/
    ├── CMakeLists.txt, sdkconfig.defaults, sdkconfig.uart, TOOLCHAIN.md, LINK_CAPACITY.md
    └── main/
        ├── CMakeLists.txt, Kconfig.projbuild
        ├── app_main.c     boot, self-test, start tasks        Tasks 9, 10
        ├── proto.h/.c     framing, CRC, packed structs        Task 10
        ├── link.h/.c      serial backends                     Task 10
        ├── out.h/.c       the one queue every record takes    Task 10
        ├── status.h/.c    counters, 1 Hz STATUS               Task 10
        ├── cmd.h/.c       inbound CMD parser and dispatch     Task 10
        ├── settings.h/.c  NVS-backed settings                 Task 11
        ├── pattern.h/.c   test pattern                        Task 12
        └── csi.h/.c       named-device CSI                    Task 13
tests/
├── conftest.py            --csi-port option, HIL fixtures     Task 7
├── csi_fakes.py           FakeSerial, FakeBoard               Task 7
├── test_csi_protocol.py, test_csi_simulator.py, test_csi_rawlog.py,
│   test_csi_decode.py, test_csi_accounting.py, test_csi_clockfit.py,
│   test_csi_serial_link.py, test_csi_soak.py
└── test_csi_hil.py        runs only with --csi-port           Tasks 10 to 13
```

Every `tests/test_csi_*.py` starts the way `tests/test_doppler_915.py` does:

```python
import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
```

---

# Step 0: host side, no hardware

### Task 1: Wire protocol

**Files:** Create `csi_rig/__init__.py`, `csi_rig/protocol.py`. Test `tests/test_csi_protocol.py`.

**Interfaces:**
- Produces:

```python
SYNC = b"\xC5\x1D"; PROTOCOL_VERSION = 1; MAX_PAYLOAD = 1024
T_HELLO, T_STATUS, T_SETTINGS, T_LOG, T_ACK, T_CMD, T_CSI, T_PATTERN = 1, 2, 3, 4, 5, 6, 0x10, 0x20
HELLO_FMT, STATUS_FMT, CSI_FMT, PATTERN_FMT          # the struct strings in the table above
class ProtocolError(ValueError)
def crc32(data: bytes) -> int
def encode_record(rtype: int, payload: bytes) -> bytes        # ProtocolError if payload > MAX_PAYLOAD
@dataclass(frozen=True)
class Record: rtype: int; payload: bytes; offset: int; end: int   # absolute stream offsets, end exclusive
@dataclass
class FrameStats: records: int = 0; crc_failures: int = 0; bytes_skipped: int = 0
class FrameReader:
    def __init__(self, start_offset: int = 0)
    def feed(self, data: bytes) -> list[Record]
    def finish(self) -> list[Record]      # end of stream: resolve whatever is still held
    stats: FrameStats
    pending: int                          # bytes held, waiting for more
# One dataclass per record type, field names exactly as in the table, each with
#   pack(self) -> bytes   and   @classmethod unpack(cls, payload: bytes) -> Self   (ProtocolError if malformed)
Hello, Status, CsiRecord, PatternRecord, Ack, Cmd, LogLine
# CsiRecord has a trailing `csi: bytes`; PatternRecord a trailing `data: bytes`;
# Ack and LogLine a trailing `text: str`; Cmd is (cmd_seq: int, line: str).
# Hello.mac and CsiRecord.src_id are bytes. Hello.build and Hello.idf_version are str, NUL padding stripped.
```

- [x] **Step 1: Write the failing tests**

```python
def test_crc_known_answer():
    assert p.crc32(b"123456789") == 0xCBF43926

def test_encode_matches_reference_bytes():
    assert p.encode_record(p.T_LOG, b"\x02hi").hex() == "c51d0401030002686925be117f"
    assert p.encode_record(p.T_STATUS, b"").hex() == "c51d02010000a07d8f8a"

def test_payload_sizes():
    sizes = [struct.calcsize(f) for f in (p.HELLO_FMT, p.STATUS_FMT, p.CSI_FMT, p.PATTERN_FMT)]
    assert sizes == [44, 44, 56, 12]

def test_round_trip_every_type():
    for rec in SAMPLES:        # one of each dataclass; the CsiRecord carries 490 csi bytes
        assert type(rec).unpack(rec.pack()) == rec

def test_unpack_rejects_short_payload():
    with pytest.raises(p.ProtocolError):
        p.Status.unpack(b"\x00" * 43)

def test_reader_recovers_after_garbage():
    a, b = p.encode_record(p.T_LOG, b"\x03one"), p.encode_record(p.T_LOG, b"\x03two")
    r = p.FrameReader()
    out = r.feed(b"\x00\xff\x11" + a + b"\xc5\x99" + b)
    assert [x.payload for x in out] == [b"\x03one", b"\x03two"]
    assert r.stats.bytes_skipped == 5 and r.stats.crc_failures == 0

def test_corrupted_record_costs_only_itself():
    recs = [p.encode_record(p.T_LOG, bytes([3]) + n) for n in (b"one", b"two", b"three")]
    bad = bytearray(recs[1]); bad[8] ^= 0x10
    r = p.FrameReader()
    out = r.feed(recs[0] + bytes(bad) + recs[2]) + r.finish()
    assert [x.payload[1:] for x in out] == [b"one", b"three"]
    assert r.stats.crc_failures == 1

def test_sync_bytes_inside_payload():
    rec = p.encode_record(p.T_LOG, b"\x03" + p.SYNC * 20)
    assert len(p.FrameReader().feed(rec + rec)) == 2

def test_byte_at_a_time_equals_all_at_once():
    stream = STREAM_WITH_FAULTS            # 50 records, garbage runs, three bit flips
    whole = p.FrameReader(); a = whole.feed(stream) + whole.finish()
    slow = p.FrameReader(); b = [x for i in range(len(stream)) for x in slow.feed(stream[i:i+1])] + slow.finish()
    assert a == b and whole.stats == slow.stats

def test_bad_length_or_version_does_not_stall():
    good = p.encode_record(p.T_LOG, b"\x03ok")
    for header in (p.SYNC + bytes([p.T_LOG, 1, 0xFF, 0xFF]), p.SYNC + bytes([p.T_LOG, 9, 2, 0])):
        assert [x.payload for x in p.FrameReader().feed(header + good)] == [b"\x03ok"]

def test_finish_recovers_records_behind_a_false_start():
    tail = [p.encode_record(p.T_LOG, bytes([3, i])) for i in range(3)]
    false_start = p.SYNC + bytes([p.T_LOG, 1, 0xE8, 0x03]) + b"\x00" * 20      # claims 1000 bytes
    r = p.FrameReader()
    out = r.feed(false_start + b"".join(tail))
    assert out == []                        # still waiting for 1000 bytes
    assert len(r.finish()) == 3 and r.pending == 0

def test_offsets_and_accounting_invariant():
    stream = STREAM_WITH_FAULTS
    r = p.FrameReader(start_offset=1000)
    out = r.feed(stream) + r.finish()
    assert all(stream[x.offset-1000:x.offset-998] == p.SYNC for x in out)
    assert sum(x.end - x.offset for x in out) + r.stats.bytes_skipped == len(stream)
```

- [x] **Step 2: Run to verify failure.** `python -m pytest tests/test_csi_protocol.py -q` fails with `ModuleNotFoundError: csi_rig`.

- [x] **Step 3: Implement `csi_rig/protocol.py`.** `crc32` is `zlib.crc32`. The reader's rules, which the signatures do not fix:

  1. Search for `SYNC` from the current position. Every byte passed over adds one to `bytes_skipped`.
  2. With six header bytes in hand, read version and length. If version is not 1 or length exceeds `MAX_PAYLOAD`, skip one byte and go to 1.
  3. Wait until `6 + length + 4` bytes are in hand.
  4. If the CRC matches, emit the record and move past it. If not, add one to `crc_failures`, skip one byte, go to 1.
  5. A rejection never discards more than one byte, so a real record that begins inside a rejected candidate is still found.
  6. `finish()` skips one byte past a candidate that cannot complete, without counting a CRC failure, and repeats until nothing is held.

- [x] **Step 4: Run to verify pass.** `python -m pytest tests/test_csi_protocol.py -q` reports 12 passed.

- [x] **Step 5: Commit.** `git add csi_rig tests/test_csi_protocol.py && git commit -m "csi_rig: wire protocol and frame reader"`

### Task 2: Test pattern and simulated receiver

**Files:** Create `csi_rig/testpattern.py`, `csi_rig/simulator.py`. Test `tests/test_csi_simulator.py`.

**Interfaces:**
- Consumes: Task 1 `encode_record`, `Hello`, `Status`, `CsiRecord`, `PatternRecord`, `FrameReader`.
- Produces:

```python
def pattern_bytes(counter: int, n: int) -> bytes          # vectorised with numpy uint64, masked to 32 bits

@dataclass
class SimConfig:
    seed: int = 1
    kind: str = "csi"                      # "csi" or "pattern"
    duration_s: float = 30.0
    rate_hz: float = 200.0
    data_len: int = 490                    # CSI bytes, or pattern data bytes
    drift_ppm: float = 20.0                # positive: board clock runs fast
    boot_offset_s: float = 5.0             # board clock reading at host time 0
    latency_min_s: float = 0.0015
    latency_jitter_s: float = 0.002        # mean of the exponential part
    stall_every_s: float = 0.0             # 0 none; else a 50 ms host stall this often
    over_air_loss: float = 0.0             # csi only
    serial_drop_runs: tuple = ()           # ((first packet index, count), ...)
    bit_flips: int = 0
    garbage_runs: int = 0
    bad_content_at: tuple = ()             # pattern only: indices with wrong data but a valid CRC
    false_sync_at_end: bool = False
    truncate_tail_bytes: int = 0
    sender_reboot_at: int | None = None
    board_reboot_at_s: float | None = None
    u32_wrap: bool = False

@dataclass
class SimTruth:
    sent: int                    # first to last logged packet of each sender boot, inclusive
    logged: np.ndarray           # shape (n, 2): tx_boot_id, tx_seq (pattern: 0, counter), in stream order
    over_air_lost: np.ndarray    # same columns
    serial_dropped: np.ndarray
    corrupted: np.ndarray
    emit_host_ns: np.ndarray     # per logged row: emission time on the host clock

@dataclass
class SimResult:
    chunks: list[tuple[bytes, int, float]]       # (data, mono_ns, wall) per simulated read
    truth: SimTruth
    cfg: SimConfig
    data: bytes                                  # property: all chunks joined

def simulate(cfg: SimConfig) -> SimResult
```

Simulator rules, all deterministic from `seed`:

1. Packets `k = 0..N−1`, `N = round(duration_s * rate_hz)`, emitted at host time `k / rate_hz`.
2. `tx_boot_id` is `0x11110001` with `tx_seq = k`. From `sender_reboot_at` it is `0x11110002` and `tx_seq` restarts at 0.
3. The first ten and last ten packets of each sender boot never take a fault of any kind. Each other packet is lost over the air with probability `over_air_loss`. Each serial-drop run removes the next `count` surviving packets at or after its index. `bit_flips` distinct surviving CSI or PATTERN records get one flipped bit, placed in the payload or CRC only, so each counts as exactly one CRC failure. HELLO and STATUS records are never corrupted.
4. Board clock: `device_us = (boot_offset_s + t * (1 + drift_ppm * 1e-6)) * 1e6` for host time `t`. `rx_timestamp_us` is that modulo 2³². `cb_time_us` is that plus 40. With `u32_wrap`, `boot_offset_s` is replaced so the wrap falls a third of the way through.
5. Arrival is emission + `latency_min_s` + an exponential draw of mean `latency_jitter_s`. Arrivals inside a stall move to its end. Arrivals are forced non-decreasing.
6. The stream opens with a HELLO. One STATUS per simulated second carries `dropped_rig` as the serial drops so far. At `board_reboot_at_s` the board clock restarts at 0, a new HELLO with a new `boot_id` is emitted, and the STATUS counters restart.
7. CSI bytes for a packet are `pattern_bytes(tx_seq, data_len)`, `src_class` 0, `src_id` `1a:00:00:00:00:00` plus two zeros.
8. Each garbage run is 1 to 64 random bytes, none equal to `0xC5`, inserted between two records. `false_sync_at_end` inserts `SYNC + bytes([T_LOG, 1, 0xE8, 0x03])` and 20 zero bytes before the last record only, so the 1000-byte candidate can never complete and only `FrameReader.finish()` resolves it, with no CRC failure counted. (Corrected during execution: before the last three records, 1668 bytes followed, the candidate completed mid-stream, and every such stream counted one extra CRC failure.)
9. `truncate_tail_bytes` removes that many bytes from the end; `truth` excludes any record left incomplete.
10. Reads are one chunk per 10 ms of host time, stamped with the latest arrival in the chunk.

- [x] **Step 1: Write the failing tests**

```python
def test_pattern_known_answers():
    assert pattern_bytes(0, 8).hex() == "53cb3dd9df42ed56"
    assert pattern_bytes(1, 8).hex() == "92a25a95230e20df"
    assert pattern_bytes(4294967295, 4).hex() == "901c6580"
    assert pattern_bytes(12345, 16).hex() == "9301ba974bef7b82910264fa8deb9ff6"
    assert pattern_bytes(5, 0) == b""

def test_same_seed_same_bytes():
    cfg = SimConfig(seed=3, duration_s=5, over_air_loss=0.05, bit_flips=4, garbage_runs=3)
    assert simulate(cfg).data == simulate(cfg).data
    assert simulate(cfg).data != simulate(replace(cfg, seed=4)).data

def test_clean_stream_frames_completely():
    res = simulate(SimConfig(duration_s=5))
    r = FrameReader(); recs = r.feed(res.data) + r.finish()
    assert sum(x.rtype == T_CSI for x in recs) == 1000 == res.truth.sent
    assert r.stats.crc_failures == 0 and r.stats.bytes_skipped == 0

def test_truth_partitions_what_was_sent():
    t = simulate(SimConfig(duration_s=20, over_air_loss=0.03, serial_drop_runs=((500, 9),), bit_flips=5)).truth
    parts = [t.logged, t.over_air_lost, t.serial_dropped, t.corrupted]
    keys = [set(map(tuple, a)) for a in parts]
    assert sum(len(k) for k in keys) == t.sent == len(set().union(*keys))
    assert len(t.serial_dropped) == 9 and len(t.corrupted) == 5

def test_pattern_kind_emits_pattern_records():
    res = simulate(SimConfig(kind="pattern", duration_s=2, rate_hz=400, data_len=534))
    r = FrameReader(); recs = [x for x in r.feed(res.data) if x.rtype == T_PATTERN]
    assert len(recs) == 800 and all(x.end - x.offset == 556 for x in recs)
```

- [x] **Step 2: Run to verify failure.** `python -m pytest tests/test_csi_simulator.py -q` fails on import.
- [x] **Step 3: Implement `testpattern.py` and `simulator.py`** to the rules above.
- [x] **Step 4: Run to verify pass.** 5 passed.
- [x] **Step 5: Commit.** `git commit -m "csi_rig: test pattern and simulated receiver"`

### Task 3: Raw log

**Files:** Create `csi_rig/rawlog.py`. Test `tests/test_csi_rawlog.py`.

**Interfaces:**
- Produces:

```python
INDEX_DTYPE = np.dtype([("offset", "<u8"), ("mono_ns", "<u8"), ("wall", "<f8")])
class RawWriter:                                   # also a context manager
    def __init__(self, stem: Path)                 # creates <stem>.raw and <stem>.index; FileExistsError if either exists
    def write(self, data: bytes, mono_ns: int, wall: float) -> None
    def close(self) -> None
    bytes_written: int
def read_raw(stem: Path) -> tuple[np.ndarray, np.ndarray]      # (uint8 memmap of the raw bytes, index rows)
def arrival_of(index: np.ndarray, byte_pos: np.ndarray) -> np.ndarray   # index row of the read that delivered each byte
```

`write` appends the data, flushes the raw file, then appends and flushes one index row holding the offset of the data's first byte. Empty data writes nothing. `read_raw` drops index rows that point past the end of the raw file. `arrival_of` is `np.searchsorted(index["offset"], byte_pos, side="right") - 1`.

- [x] **Step 1: Write the failing tests**

```python
def test_bytes_are_verbatim(tmp_path):
    res = simulate(SimConfig(duration_s=3, garbage_runs=4, bit_flips=2))
    with RawWriter(tmp_path / "rx") as w:
        for data, mono, wall in res.chunks:
            w.write(data, mono, wall)
    raw, index = read_raw(tmp_path / "rx")
    assert raw.tobytes() == res.data
    assert index["offset"][0] == 0 and np.all(np.diff(index["offset"]) > 0)
    assert list(index["mono_ns"]) == [c[1] for c in res.chunks if c[0]]

def test_refuses_to_overwrite(tmp_path):
    RawWriter(tmp_path / "rx").close()
    with pytest.raises(FileExistsError):
        RawWriter(tmp_path / "rx")

def test_readable_without_close(tmp_path):
    w = RawWriter(tmp_path / "rx"); w.write(b"abc", 10, 1.0); w.write(b"de", 20, 2.0)
    raw, index = read_raw(tmp_path / "rx")
    assert raw.tobytes() == b"abcde" and list(index["offset"]) == [0, 3]

def test_arrival_of():
    index = np.array([(0, 10, 1.0), (3, 20, 2.0), (5, 30, 3.0)], dtype=INDEX_DTYPE)
    assert list(arrival_of(index, np.array([0, 2, 3, 4, 5, 99]))) == [0, 0, 1, 1, 2, 2]

def test_torn_index_is_tolerated(tmp_path):
    with RawWriter(tmp_path / "rx") as w:
        w.write(b"abc", 10, 1.0); w.write(b"de", 20, 2.0)
    with open(tmp_path / "rx.index", "ab") as f:
        f.write(b"\x01" * 11)                       # half a row
    raw, index = read_raw(tmp_path / "rx")
    assert len(index) == 2
```

- [x] **Step 2: Run to verify failure.**
- [x] **Step 3: Implement `rawlog.py`.**
- [x] **Step 4: Run to verify pass.** 5 passed.
- [x] **Step 5: Commit.** `git commit -m "csi_rig: verbatim raw log with read-time index"`

### Task 4: Decoder

**Files:** Create `csi_rig/decode.py`. Test `tests/test_csi_decode.py`.

**Interfaces:**
- Consumes: Task 1 records and `FrameReader`; Task 2 `pattern_bytes`; Task 3 `read_raw`, `arrival_of`.
- Produces:

```python
CSI_META_DTYPE     # every CSI header field by name, then ("arrival_mono_ns", "<u8"), ("raw_offset", "<u8")
STATUS_DTYPE       # every STATUS field by name, then the same two
PATTERN_DTYPE = np.dtype([("counter", "<u4"), ("device_time_us", "<u8"), ("data_len", "<u2"),
                          ("data_ok", "?"), ("arrival_mono_ns", "<u8"), ("raw_offset", "<u8")])
@dataclass
class Decoded:
    csi_meta: np.ndarray               # stream order
    csi: np.ndarray                    # int8, shape (n, widest csi_len), zero-padded
    status: np.ndarray
    pattern: np.ndarray
    hellos: list                       # (raw_offset, Hello)
    settings: list                     # (raw_offset, str)
    logs: list                         # (raw_offset, level, text)
    frame: FrameStats
    tail_bytes_skipped: int            # bytes given up on by finish()
    record_bytes: int                  # total bytes of accepted records
def decode_stream(raw, index: np.ndarray | None = None) -> Decoded     # raw: bytes or uint8 array
def decode_file(stem: Path) -> Decoded
def save_decoded(d: Decoded, path: Path) -> None                        # np.savez_compressed
def load_decoded(path: Path) -> Decoded
def csi_complex(row: np.ndarray, csi_len: int) -> np.ndarray            # complex64: real = bytes[1::2], imag = bytes[0::2]
```

A record's arrival is the index row of the read that delivered its last byte. With no index, arrivals are 0. `data_ok` is `data == pattern_bytes(counter, len(data))`. The raw input is fed to the reader in 1 MB pieces. A record whose payload will not unpack counts in `frame.crc_failures` and is otherwise ignored.

- [x] **Step 1: Write the failing tests**

```python
def test_clean_stream_decodes_completely():
    res = simulate(SimConfig(duration_s=5))
    d = decode_stream(res.data)
    assert len(d.csi_meta) == 1000 and list(d.csi_meta["tx_seq"]) == list(range(1000))
    assert d.csi.shape == (1000, 490) and d.csi.dtype == np.int8
    for i in (0, 499, 999):
        assert d.csi[i].tobytes() == pattern_bytes(i, 490)
    assert d.frame.crc_failures == 0 and d.frame.bytes_skipped == 0 and len(d.hellos) == 1
    assert 4 <= len(d.status) <= 6

def test_arrival_times_come_from_the_index(tmp_path):
    res = simulate(SimConfig(duration_s=3))
    with RawWriter(tmp_path / "rx") as w:
        for c in res.chunks: w.write(*c)
    d = decode_file(tmp_path / "rx")
    lag_ns = d.csi_meta["arrival_mono_ns"].astype(np.int64) - res.truth.emit_host_ns
    assert lag_ns.min() >= 1_500_000 and np.median(lag_ns) < 15_000_000

def test_truncated_tail():
    res = simulate(SimConfig(duration_s=3, truncate_tail_bytes=100))
    d = decode_stream(res.data)
    assert [tuple(x) for x in zip(d.csi_meta["tx_boot_id"], d.csi_meta["tx_seq"])] == [tuple(x) for x in res.truth.logged]
    assert d.tail_bytes_skipped > 0

def test_csi_complex_is_imaginary_first():
    row = np.array([3, 4, -2, 5], dtype=np.int8)
    assert list(csi_complex(row, 4)) == [4 + 3j, 5 - 2j]

def test_mixed_csi_lengths_are_padded():
    a = replace(SAMPLE_CSI, csi_len=114, csi=bytes(range(114)))
    b = replace(SAMPLE_CSI, csi_len=490, csi=pattern_bytes(1, 490))
    d = decode_stream(encode_record(T_CSI, a.pack()) + encode_record(T_CSI, b.pack()))
    assert d.csi.shape == (2, 490) and list(d.csi_meta["csi_len"]) == [114, 490]
    assert not d.csi[0, 114:].any()

def test_save_load_round_trip(tmp_path):
    d = decode_stream(simulate(SimConfig(duration_s=2, bit_flips=2)).data)
    save_decoded(d, tmp_path / "d.npz"); e = load_decoded(tmp_path / "d.npz")
    assert np.array_equal(d.csi, e.csi) and np.array_equal(d.csi_meta, e.csi_meta)
    assert d.frame == e.frame and d.hellos == e.hellos
```

- [x] **Step 2: Run to verify failure.**
- [x] **Step 3: Implement `decode.py`.**
- [x] **Step 4: Run to verify pass.** 6 passed.
- [x] **Step 5: Commit.** `git commit -m "csi_rig: decoder from raw log to arrays"`

### Task 5: Loss accounting and pattern verdict (the step 0 gate)

**Files:** Create `csi_rig/accounting.py`. Test `tests/test_csi_accounting.py`.

**Interfaces:**
- Consumes: Task 4 `Decoded`.
- Produces:

```python
@dataclass
class LossReport:
    sent: int; logged: int; missing: int; duplicates: int; out_of_order: int
    serial_dropped: int; crc_failures: int; over_air: int; sender_boots: int
    gaps: np.ndarray                    # shape (n, 3): tx_boot_id, first missing tx_seq, run length
def account_loss(d: Decoded) -> LossReport      # rows with src_class 0 only

@dataclass
class PatternReport:
    received: int; expected: int; missing: int; bad_content: int
    crc_failures: int; serial_dropped: int
    duration_s: float; bytes_per_s: float; passed: bool
def verify_pattern(d: Decoded) -> PatternReport
```

Definitions:
- Per sender boot: sent is highest minus lowest `tx_seq` plus one. `sent` is the sum over boots. `logged` counts distinct (boot, seq). `duplicates` is rows minus distinct. `missing` is sent minus logged. `out_of_order` counts non-duplicate rows whose seq is below the highest already seen in that boot.
- `serial_dropped`: split STATUS rows into board-boot segments at each HELLO. For each segment take its last `dropped_rig`, minus zero if the segment begins with a HELLO, else minus its first `dropped_rig`. Sum the segments.
- `over_air = max(missing - serial_dropped - crc_failures, 0)`.
- Pattern: `expected` is highest minus lowest counter plus one. `bad_content` counts rows with `data_ok` false. `duration_s` runs from first to last arrival. `bytes_per_s` is the PATTERN records' total size, 22 + `data_len` each, over that duration, or 0 when the duration is 0. `passed` requires `received > 0` and `missing`, `bad_content`, `crc_failures`, `serial_dropped` all zero.

- [x] **Step 1: Write the failing tests**

```python
GATE = SimConfig(seed=7, duration_s=60, over_air_loss=0.02, serial_drop_runs=((2000, 37), (9000, 5)),
                 bit_flips=11, garbage_runs=6, sender_reboot_at=7000,
                 false_sync_at_end=True, truncate_tail_bytes=123)

def test_every_injected_fault_is_recovered_exactly():
    res = simulate(GATE); t = res.truth
    d = decode_stream(res.data); rep = account_loss(d)
    got = list(zip(d.csi_meta["tx_boot_id"].tolist(), d.csi_meta["tx_seq"].tolist()))
    assert got == [tuple(x) for x in t.logged.tolist()]
    assert all(d.csi[i].tobytes() == pattern_bytes(s, 490) for i, (_, s) in enumerate(got))
    assert rep.sent == t.sent and rep.logged == len(t.logged) and rep.sender_boots == 2
    assert rep.serial_dropped == 42 and rep.crc_failures == 11
    assert rep.over_air == len(t.over_air_lost)
    assert rep.duplicates == 0 and rep.out_of_order == 0
    missing = {(b, s + i) for b, s, n in rep.gaps.tolist() for i in range(n)}
    lost = [t.over_air_lost, t.serial_dropped, t.corrupted]
    assert missing == {tuple(x) for a in lost for x in a.tolist()}

def test_clean_stream_reports_no_loss():
    rep = account_loss(decode_stream(simulate(SimConfig(duration_s=10)).data))
    assert (rep.missing, rep.serial_dropped, rep.over_air, len(rep.gaps)) == (0, 0, 0, 0)

def test_duplicates_and_reordering_are_counted():
    recs = [encode_record(T_CSI, replace(SAMPLE_CSI, tx_seq=s).pack()) for s in (0, 1, 1, 3, 2, 4)]
    rep = account_loss(decode_stream(b"".join(recs)))
    assert (rep.sent, rep.logged, rep.duplicates, rep.out_of_order, rep.missing) == (5, 5, 1, 1, 0)

def test_board_reboot_does_not_lose_the_drop_count():
    cfg = SimConfig(duration_s=20, serial_drop_runs=((500, 7), (3000, 4)), board_reboot_at_s=10)
    assert account_loss(decode_stream(simulate(cfg).data)).serial_dropped == 11

PAT = SimConfig(kind="pattern", duration_s=10, rate_hz=400, data_len=534)

def test_pattern_passes_when_clean():
    rep = verify_pattern(decode_stream(*stream_and_index(simulate(PAT))))
    assert rep.passed and rep.received == rep.expected == 4000
    assert abs(rep.bytes_per_s - 556 * 400) < 0.01 * 556 * 400

def test_pattern_fails_on_drops():
    rep = verify_pattern(decode_stream(simulate(replace(PAT, serial_drop_runs=((100, 5),))).data))
    assert not rep.passed and rep.missing == 5 and rep.serial_dropped == 5

def test_pattern_fails_on_wrong_content_with_a_valid_crc():
    rep = verify_pattern(decode_stream(simulate(replace(PAT, bad_content_at=(77,))).data))
    assert not rep.passed and rep.bad_content == 1 and rep.crc_failures == 0

def test_pattern_fails_when_nothing_arrives():
    assert not verify_pattern(decode_stream(b"")).passed
```

`stream_and_index(res)` is a test helper that returns the joined bytes and an index array built from `res.chunks`.

- [x] **Step 2: Run to verify failure.**
- [x] **Step 3: Implement `accounting.py`.**
- [x] **Step 4: Run to verify pass.** 8 passed. `test_every_injected_fault_is_recovered_exactly` passing is the spec's step 0 gate.
- [x] **Step 5: Commit.** `git commit -m "csi_rig: loss accounting and pattern verdict"`

### Task 6: Clock fit

**Files:** Create `csi_rig/clockfit.py`. Test `tests/test_csi_clockfit.py`.

**Interfaces:**
- Produces:

```python
class ClockFitError(ValueError)
def unwrap_u32(values: np.ndarray) -> np.ndarray            # uint64; adds 2**32 after each fall of more than 2**31
# SUPERSEDED: split_boots was removed after the step 0 review; see "Corrections" near the top.
def split_boots(device_us: np.ndarray) -> list[slice]       # new segment wherever device time falls by more than 1 s
@dataclass
class ClockFit:
    a_ns: float; b_ns_per_us: float; t0_us: int; n_points: int; resid_mad_ns: float
    drift_ppm: float                                         # property: (1000 / b_ns_per_us - 1) * 1e6; positive = board fast
    def to_host_ns(self, device_us: np.ndarray) -> np.ndarray   # a_ns + b_ns_per_us * (device_us - t0_us)
def fit_clock(device_us: np.ndarray, arrival_ns: np.ndarray, window_s: float = 2.0) -> ClockFit
```

The fit, which the signature does not fix:
1. `t0_us = device_us[0]`. `d = arrival_ns - 1000 * (device_us - t0_us)`, in float64.
2. Cut device time into windows of `window_s`. In each keep the one record with the smallest `d`.
3. Fewer than three windows raises `ClockFitError`.
4. Least-squares line of those `d` against `device_us - t0_us`. Drop points whose residual exceeds the median residual plus 3 × 1.4826 × MAD. Fit once more.
5. `b_ns_per_us = 1000 + slope`, `a_ns` is the intercept, `resid_mad_ns` is from the second fit.

- [x] **Step 1: Write the failing tests**

```python
def _fit(cfg):
    res = simulate(cfg); d = decode_stream(*stream_and_index(res))
    dev = unwrap_u32(d.csi_meta["rx_timestamp_us"])
    return fit_clock(dev, d.csi_meta["arrival_mono_ns"]), dev, res

@pytest.mark.parametrize("ppm", [20.0, -35.0])
def test_recovers_drift_and_offset(ppm):
    fit, dev, res = _fit(SimConfig(duration_s=120, drift_ppm=ppm, stall_every_s=7))
    assert abs(fit.drift_ppm - ppm) < 1.0
    err_ns = fit.to_host_ns(dev) - (res.truth.emit_host_ns + 1_500_000)
    assert np.abs(err_ns).max() < 200_000

def test_two_receivers_agree_on_every_packet():
    a, dev_a, _ = _fit(SimConfig(seed=1, duration_s=120, drift_ppm=20, boot_offset_s=5))
    b, dev_b, _ = _fit(SimConfig(seed=2, duration_s=120, drift_ppm=-12, boot_offset_s=900, latency_jitter_s=0.004))
    diff = a.to_host_ns(dev_a) - b.to_host_ns(dev_b)
    spread = 1.4826 * np.median(np.abs(diff - np.median(diff)))
    assert spread < 200_000 and abs(np.polyfit(np.arange(len(diff)), diff, 1)[0] * len(diff)) < 200_000

def test_unwrap_u32():
    v = np.array([2**32 - 10, 2**32 - 1, 3, 500, 2**31 + 7, 4], dtype=np.uint32)
    assert list(unwrap_u32(v)) == [2**32 - 10, 2**32 - 1, 2**32 + 3, 2**32 + 500, 2**32 + 2**31 + 7, 2**33 + 4]

def test_wrap_then_fit():
    fit, _, _ = _fit(SimConfig(duration_s=120, drift_ppm=20, u32_wrap=True))
    assert abs(fit.drift_ppm - 20) < 1.0

def test_split_boots():
    dev = np.array([10, 20, 30, 5_000_000, 1, 2, 3], dtype=np.uint64)
    assert split_boots(dev) == [slice(0, 4), slice(4, 7)]

def test_fit_refuses_too_little_data():
    with pytest.raises(ClockFitError):
        fit_clock(np.arange(0, 3_000_000, 5000, dtype=np.uint64), np.arange(600, dtype=np.uint64) * 5_000_000)
```

`test_two_receivers_agree_on_every_packet` is the spec's gate G2 in miniature: the same packets, two clocks, two fits.

- [x] **Step 2: Run to verify failure.**
- [x] **Step 3: Implement `clockfit.py`.**
- [x] **Step 4: Run to verify pass.** 7 passed.
- [x] **Step 5: Commit.** `git commit -m "csi_rig: device-to-host clock fit"`

### Task 7: Serial link

**Files:** Create `csi_rig/serial_link.py`, `tests/conftest.py`, `tests/csi_fakes.py`. Test `tests/test_csi_serial_link.py`.

**Interfaces:**
- Consumes: Task 1, Task 3 `RawWriter`.
- Produces:

```python
KNOWN_USB_IDS: set[tuple[int, int]] = {(0x303A, 0x1001)}     # Espressif USB Serial/JTAG; Task 9 confirms it and adds the bridge
class LinkTimeout(TimeoutError); class LinkClosed(ConnectionError)
@dataclass
class PortInfo: device: str; vid: int | None; pid: int | None; serial_number: str | None; description: str
def all_ports(_list=serial.tools.list_ports.comports) -> list[PortInfo]      # lists only; opens nothing
def candidate_ports(extra: Iterable[str] = (), _list=...) -> list[PortInfo]  # known ids plus the named extras; nothing else
class BoardLink:
    def __init__(self, ser, raw: RawWriter | None = None, clock=time.monotonic_ns, wall=time.time)
    @classmethod
    def open(cls, port: str, baud: int = 3_000_000, raw: RawWriter | None = None) -> "BoardLink"
    def send_cmd(self, line: str, timeout: float = 2.0) -> Ack
    def hello(self, timeout: float = 2.0) -> Hello
    def take_records(self) -> list[Record]        # everything decoded since the last call
    def close(self) -> None
    closed: bool
    error: Exception | None
def find_boards(extra: Iterable[str] = (), _open=BoardLink.open) -> tuple[list[tuple[PortInfo, Hello]], list[str]]
    # second item: one line per port skipped, with the reason
```

- `open` creates the port with DTR and RTS held false before opening, so opening does not reset the board.
- A reader thread calls `ser.read(ser.in_waiting or 1)` with a 50 ms timeout, stamps the time as soon as it returns, writes to `raw` first, then feeds a `FrameReader`.
- If the read raises `serial.SerialException` or `OSError`, the thread stores it in `error`, closes `raw`, sets `closed`, and ends. It never raises.
- `send_cmd` numbers commands from 1, wraps at 65535, and returns the ACK with the same `cmd_seq`.
- `tests/csi_fakes.py` provides `FakeSerial` (in-memory duplex with `read`, `write`, `in_waiting`, `timeout`, `close`, and `fail_after(n_bytes)`) and `FakeBoard(serial, rate_hz=..., drop_at=(), drop_above_rate=None)`, which answers `hello`, `ping`, `pattern start`, `pattern stop` and streams PATTERN and STATUS records against a fake clock.
- `tests/conftest.py` adds `--csi-port` (default none), a `hil` marker that skips without it, and for the hardware tests a `csi_port` fixture, a `link` fixture that opens the port, a `raw_write` fixture that writes bytes straight to that port, and `wait_for_port(port, timeout_s)`.
- For the tests below it also provides `fake_serial`, `board_link` (a `BoardLink` on a `FakeBoard`), `silent_link` (a `BoardLink` on a `FakeSerial` that never answers), `wait_until(pred, timeout=2.0)`, and `FakeListed(device, vid, pid)`, which stands in for a pyserial port listing entry.

- [x] **Step 1: Write the failing tests**

```python
def test_candidate_ports_only_known_ids():
    ports = [FakeListed("COM3", 0x1546, 0x01A7), FakeListed("COM4", 0x1D50, 0x6089),
             FakeListed("COM7", 0x303A, 0x1001), FakeListed("COM8", None, None)]
    assert [x.device for x in candidate_ports(_list=lambda: ports)] == ["COM7"]
    assert [x.device for x in candidate_ports(extra=["COM8"], _list=lambda: ports)] == ["COM7", "COM8"]

def test_send_cmd_returns_matching_ack(board_link):
    assert board_link.send_cmd("ping").text == "pong"
    assert board_link.send_cmd("bogus").status == 1

def test_send_cmd_times_out(silent_link):
    t0 = time.monotonic()
    with pytest.raises(LinkTimeout):
        silent_link.send_cmd("ping", timeout=0.3)
    assert time.monotonic() - t0 < 1.0

def test_every_byte_reaches_the_raw_log(tmp_path, fake_serial):
    fake_serial.inject(b"\x00\x01garbage" + encode_record(T_LOG, b"\x03hi"))
    link = BoardLink(fake_serial, raw=RawWriter(tmp_path / "rx")); wait_until(lambda: link.take_records()); link.close()
    assert read_raw(tmp_path / "rx")[0].tobytes() == fake_serial.everything_sent

def test_unplug_mid_stream(tmp_path, fake_serial):
    fake_serial.inject(b"x" * 5000); fake_serial.fail_after(3000)
    link = BoardLink(fake_serial, raw=RawWriter(tmp_path / "rx")); wait_until(lambda: link.closed)
    assert isinstance(link.error, serial.SerialException)
    raw, index = read_raw(tmp_path / "rx")
    assert len(raw) == 3000 and index["offset"][-1] < 3000
    with pytest.raises(LinkClosed):
        link.send_cmd("ping")

def test_busy_port_is_skipped():
    def busy(port, **kw): raise serial.SerialException("Access is denied")
    boards, skipped = find_boards(extra=["COM9"], _open=busy)
    assert boards == [] and "COM9" in skipped[0] and "denied" in skipped[0]
```

- [x] **Step 2: Run to verify failure.**
- [x] **Step 3: Implement** `serial_link.py`, `csi_fakes.py`, `conftest.py`.
- [x] **Step 4: Run to verify pass.** 6 passed. Then `python -m pytest tests -q` shows every earlier test still passing.
- [x] **Step 5: Commit.** `git commit -m "csi_rig: serial link with port filter and raw-first reader"`

### Task 8: Board and soak tools

**Files:** Create `csi_rig/board.py`, `csi_rig/soak.py`, `csi_rig/README.md`. Test `tests/test_csi_soak.py`.

**Interfaces:**
- Consumes: Task 5 `verify_pattern`, `PatternReport`; Task 4 `decode_file`; Task 7 `BoardLink`, `find_boards`, `all_ports`; Task 3 `RawWriter`.
- Produces:

```python
# soak.py
def check_disk(path: Path, need_bytes: int) -> None             # OSError naming both figures if free < 2 * need_bytes
def soak(link_factory, size: int, rate: float, duration_s: float, out_dir: Path, sleep=time.sleep) -> PatternReport
def ramp(link_factory, out_dir: Path, size: int = 534, rates=(100, 200, 400, 600, 800, 1000, 1500, 2000),
         step_s: float = 20.0, sleep=time.sleep) -> dict       # keys: steps, highest_clean_rate, capacity_bytes_per_s
def main(argv=None) -> int                                      # 0 passed, 1 failed, 2 could not run
# board.py
def main(argv=None) -> int
```

`link_factory(raw: RawWriter) -> BoardLink`. `soak` runs `pattern start`, waits, runs `pattern stop`, waits half a second, closes the link, then decodes `out_dir/board` from disk and writes `out_dir/soak_report.json` holding every `PatternReport` field plus size, rate and the HELLO. `ramp` runs one soak per rate into `out_dir/rate_<n>/` and stops at the first failure; capacity is the measured `bytes_per_s` of the last clean step.

```
python -m csi_rig.board list [--all]         --all lists every port and opens none
python -m csi_rig.board hello --port P
python -m csi_rig.board cmd --port P "set channel=11"
python -m csi_rig.soak --port P --size 534 --rate 400 --duration 600 [--out DIR]
python -m csi_rig.soak --port P --ramp [--out DIR]
```

Default output directory: `data/soak_<YYYYmmdd_HHMMSS>/`. `main` checks the disk before it creates anything.

Test helpers, in `tests/conftest.py`: `fake_board_factory(**faults)` returns a `link_factory` backed by a `FakeBoard`; `fake_sleep` advances the fake clock; `patch_link(monkeypatch, factory)` makes the tools' port opening use it. `soak_main` and `board_main` are the two `main` functions.

- [x] **Step 1: Write the failing tests**

```python
def test_soak_passes_on_a_clean_board(tmp_path, fake_board_factory):
    rep = soak(fake_board_factory(), size=534, rate=400, duration_s=3, out_dir=tmp_path / "s", sleep=fake_sleep)
    assert rep.passed and abs(rep.received - 1200) <= 2
    saved = json.loads((tmp_path / "s" / "soak_report.json").read_text())
    assert saved["passed"] is True and saved["size"] == 534 and saved["hello"]["proto_version"] == 1
    assert (tmp_path / "s" / "board.raw").stat().st_size > 1190 * 556

def test_soak_fails_on_dropped_records(tmp_path, fake_board_factory):
    rep = soak(fake_board_factory(drop_at=(100, 101, 102, 103, 104)), 534, 400, 3, tmp_path / "s", sleep=fake_sleep)
    assert not rep.passed and rep.missing == 5

def test_main_exit_codes(tmp_path, monkeypatch, fake_board_factory):
    patch_link(monkeypatch, fake_board_factory(drop_at=(5,)))
    assert soak_main(["--port", "COM7", "--size", "534", "--rate", "400", "--duration", "2", "--out", str(tmp_path / "a")]) == 1
    monkeypatch.setattr(shutil, "disk_usage", lambda p: (10**12, 10**12, 1000))
    assert soak_main(["--port", "COM7", "--duration", "600", "--out", str(tmp_path / "b")]) == 2
    assert not (tmp_path / "b").exists()

def test_ramp_reports_highest_clean_rate(tmp_path, fake_board_factory):
    out = ramp(fake_board_factory(drop_above_rate=800), tmp_path / "r", step_s=2, sleep=fake_sleep)
    assert out["highest_clean_rate"] == 800 and [s["rate"] for s in out["steps"]] == [100, 200, 400, 600, 800, 1000]
    assert abs(out["capacity_bytes_per_s"] - 556 * 800) < 0.02 * 556 * 800

def test_board_list_all_opens_nothing(capsys, monkeypatch):
    monkeypatch.setattr(BoardLink, "open", lambda *a, **k: pytest.fail("opened a port"))
    assert board_main(["list", "--all"]) == 0
```

- [x] **Step 2: Run to verify failure.**
- [x] **Step 3: Implement** `soak.py`, `board.py`, and `csi_rig/README.md` (what the package is, the commands above, a pointer to the spec and to `protocol.py` as the format's source of truth).
- [x] **Step 4: Run to verify pass.** 5 passed; `python -m pytest tests -q` all green.
- [x] **Step 5: Commit.** `git commit -m "csi_rig: board and soak tools"`

**Step 0 is complete here.** Report to the owner: the gate test result and the full test count.

*Done 2026-12-19 and 20.* Every step 0 box above is ticked. The work was committed in one piece at the owner's request, not task by task: `afb02d7` on branch `csi-rig`, then `e84fb83` (boards identified by asking). Where a task's text above differs from the code, the "Corrections after the step 0 review" section near the top is what was built. Full suite at the end of step 0: 252 passed, 2 skipped (the two need a board).

---

# Step 1: one board

### Task 9: Toolchain, a firmware project that builds, and the genuineness check

**Files:** Create `csi_rig/firmware/CMakeLists.txt`, `csi_rig/firmware/sdkconfig.defaults`, `csi_rig/firmware/sdkconfig.uart`, `csi_rig/firmware/TOOLCHAIN.md`, `csi_rig/firmware/main/CMakeLists.txt`, `csi_rig/firmware/main/Kconfig.projbuild`, `csi_rig/firmware/main/app_main.c`, `csi_rig/BOARDS.md`. Modify `.gitignore`, `csi_rig/serial_link.py` (`KNOWN_USB_IDS`).

**Interfaces:**
- Produces: a project that builds for `esp32c5` in two variants, and `KNOWN_USB_IDS` extended with the bridge's ids.

This installs ESP-IDF v6.1.1 on lion-o, several GB under the installer's default location on C:. C: had 101.7 GB free on 2026-12-19.

*Steps 1 to 4 were done on 2026-12-20, before the board arrived. `csi_rig/firmware/TOOLCHAIN.md` records what was installed and where v6.1.1 differed from this text; the corrections are folded in below and marked.*

- [x] **Step 1: Install ESP-IDF v6.1.1 for `esp32c5` only**, following `https://docs.espressif.com/projects/esp-idf/en/stable/esp32c5/get-started/index.html`. That page is the authority for the method. Verify: `idf.py --version` prints `ESP-IDF v6.1.1`. Write the install path, that version line, and the install date to `TOOLCHAIN.md`.

- [x] **Step 2: Create the project.** `sdkconfig.defaults`:

```
CONFIG_IDF_TARGET="esp32c5"
CONFIG_ESPTOOLPY_FLASHSIZE_8MB=y
CONFIG_SPIRAM=y
CONFIG_ESP_WIFI_CSI_ENABLED=y
CONFIG_FREERTOS_HZ=1000
CONFIG_CSI_RIG_LINK_USB_SERIAL_JTAG=y
CONFIG_ESP_CONSOLE_SECONDARY_NONE=y
```

*Corrected 2026-12-20:* the last line was added. Without it v6.1.1 copies the log text to the chip's USB port as a "secondary console", into the record stream. `app_main.c` also refuses to compile any configuration whose console or secondary console is on the record port. The top-level `CMakeLists.txt` sets `SDKCONFIG` to `<build dir>/sdkconfig`, so each build directory keeps its own (see step 4).

`sdkconfig.uart` overrides: `CONFIG_CSI_RIG_LINK_UART=y`, `CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y`. `Kconfig.projbuild` defines the choice `CSI_RIG_LINK` with those two options: records on the chip's own USB port with logs on UART0, or records on UART0 at 3,000,000 baud with logs on the USB port. `app_main.c` logs one line and idles.

- [x] **Step 3: Add to `.gitignore`:** `csi_rig/firmware/sdkconfig`, `csi_rig/firmware/sdkconfig.old`, `csi_rig/firmware/build*/`, `csi_rig/firmware/managed_components/`. `dependencies.lock` stays tracked. *(2026-12-20: v6.1.1 writes no `dependencies.lock` while the project has no managed components. Track it when one appears.)*

- [x] **Step 4: Build both variants.** From the repo root:
  `idf.py -C csi_rig/firmware set-target esp32c5 build` and
  `idf.py -C csi_rig/firmware -B csi_rig/firmware/build_uart -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.uart" build`.
  Each ends with `Project build complete`.
  *Corrected 2026-12-20, both found by running the commands as first written:* `-B` is relative to the directory the command is run from, so `-B build_uart` made the directory in the repo root; and the two builds shared the project's one `sdkconfig`, which gave the second a mix of both variants (records and console both on the USB port). Each build directory now keeps its own `sdkconfig`. Through `eim run "..."` the list needs single quotes. Both built: 175,312 and 173,888 bytes.

*Step 5 was run on 2026-12-21: passed. ESP32-C5 revision v1.0 and 8MB of flash on two agreeing readings, no first-read oddity, on `COM3` (the chip's own USB port, named by the owner). The full record is in `csi_rig/BOARDS.md`. The boot test the design asks for was then run with the owner's leave to overwrite the factory firmware (a copy was kept): the skeleton boots, and ESP-IDF finds 8MB of PSRAM and passes its memory test. Left open from this step: the bridge port's USB ids (it was not connected).*

- [x] **Step 5 (needs the board): genuineness check.** With the board on either USB port:
  `python -m csi_rig.board list --all`, then `esptool --port <P> chip-id` and `esptool --port <P> flash-id`.
  Record in `BOARDS.md`: MAC, chip name and revision as printed, flash size, both ports' USB ids, the date.
  Run each esptool command twice and judge only on two readings that agree: the owner's notes on the earlier ESP32 devkits record a first connect that gave a spurious crystal warning and a stub timeout, with clean re-reads after it. Record any such first-read oddity.
  Passes if esptool names the chip ESP32-C5 and reports 8MB of flash, both times. Give the owner the table row. The owner decides whether to order the other two.

- [ ] **Step 6: Add the bridge port's USB ids to `KNOWN_USB_IDS`**, correct the Espressif entry if the real board differs, and rerun `python -m pytest tests/test_csi_serial_link.py -q`. Note in `BOARDS.md` the USB serial number each port reports, and for each whether it is the board's own (the native port's is expected to be its MAC) or a value that other boards will share (a bridge reporting `0001` or the like). A shared serial number is allowed: boards are told apart by the MAC in their HELLO. Registering the board (`python -m csi_rig.board register --port <P> --name rx_a`) needs its HELLO, so it is done at the end of Task 10; until then every command names the port with `--port`.

- [ ] **Step 7: Commit.** `git commit -m "csi_rig: firmware project and toolchain pin"`

### Task 10: Firmware core: link, framing, hello, status, commands

**Files:** Create `main/proto.h`, `main/proto.c`, `main/link.h`, `main/link.c`, `main/out.h`, `main/out.c`, `main/status.h`, `main/status.c`, `main/cmd.h`, `main/cmd.c`. Modify `main/app_main.c`, `main/CMakeLists.txt`, `csi_rig/protocol.py` (add `CHIP_ESP32C5`). Test `tests/test_csi_hil.py`.

**Interfaces:**
- Consumes: the wire format section.
- Produces:

```c
// proto.h: packed structs proto_hello_t (44), proto_status_t (44), proto_csi_hdr_t (56),
//          proto_pattern_hdr_t (12), each with _Static_assert on its size
uint32_t proto_crc32(const uint8_t *data, size_t len);                         // zlib CRC-32
size_t   proto_encode(uint8_t type, const void *payload, uint16_t len,
                      uint8_t *out, size_t cap);                               // record length, or 0 if it does not fit
// link.h
void link_init(void);
bool link_send(const uint8_t *rec, size_t len, TickType_t wait);               // the whole record or nothing
int  link_recv(uint8_t *buf, size_t cap, TickType_t wait);
// out.h
typedef enum { OUT_CONTROL, OUT_RIG, OUT_AMBIENT } out_class_t;
void out_init(void);
bool out_send(uint8_t type, const void *payload, uint16_t len, out_class_t cls);   // false: dropped and counted
bool out_send2(uint8_t type, const void *hdr, uint16_t hdr_len,
               const void *body, uint16_t body_len, out_class_t cls);              // header and body, one record
// status.h
typedef struct { uint32_t frames_heard, frames_accepted, records_sent,
                 dropped_rig, dropped_ambient, pattern_sent; uint16_t queue_high_water; } counters_t;
extern counters_t g_counters;
void status_init(void);         // starts the 1 Hz STATUS task
void status_send_now(void);
// cmd.h
typedef int (*cmd_fn_t)(const char *args, char *msg, size_t msg_cap);          // returns the ACK status
void cmd_register(const char *name, cmd_fn_t fn);
void cmd_init(void);            // starts the task that reads the link and dispatches
```

- `out` holds complete records in a 64 KB no-split ring buffer drained by one writer task. `OUT_RIG` and `OUT_AMBIENT` never wait: a full buffer means the record is dropped and `dropped_rig` or `dropped_ambient` goes up by one. `OUT_CONTROL` waits up to 100 ms.
- The inbound parser applies the same framing rules as Task 1's reader. A CMD with a bad CRC is ignored and gets no ACK.
- HELLO fields: MAC from the factory eFuse, `chip_model` and `chip_rev` from `esp_chip_info`, flash and PSRAM sizes from the running system, `fw_version` 0x00010000, `build` from the app description, `idf_version` from `esp_get_idf_version()`, `boot_id` from `esp_random()` at boot.
- HELLO is sent at boot and on `hello`, with the same `boot_id` for the whole boot. This task registers `hello`, `ping` (message `pong`), `status`, `reboot`. `hello` sends the HELLO record and then its ACK; `status` sends a STATUS record at once and then its ACK (the soak relies on that order to bracket a run with the board's own counts).
- **Boot self-test:** `proto_crc32("123456789")` must be `0xCBF43926`. On failure the board sends a level-1 LOG `selftest failed` once a second and registers no other commands.
- In `protocol.py`, set `CHIP_ESP32C5` to the value of `CHIP_ESP32C5` in the pinned IDF's `esp_chip_info.h`. It is expected to be 23.

- [x] **Step 1: Write the failing HIL tests** (all marked `hil`)

```python
def test_hello_identifies_a_c5(link):
    h = link.hello()
    assert h.proto_version == 1 and h.chip_model == protocol.CHIP_ESP32C5
    assert h.flash_mb == 8 and h.psram_mb == 8 and h.mac != bytes(6)
    assert h.idf_version.startswith("v6.1.1") and h.fw_version == 0x00010000

def test_open_does_not_reset(csi_port):
    ids = []
    for _ in range(2):
        l = BoardLink.open(csi_port); ids.append(l.hello().boot_id); l.close()
    assert ids[0] == ids[1]

def test_ping_and_unknown(link):
    assert (link.send_cmd("ping").status, link.send_cmd("ping").text) == (0, "pong")
    assert link.send_cmd("frobnicate").status == 1

def test_status_once_a_second(link):
    link.take_records(); time.sleep(5.2)
    st = [Status.unpack(r.payload) for r in link.take_records() if r.rtype == T_STATUS]
    assert 4 <= len(st) <= 6 and all(s.dropped_rig == 0 for s in st)
    steps = np.diff([s.device_time_us for s in st])
    assert np.all(np.abs(steps - 1e6) < 5e4)

def test_garbled_command_is_ignored(link, raw_write):
    bad = bytearray(encode_record(T_CMD, Cmd(999, "ping").pack())); bad[-1] ^= 0xFF
    raw_write(bytes(bad)); time.sleep(0.5)
    assert not [r for r in link.take_records() if r.rtype == T_ACK]
    assert link.send_cmd("ping").status == 0

def test_reboot_gives_a_new_boot_id(csi_port):
    l = BoardLink.open(csi_port); first = l.hello().boot_id; l.send_cmd("reboot"); l.close()
    wait_for_port(csi_port, 10); l = BoardLink.open(csi_port)
    assert l.hello().boot_id != first; l.close()
```

- [x] **Step 2: Run to verify failure.** `python -m pytest tests/test_csi_hil.py -q --csi-port <P>` fails with `LinkTimeout`: the board does not answer.
- [x] **Step 3: Implement** the firmware files, build, flash with `idf.py -C csi_rig/firmware -p <P> flash`.
- [x] **Step 4: Run to verify pass.** 6 passed. Without `--csi-port` they report as skipped.
- [x] **Step 5: Complete the board's row in `BOARDS.md`:** boots this firmware, and the chip model, revision, flash and PSRAM sizes its HELLO reports. This finishes the genuineness check. Then register the board so later commands can find it without `--port`: `python -m csi_rig.board register --port <P> --name rx_a` (a port that reports no USB serial number cannot be registered and is always named). Then run `python -m csi_rig.board hello --board rx_a` and record the result: finding a board by name opens its port twice in quick succession (once to ask, once to use), which no test has exercised on a real port.
- [x] **Step 6: Commit.** `git commit -m "csi_rig firmware: link, framing, hello, status, commands"`

*Steps 1 to 5 were done on 2026-12-21 against the first board on `COM3`; committed the same day as `011413d`, with Task 9's step 5. What the work found, beyond the text above:*

- *Eight hardware tests, not six: the review added one for `queue_high_water` and one that a STATUS or HELLO record is already there when its ACK arrives.*
- *`test_reboot_gives_a_new_boot_id` no longer uses `wait_for_port`: on this hardware the port never leaves the list across a restart, and the board takes 2.2 s to boot (1.9 s of it the PSRAM memory test). The test asks until the `boot_id` changes, limit 10 s. The firmware restarts after its queue and the driver have drained, not after a fixed delay.*
- *`esp_efuse_mac_get_default` writes 8 bytes on the C5; HELLO takes the MAC from `esp_base_mac_addr_get`.*
- *A host defect: `BoardLink.open` set no write timeout, so a command to a board that takes no bytes hung for ever. It now raises `LinkTimeout` after 2 s.*
- *`hello` and `status` answer ACK status 3 (busy) if their record could not be queued.*
- *The UART link variant builds and has never run: the bridge port is not connected.*
- *The differences from v6.1.1 are in `csi_rig/firmware/TOOLCHAIN.md`; the board's record is in `csi_rig/BOARDS.md`.*

### Task 11: Firmware settings

**Files:** Create `main/settings.h`, `main/settings.c`. Modify `main/app_main.c`, `main/CMakeLists.txt`. Test `tests/test_csi_hil.py`.

**Interfaces:**
- Consumes: Task 10 `cmd_register`, `out_send`.
- Produces:

```c
typedef enum { ROLE_IDLE, ROLE_RECEIVER } role_t;
typedef enum { BAND_2G, BAND_5G } band_t;
typedef enum { MODE_HT20, MODE_HT40, MODE_HE20 } phy_mode_t;
typedef struct { role_t role; band_t band; uint8_t channel; phy_mode_t mode;
                 uint8_t named[4][6]; uint8_t n_named; } settings_t;
void settings_init(void);                                         // loads from NVS, or the defaults
const settings_t *settings_get(void);
esp_err_t settings_set_kv(const char *key, const char *value);    // ESP_ERR_INVALID_ARG leaves everything unchanged
size_t settings_format(char *out, size_t cap);                    // "role=idle;band=2g;channel=6;mode=ht20;named="
typedef void (*settings_cb_t)(const settings_t *);
void settings_on_change(settings_cb_t cb);
```

Registers `get` and `set`. `set` takes several pairs and applies all or none. An unknown key or a bad value gives ACK status 2 with the offending pair in the message. Every accepted change is saved to NVS and followed by a SETTINGS record. A SETTINGS record also follows every HELLO.

- [x] **Step 1: Write the failing HIL tests**

```python
def test_defaults_and_round_trip(link):
    link.send_cmd("set role=idle band=2g channel=6 mode=ht20 named=")
    assert settings_of(link) == "role=idle;band=2g;channel=6;mode=ht20;named="
    assert link.send_cmd("set channel=11 mode=he20").status == 0
    assert "channel=11;mode=he20" in settings_of(link)

def test_bad_values_change_nothing(link):
    before = settings_of(link)
    for line in ("set channel=14", "set band=5g channel=52", "set mode=vht80", "set colour=blue",
                 "set channel=1 mode=bogus", "set named=zz:zz"):
        assert link.send_cmd(line).status == 2
    assert settings_of(link) == before

def test_five_ghz_accepts_only_non_dfs(link):
    for ch in (36, 40, 44, 48, 149, 153, 157, 161, 165):
        assert link.send_cmd(f"set band=5g channel={ch}").status == 0
    link.send_cmd("set band=2g channel=6")

def test_settings_survive_a_reboot(csi_port):
    l = BoardLink.open(csi_port); l.send_cmd("set channel=3 named=aa:bb:cc:dd:ee:ff"); l.send_cmd("reboot"); l.close()
    wait_for_port(csi_port, 10); l = BoardLink.open(csi_port)
    assert "channel=3" in settings_of(l) and "named=aa:bb:cc:dd:ee:ff" in settings_of(l)
    l.send_cmd("set channel=6 named="); l.close()
```

`settings_of(link)` sends `get` and returns the text of the SETTINGS record that follows.

- [x] **Step 2: Run to verify failure.** The four tests fail with ACK status 1.
- [x] **Step 3: Implement**, build, flash.
- [x] **Step 4: Run to verify pass.** 10 passed in the HIL file.
- [x] **Step 5: Commit.** `git commit -m "csi_rig firmware: persistent settings"`

*Steps 1 to 4 were done on 2026-12-21 against the first board; committed the same day as `82091ea`. What the work settled, beyond the text above:*

- *Twelve hardware tests, not ten (Task 10 ended with eight). The reboot test asks until the `boot_id` changes, as in Task 10, because `wait_for_port` does not wait on this hardware.*
- *The interface gained `void settings_copy(settings_t *out)`, which gives a whole set however long the caller takes, and `bool settings_send(void)`. `settings_get` is only for a read that finishes at once. Change callbacks run in the command task after the settings lock is released, only when a `set` really changed something, and must not call `settings_set_kv`.*
- *Choices the text left open: the last of two equal keys in one `set` wins; `named` takes `xx:xx:xx:xx:xx:xx` in either case and prints lower case, and refuses duplicates, the all-zero address and group addresses; a `set` to the values already held is accepted and still sends a SETTINGS record; a failed save answers ACK status 3 and changes nothing.*
- *Checked on the board: with the settings partition erased, and with it filled with random bytes, the board boots on the defaults and a later `set` is kept across a reboot.*

### Task 12: Test pattern, link capacity, and the step 1 gate

**Files:** Create `main/pattern.h`, `main/pattern.c`, `csi_rig/firmware/LINK_CAPACITY.md`. Modify `main/app_main.c`, `main/CMakeLists.txt`, `csi_rig/firmware/sdkconfig.defaults` (only if the UART link wins), `csi_rig/README.md`. Test `tests/test_csi_hil.py`.

**Interfaces:**
- Consumes: Task 10 `out_send2`, `cmd_register`, `g_counters`; Task 8 `soak`, `ramp`.
- Produces:

```c
void pattern_fill(uint32_t counter, uint8_t *out, size_t n);       // the formula in the wire format section
esp_err_t pattern_start(uint16_t size, uint16_t rate_hz);          // size 1..1012, rate 1..4000, else ESP_ERR_INVALID_ARG
void pattern_stop(void);
```

- A periodic `esp_timer` at `1/rate_hz` wakes a task that builds one record and calls `out_send2(..., OUT_RIG)`.
- The counter starts at 0 on each `pattern start` and goes up for every record attempted, sent or not. A dropped record therefore leaves a gap the host sees, and `dropped_rig` counts it too.
- The boot self-test gains the four pattern vectors from the wire format section.
- Registers `pattern`. A second `pattern start` while running gives ACK status 3.

- [x] **Step 1: Write the failing HIL tests**

```python
def test_pattern_matches_python_on_the_wire(link):
    recs = collect_pattern(link, size=8, rate=10, seconds=1.0)
    assert len(recs) >= 5 and all(r.data == pattern_bytes(r.counter, 8) for r in recs)
    assert recs[0].counter == 0

def test_pattern_rate_and_continuity(link):
    recs = collect_pattern(link, size=534, rate=400, seconds=5.0)
    counters = [r.counter for r in recs]
    assert abs(len(recs) - 2000) <= 40 and counters == list(range(counters[0], counters[0] + len(recs)))

def test_pattern_refuses_bad_arguments(link):
    assert link.send_cmd("pattern start size=2000 rate=10").status == 2
    assert link.send_cmd("pattern start size=8 rate=0").status == 2
    link.send_cmd("pattern start size=8 rate=10")
    assert link.send_cmd("pattern start size=8 rate=10").status == 3
    link.send_cmd("pattern stop")

def test_host_stall_is_counted_not_hidden(csi_port, tmp_path):
    rep, d = soak_with_reader_paused(csi_port, tmp_path, size=534, rate=400, pause_s=3.0, total_s=8.0)
    drops_seen_by_host = rep.missing
    drops_counted_by_board = int(d.status["dropped_rig"][-1] - d.status["dropped_rig"][0])
    assert drops_seen_by_host > 0 and drops_seen_by_host == drops_counted_by_board
    assert rep.bad_content == 0
```

`collect_pattern` starts the pattern, sleeps, stops it, and returns the `PatternRecord`s. `soak_with_reader_paused` captures at least one STATUS before it starts the pattern, stops the link's reader for `pause_s` in the middle of the run so the board's buffer overflows, and captures at least one STATUS after stopping the pattern. If the host's own serial buffer absorbs the pause and nothing is dropped, lengthen the pause until drops occur. The equality is the test.

- [x] **Step 2: Run to verify failure.** ACK status 1 for `pattern`.
- [x] **Step 3: Implement**, build, flash.
- [x] **Step 4: Run to verify pass.** 14 passed in the HIL file.

- [x] **Step 5: Measure both links.** For the default build and then the `build_uart` build, on the port that carries its records:
  `python -m csi_rig.soak --port <P> --ramp --out data/ramp_<link>`.
  Write each run's step table and `capacity_bytes_per_s` to `LINK_CAPACITY.md`. Choose the link with the larger capacity; on a tie keep USB Serial/JTAG. If UART wins, move its two lines into `sdkconfig.defaults`. Record the choice and the usable ceiling, which is half the capacity, in `LINK_CAPACITY.md` and `csi_rig/README.md`.

- [x] **Step 6: Run the step 1 gate** on the chosen link:
  `python -m csi_rig.soak --port <P> --size 534 --rate 400 --duration 600`
  That is 556-byte records at 400 per second: 222,400 bytes/s, twice the default data rate, about 135 MB on disk.
  Passes with exit code 0 and a report with `reasons` empty: `first_counter` 0; `missing`, `duplicates`, `bad_content`, `bytes_skipped` and `serial_dropped` all 0; `board_sent` equal to `received` (the board's own count of the records it generated); duration and measured rate each at least 0.99 of what was asked, so `received` is close to 240,000. The exact count cannot be pinned from host timing, which is why the board's count is the witness. `pattern_sent` must count every pattern record generated, dropped ones included.
  A failure is reported to the owner with the report and both capacity tables. Nothing is adjusted to make it pass.

- [x] **Step 7: Commit.** `git commit -m "csi_rig firmware: test pattern; link capacity measured"`

*Steps 1 to 6 were done on 2026-12-21 against the first board; step 7 is commit `2457c4a`, made that evening on the owner's word. What the work found, beyond the text above:*

- *Two faults were found and fixed on the way, both of which broke "a record is sent whole or dropped and counted". Windows' serial driver threw away the USB packets it had already acknowledged whenever it stopped reading: the project now carries a copy of the USB Serial/JTAG driver that sends at most 63 bytes a packet (`TOOLCHAIN.md`). And Task 10's `out.c` could hand the writer a record another task was still encoding, because the vendor's NOSPLIT ring does not hide an unfinished item behind a wrap-around: one producer at a time now builds a record (`TOOLCHAIN.md`).*
- *Hardware tests: 21, not 14. `test_host_stall_is_counted_not_hidden` is not the text above. Windows doubles its receive buffer after every overflow until the board is replugged, so "lengthen the pause until drops occur" has no end on this host: the test pauses until Windows itself stops reading, at 1012 bytes x 1500/s, and skips with instructions once Windows holds more than 4 MB. `test_overload_is_counted_not_hidden` checks the same equality with the reader never paused, and `test_two_producers_never_send_an_unfinished_record` pins the second fault. The host's count of drops is the gaps plus the records generated after the last one that arrived.*
- *Step 5: only USB Serial/JTAG was measured (834,869 bytes/s; usable ceiling 417,434). The bridge port has never been connected; at 3,000,000 baud the UART cannot exceed 300,000 bytes/s, so the choice does not wait for it. Tables in `csi_rig/firmware/LINK_CAPACITY.md`.*
- *Step 6: passed on USB, 240,278 of 240,278 records in 600.7 s, nothing missing, dropped or damaged.*
- *After the owner restarted the board that evening (which made Windows' buffer small again): the rebuilt stall test took its real path for the first time and passed four times out of four, and a probe session added five more stops. That makes 14 stops at 1012 bytes x 1500/s and 9 at 534 bytes x 400/s on the fixed firmware, every one with the host's count equal to the board's and no damaged byte.*

### Task 13: CSI from a named device (reported, not a gate)

**Files:** Create `main/csi.h`, `main/csi.c`. Modify `main/app_main.c`, `main/CMakeLists.txt`, `csi_rig/README.md`. Test `tests/test_csi_hil.py`.

**Interfaces:**
- Consumes: Task 11 `settings_get`, `settings_on_change`; Task 10 `out_send2`, `g_counters`.
- Produces: `void csi_init(void);` which starts and stops reception as `role` changes.

Needs from the owner at run time: the MAC, band and channel of their own access point. The MAC is typed on the command line and appears only in session output under the git-ignored `output/`; in anything tracked, write `<AP MAC>`.

- With `role=receiver`: WiFi in station mode, never connected, storage in RAM, power save off, band, protocol, bandwidth and channel from the settings, promiscuous mode on, then `esp_wifi_set_csi_config`, `esp_wifi_set_csi_rx_cb`, `esp_wifi_set_csi(true)`, in the order Espressif's `csi_recv` example uses for the C5.
- CSI config: `acquire_csi_legacy`, `acquire_csi_ht20`, `acquire_csi_ht40` and `acquire_csi_su` true; `acquire_csi_force_lltf` false; `val_scale_cfg` 0; `acquire_csi_vht`, `acquire_csi_mu`, `acquire_csi_dcm`, `acquire_csi_beamformed` and `dump_ack_en` false; `acquire_csi_he_stbc_mode` 2, as in the example.
- The callback adds one to `frames_heard` for every frame. If the source MAC is on the named list it adds one to `frames_accepted` and sends one CSI record: `src_class` 1, `src_id` the MAC, the receive-control fields copied across, `agc_gain` and `fft_gain` 0, `comp_gain` 1.0, the three sender fields 0, and the CSI buffer untouched.
- A frame from any other source produces nothing at all.
- The callback only copies and queues. It never blocks.
- The board never connects, scans or sends.
- With `role=idle` WiFi is stopped.

- [x] **Step 1: Write the failing HIL test**

```python
def test_unlisted_devices_never_leave_the_board(link):
    link.send_cmd("set role=receiver band=2g channel=6 mode=ht20 named=")
    link.take_records(); time.sleep(30)
    recs = link.take_records(); link.send_cmd("set role=idle")
    heard = [Status.unpack(r.payload).frames_heard for r in recs if r.rtype == T_STATUS]
    assert heard[-1] > heard[0]                       # the radio is hearing frames
    assert not [r for r in recs if r.rtype == T_CSI]  # and none of it is sent to the host
```

If channel 6 is silent where the test runs, use the busiest channel instead and note which.

- [x] **Step 2: Run to verify failure.** `frames_heard` stays 0.
- [x] **Step 3: Implement**, build, flash.
- [x] **Step 4: Run to verify pass.** 15 passed in the HIL file.

- [x] **Step 5: Try the owner's access point and report.**
  `python -m csi_rig.board cmd --port <P> "set role=receiver band=<b> channel=<c> named=<AP MAC>"`, capture 60 seconds to a raw log, decode, and write `output/csi_rig/step1_named_csi.json` holding: CSI records per second, the counts of each `csi_len` and each `bb_format`, median `rssi` and `noise_floor`, and how often each flag bit was set.
  Zero records is a valid result, since 2.4 GHz beacons are probably not OFDM. If so, repeat while the owner runs traffic through the access point, and once on 5 GHz if it has that band. Report all runs.
  Set `role=idle` afterwards.

- [x] **Step 6: Commit.** `git commit -m "csi_rig firmware: CSI from named devices"`

*Steps 1 to 4 were done on 2026-12-21 against the first board. Step 6 was committed that evening on the owner's word, ahead of step 5, which was run later the same evening (below). What the work settled, beyond the text above:*

- *Reception is started and stopped by a task of its own, woken by the settings change; `set` answers before the radio is up. The callback sends its record straight into the out queue.*
- *Hardware tests: 27, not 15. Added: nothing but records reaches the port while the radio starts; `role=idle` stops the radio; `role=receiver` survives a reboot; every valid band and mode starts on the radio (2.4 GHz channel 6 and 5 GHz channel 36; `ht20`, `ht40`, `he20`); `ht40` on channel 165 is refused with one LOG record and the board stays up.*
- *"Nothing but records reaches the port" excuses exactly one thing: a last record cut short by closing the port, recognised by its header (`tests/csi_logcheck.py`, with tests of its own that need no board). Without that the test failed about one run in ten on a STATUS record cut by the close.*
- *Channel 6 here carried about 44 frames a second; 5 GHz channel 36 almost none, so 5 GHz is shown to start, not to receive.*
- *Step 5 on 2.4 GHz, 2026-12-21 evening (report in `output/csi_rig/step1_named_csi.json`, on this machine only). The owner's access point was named from the owner's own machine records. Its radio had changed channel since that record was made; listening on each channel in turn for the named address found it. Two 60-second runs, one quiet and one with pings to a Wi-Fi machine: 586 and 587 CSI records, 9.8 a second, one per beacon (median spacing 102.4 ms), every one from the named address; `csi_len` 106 (53 subcarrier slots, two of them always zero), `bb_format` 1, rate code 11, median `rssi` -31 dBm, `noise_floor` -84 dBm, flag bit 1 (estimate valid) always set and bit 0 never; nothing dropped or damaged. The pings added no record, so that machine is on another radio. A first run on the channel in the old record gave no record at all, as it should.*
- *Seen in that data and not explained yet: the shape of the channel differs from one beacon to the next (similarity of neighbouring records 0.81 at the median) although each shape turns up again within the minute (best match 0.97), which points at how the access point sends its beacons and not at noise; and at this signal level 0.55 % of samples sit at the int8 limit. `agc_gain` and `fft_gain` are 0 and `comp_gain` 1.0 in every record: this firmware does not fill them.*
- *Step 5 on 5 GHz could not be run. One of the owner's machines on that network reported the access point's 5 GHz radio on channel 52, a DFS channel, and the design allows only 36 to 48 and 149 to 165 on 5 GHz. The board refused the setting (ACK 2) and stayed idle, as it should. So on 5 GHz the radio has been shown to start (the Task 13 tests) but never to receive from a named device; that waits for the second board, or for the access point to be moved to an allowed channel.*
- *Not done: the check that a started, unconnected station sends nothing (the firmware makes no connect, scan or send call; only listening over the air can show it).*

**Step 1 is complete here.** Report to the owner: the genuineness row, both link capacities and the choice, the gate report, and the named-device findings. Those four results are the inputs to the step 2 plan.

*Whole-step review of Tasks 9 to 13, 2026-12-21: nothing critical; three important findings and eleven small ones, fixed the same night in one pass and checked once more (firmware build `10d7ae41`; 29 hardware tests, 273 tests without a board).*

- *The UART variant could not have answered a command: its receive call waited for about 1 KB before returning. Fixed by reading the vendor's code; it builds; it has still never been run.*
- *A `reboot` could cut a record while anything was still producing. The out queue now closes first, then empties, then the board restarts. A test reboots ten times with the pattern running: before the fix 11 of 30 reboots cut a record, after it none of 30. Two things remain true and are written in the README: with no host reading, the restart throws away what is still queued; and a `reboot` sent while the queue is full is usually not acknowledged.*
- *Named-device records count their drops in `dropped_ambient`, not `dropped_rig`, which reverses a ruling made in Task 13: `dropped_rig` is the host's witness for the rig's own packets.*
- *Also: `ht40` on 5 GHz channel 165 is refused by `set` (ACK 2) instead of failing at the radio; every valid 5 GHz channel has been started on the radio; the boot HELLO no longer waits for the radio; a test without a board guards the 63-byte packet change in the driver copy.*

*Inputs this review adds for the step 2 plan: rig records need precedence over named ones in the out queue (a cap or a reserved share); whether a transmitting role may be kept in flash at all, since a kept sender role would transmit wherever the board is powered; the ACK of a `reboot` under overload; the gain fields, which this firmware leaves at 0; the over-the-air check that a listening board sends nothing; reception from a named device on 5 GHz.*
