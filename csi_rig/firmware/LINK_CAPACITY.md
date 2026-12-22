# Link capacity

How much record data the serial link between a board and the host carries, measured with the
test pattern (`python -m csi_rig.soak --ramp`). The plan's rule: use at most half the measured
capacity.

**Chosen link: USB Serial/JTAG (the chip's own USB port), the default build.**
**Capacity 834,869 bytes/s. Usable ceiling 417,434 bytes/s.**

The UART link (`sdkconfig.uart`, 3,000,000 baud through the board's bridge chip) builds but has
never been measured: the board's second USB port has not been connected. The choice above
stands until it has been; by the plan's rule UART replaces USB only if it measures larger. At
3,000,000 baud a UART cannot carry more than 300,000 bytes/s, so it cannot win.

## USB Serial/JTAG, measured 2026-12-21

Board `rx_a` (ESP32-C5 rev 1.0), firmware build `c0ddf3fc`, ESP-IDF v6.1.1 with the project's
copy of the USB Serial/JTAG driver (at most 63 bytes a packet, see `TOOLCHAIN.md`). Host:
Windows 11 (build 26300), `usbser.sys`, pyserial 3.5. Records of 534 data bytes (556 bytes on
the wire), 20 s a step.

| Asked (records/s) | Verdict | Received | Missing | Measured rate (records/s) | Bytes/s |
|---:|---|---:|---:|---:|---:|
| 100 | pass | 2,005 | 0 | 100.0 | 55,631 |
| 200 | pass | 4,003 | 0 | 200.0 | 111,231 |
| 400 | pass | 8,010 | 0 | 400.0 | 222,434 |
| 600 | pass | 12,013 | 0 | 600.3 | 333,770 |
| 800 | pass | 16,012 | 0 | 800.0 | 444,840 |
| 1000 | pass | 20,016 | 0 | 1000.0 | 556,033 |
| 1500 | pass | 30,059 | 0 | 1501.5 | 834,869 |
| 2000 | fail | 31,205 | 8,840 | 1552.2 | 863,024 |

`capacity_bytes_per_s` = 834,869 (the highest load that passed). At 2000 records/s the board
generated 40,045 records, the host logged 31,205 and the board counted 8,840 dropped: every
record is accounted for, and the link's limit is about 860,000 bytes/s.

What the rig needs: a full HE20 CSI record is 556 bytes; 200 a second is 111,200 bytes/s, about
a quarter of the usable ceiling.

No measurement exists with the vendor's 64-byte packets, so what the 63-byte change costs is
not known from measurement; by arithmetic it is 1/64 of the payload of each packet.

## When the host stops reading

Measured the same day, because the first version of this firmware lost data there.

- Windows keeps taking data from the board into its own buffer while the host program is not
  reading. Only when that buffer is full does Windows stop, the board's queue (64 KB) fills,
  and the board drops whole records and counts them (`dropped_rig`).
- That buffer is 3 x 2^k bytes and is twice as large after every time it has filled: 98 KB at
  the fourth stall after the board was restarted by hand, 1.5 MB at the eighth, 50 MB by the
  end of a day of testing. Asking for a queue size or reading in small pieces changes nothing.
  Unplugging the board resets it; a reboot by command does not.
- With the vendor's 64-byte packets Windows threw away the one or two packets it had already
  acknowledged whenever it stopped: 64 or 128 bytes gone from the middle of a record, with no
  error and no count anywhere (2 to 6 % of stops at 534 B x 400/s, most stops at full load).
  With 63-byte packets none has been lost. Stops observed on the fixed firmware, each with the
  host's missing records equal to the board's count and no damaged bytes: 9 at
  534 B x 400/s and 14 at 1012 B x 1500/s, the load at which the old packets lost data at most
  stops.
- `tests/test_csi_hil.py::test_host_stall_is_counted_not_hidden` makes Windows stop once per
  run and checks that equality. It skips, and says so, once Windows holds more than 4 MB:
  replug the board to run it again. It passed four times out of four on 2026-12-21, straight
  after the board had been restarted.

## Step 1 gate

`python -m csi_rig.soak --port COM3 --size 534 --rate 400 --duration 600`: 556-byte records at
400 a second for ten minutes, 222,400 bytes/s, twice the rig's default data rate.

**Passed on USB Serial/JTAG, 2026-12-21** (firmware build `c0ddf3fc`, exit code 0, `reasons` empty):

| | |
|---|---:|
| Records received | 240,278 |
| Records the board says it generated (`board_sent`) | 240,278 |
| First counter | 0 |
| Missing, duplicates, bad content, bytes skipped, dropped by the board | 0 each |
| CRC failures in the whole log | 0 |
| Duration | 600.7 s of 600 asked |
| Measured rate | 400.0 records/s, 222,406 bytes/s |

The report is `data/soak_gate_usb_a/soak_report.json` on the host (not tracked). During this
run Windows' buffer for the port was about 50 MB, so the run says the link carries the load for
ten minutes; it says nothing about a host that stops reading, which the section above covers.
