# csi_rig

Logs Wi-Fi channel measurements (CSI) from ESP32 boards over a serial port. Bytes from the board
go to disk exactly as read; decoding and every verdict are separate steps that work from that file.
The design is in `docs/superpowers/specs/2026-12-19-csi-rig-design.md`.

`protocol.py` is the single source of truth for the wire format. Anything else that speaks the
format must be written to match it.

## Commands

Run from the repository root.

```
python -m csi_rig.board list                  # registered boards found, and ports skipped (with the reason)
python -m csi_rig.board list --all            # every port on the machine, with USB ids; opens none
python -m csi_rig.board register --port COM7 --name rx_a   # add a board to the registry
python -m csi_rig.board hello --port COM7     # the board's HELLO
python -m csi_rig.board hello --board rx_a    # the same, by name: the tool finds rx_a's port by asking
python -m csi_rig.board cmd --port COM7 "set channel=11"   # one command; prints the ACK and any SETTINGS or LOG that follow
python -m csi_rig.soak --port COM7 --size 534 --rate 400 --duration 600
python -m csi_rig.soak --port COM7 --ramp [--step 20]   # raise the rate step by step to find the serial link's capacity
```

`hello`, `cmd` and `soak` take either `--port` or `--board <name>`.

Exit codes: 0 ok / passed, 1 failed (soak) or non-zero ACK (`cmd`), 2 could not run.

## Serial ports

This machine is shared with other projects' serial devices, and USB ids cannot say whose board a
port is (`303A:1001` is every ESP32 with native USB). A port is opened only if you name it with
`--port`, or its USB ids and USB serial number (case ignored) match a registered board.

**A board is its MAC.** `board register` opens the port you name, reads its HELLO and saves the
board's name, MAC, USB ids and USB serial number to `csi_rig/boards.json` (it describes this
machine's ports). The USB details only say a port may be opened and asked. Which board is on it is
decided by the MAC in its HELLO, because the USB serial number is often the same on every board
(bridge chips commonly all report `0001`). So:

- Several registered boards may share one USB serial number. `board list` asks each and prints its
  name; `--board rx_a` finds `rx_a` the same way, then opens that port for use and asks once more on
  that link before it sends anything else.
- A port opened because it matches the registry is sent `hello` and nothing else. If the MAC that
  answers is not registered, the port is closed and listed as skipped.
- If more ports share a USB identity than there are registered boards with it, one of them is not a
  rig board. None of them is opened, and each is listed as "not opened", until you name it with
  `--port`.
- Registering a board under a name that is taken, or a board that is already registered, replaces
  the old entry and says so. One entry per board, one board per name.
- A port with no serial number is never registered and must be named with `--port` each time. A
  board cannot be registered under an empty name.
- Every other port with known ids (`303A:1001`) is listed as "not opened".

What this cannot prevent: a device of another project that shares a registered board's USB
identity, plugged in while that board is away, is opened and sent one `hello` before it is dropped.
Ports are opened with DTR and RTS held low so that opening does not reset a board; that is untested
until a real board is connected.

A registry file with a wrongly typed field, or two entries with one name or one MAC, is an error
that names the file and the field (exit 2), not a crash.

## Soak

A soak has the board emit a known test pattern, then checks the file on disk. It writes `board.raw`,
`board.index` and `soak_report.json` to `data/soak_<timestamp>/` (or `--out`), after checking free disk
(refused below twice the expected size). The board's STATUS before and after the run gives its own
count of the pattern records it generated. It passes only if records start at counter 0 with none
missing, duplicated, damaged or of wrong content; the board dropped none; the host logged exactly the
number the board says it generated; every record is the size asked for (a board that clamps `size=` fails); the link stayed up; the run lasted at least 99% of the requested
time; and records arrived at no less than 99% of the requested rate. Otherwise `reasons` in the
report (and the printed summary) lists each thing wrong. The summary's "bytes skipped in the run" is
damage between the first and last pattern record; its CRC failure count is for the whole log, including
anything before the run, and is not part of the verdict.

`--ramp` runs one soak per rate (100 to 2000 records/s), each `--step` seconds (default 20), and stops
at the first failure; `--duration` is not accepted with it. `ramp_report.json` is rewritten after every
step. Capacity is the highest offered load that passed. `limit_found` is true only if a step ran and
failed its verdict. If every rate passed, or a step could not run (port gone, no answer, rate refused:
`stopped_by_error` holds the text), `limit_found` is false and capacity is only a lower bound. A ramp exits 0 if at least one step passed, else 1.

## Loss report

`accounting.py` splits the packets a sender transmitted into parts. Exact, counted from the log:
`missing` (from sequence numbers), `unwitnessed`, and the damage counts (`bytes_skipped`, `crc_failures`,
`unpack_failures`). `serial_dropped` is the board's own drop counter, exact only as its increase between
STATUS records: drops after a boot's last STATUS are not in it.

The board's drop counter is only known at STATUS records. A gap in the sequence is *witnessed* if both
packets around it are in the same receiver boot and a STATUS of that boot lies after the gap; in the
first boot of the log a STATUS must also lie before it (the counter may have been running before the log),
while a boot that began inside the log counts from 0, so its first STATUS is enough. `unwitnessed` is the
number of missing packets in gaps that are not (before the first STATUS of the log, after a boot's last
STATUS, or across a receiver reboot); they cannot be split between the air and the board and are not
attributed. A log with no STATUS records reports all loss as unwitnessed.

For the witnessed gaps: `wire_lost` is an **upper bound** on the rig packets destroyed on the wire, provided
every destroyed rig record is at least as long as the shorter neighbour. It is exact when the only damage
inside a gap is destroyed rig records of the neighbours' length. Any other damage in the same gap (a record
from another transmitter, STATUS records, garbage) is counted as rig loss once it adds up to a whole record
length. So `over_air` is exact when `wire_lost` is 0 and every board drop lies in a witnessed gap, and
otherwise a lower bound, with `over_air + wire_lost` the upper. `missing == unwitnessed + wire_lost +
over_air + serial_dropped - unexplained`. A non-zero `unexplained` means the board reported more drops than
there are witnessed gaps to hold them; `unexplained == 0` does not show that the split is right.
`unexplained` can be non-zero with nothing wrong: drops a board makes after a reboot but before the new
boot's first logged packet lie in the gap across the reboot (unwitnessed) and are also in `serial_dropped`.

## Firmware

`firmware/` is the ESP-IDF project for the boards: ESP-IDF v6.1.1, target
`esp32c5`. `firmware/TOOLCHAIN.md` says what is installed on this machine, how
to build both link variants, and where v6.1.1 differed from the plan.
`BOARDS.md` is the record of each board.

As of 2026-12-21 the firmware answers the host on a real board: HELLO at boot
and on `hello`, a STATUS record once a second, and the commands `hello`,
`ping`, `status`, `get`, `set`, `pattern start`, `pattern stop` and `reboot`.
The test pattern is what the soak and the ramp above measure the link with. Settings (role, band, channel,
mode, up to four named devices) are checked, kept in flash across a reboot and
reported in SETTINGS records.

Since Task 13 the radio is used, receive only. With `role=receiver` the board
listens on the band, channel and mode of the settings (Wi-Fi station mode,
never connected, promiscuous, storage in RAM, power save off). Every frame it
hears adds one to `frames_heard`; a frame whose source is on the `named` list
also adds one to `frames_accepted` and goes out as one CSI record (`src_class`
1, `src_id` the MAC and two zero bytes, the CSI bytes as delivered). Such a record that the board has no room
for is dropped and counted in `dropped_ambient` (which counts dropped records of named and ambient devices);
`dropped_rig` counts only the rig's own records (the test pattern now, the rig's sender in step 2). A frame
from any other source produces nothing: no record, no log line. The board never
connects, scans or sends. `role=idle` stops Wi-Fi. A `set` returns at once and
the radio starts a few seconds later (a task of its own does it), so watch
`frames_heard` rise; a stored `role=receiver` is applied at boot. If the radio
refuses a setting, Wi-Fi is stopped and one LOG record (level 1) names the call
and its error; after a refused start, `set role=idle` and then `set role=receiver ...` again to retry (a refusal of
the one-time set-up, storage or mode, is retried by that start without calling `esp_wifi_init` a second time). To listen to your own access point:
`python -m csi_rig.board cmd --port <P> "set role=receiver band=2g channel=<c> mode=ht20 named=<AP MAC>"`.
With `mode=ht40` the secondary channel is above the primary on 2.4 GHz channels
1 to 7 and below it on 8 to 11; on 5 GHz 36, 44, 149 and 157 pair above, and 40,
48, 153 and 161 below (the radio decides this itself there); `ht40` on 5 GHz
channel 165, which has no 40 MHz partner, is a bad value: `set` answers ACK 2 and saves nothing, whichever of
`channel` and `mode` the command changes. `mode=he20` also lets the radio decode 802.11ax.

Records go over the chip's own USB port (USB Serial/JTAG). Measured capacity
834,869 bytes/s; usable ceiling, half of that, 417,434 bytes/s; the ten-minute
gate (556-byte records at 400 a second) passed on 2026-12-21. The tables, and
what happens when the host stops reading, are in `firmware/LINK_CAPACITY.md`.
The UART variant builds and is untested: its cable has never been connected,
and at 3,000,000 baud it cannot carry more than 300,000 bytes/s. Its receive path (`link_recv`) was fixed by
reading the vendor's code (v6.1.1's `uart_read_bytes` waits until the whole length has arrived, so a short
command was never answered); that fix has never been run.

`reboot` closes the board's output queue (`out_close`), waits until everything queued has left, then restarts:
no record is cut by the restart. If no host is reading, the wait ends after 2 s and the restart throws away what
is still queued: the host sees the record that was in flight as a damaged run, and whole records still waiting
are lost with no count, because the board's counters restart as well. A `reboot` sent while the board's queue is
full (the test pattern above link capacity) is usually not acknowledged, although the board does restart.

Hardware tests: `python -m pytest tests/test_csi_hil.py -q --csi-port COM3`.
The host-stall test pauses the reader until Windows itself stops taking data from the board. Each such overflow
doubles Windows' receive buffer for the port until the board is unplugged, so the test skips when Windows holds
more than 4 MB for the port without pushing back. Unplug the board, plug it in again and run the test again;
each passing run leaves the buffer twice as large.

## Tests

```
python -m pytest tests -q
python -m pytest tests --csi-port COM7     # names the port for tests that need a real board
```

`--csi-port` is recognised only when `tests` is among the pytest arguments.
