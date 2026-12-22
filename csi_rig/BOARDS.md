# Boards

One row per board. A board is known by its MAC (the base MAC, which is also
what its HELLO reports). Names are given when a board is registered
(`python -m csi_rig.board register`); the registry itself, `boards.json`, is
git-ignored and lives on this machine only. This repo is public, so a board's address is written here with its
middle two bytes masked (`xx`); the full address is in that registry.

| Board | MAC | Chip | Flash | PSRAM | Chip's own USB port | Bridge USB port | Verdict | Checked |
|---|---|---|---|---|---|---|---|---|
| `rx_a` | `38:44:be:xx:xx:3c` | ESP32-C5HR8, revision v1.0 | 8 MB (JEDEC manufacturer `5e`, device `4017`) | 8 MB in the chip's package; found and memory-tested at boot | `303A:1001`, serial number `38:44:BE:xx:xx:3C` (its own: it is the MAC) | Not yet connected | **Genuine. Runs the project's firmware and answers the host.** Bridge port not yet checked. The radio has been exercised: Task 13's tests, and on 2026-12-21 the board received CSI from a named device on 2.4 GHz | 2026-12-21 |

## First board: the genuineness check, 2026-12-21

Bought as an ESP32-C5-DevKitC-1-N8R8. It arrived in its anti-static bag with no
padding, in a large box under a bag and a heavy case of canned cat food, so the
check was also read as a check for knock or crush damage.

Port: `COM3`, named by the owner. It was the only serial port on the machine,
and Windows first saw the device at 10:49 that morning.

Tool: esptool 5.3.1 on the machine's own Python (not the 5.7.0 inside the
ESP-IDF environment). Every command only reads; nothing was written to the
board. `chip-id` and `flash-id` were each run twice.

| What | First reading | Second reading |
|---|---|---|
| Chip type | ESP32-C5 (revision v1.0) | the same |
| Features | Wi-Fi 6 (dual-band), BT 5 (LE), IEEE802.15.4, Single Core + LP Core, 240MHz | the same |
| Crystal | 48MHz | the same |
| USB mode | USB-Serial/JTAG | the same |
| MAC | `38:44:be:ff:fe:xx:xx:3c`, base MAC `38:44:be:xx:xx:3c` | the same |
| Flash | Manufacturer `5e`, device `4017`, detected size 8MB | the same |

**Passes the plan's test:** esptool names the chip ESP32-C5 and reports 8MB of
flash, both times. No oddity on the first connection: no crystal warning, no
stub timeout. (The only warning esptool printed is its standing one, that the
C5 has no chip id and the MAC is read instead.)

Read once more, also read-only:

- `get-security-info`: chip id 23 (the value of `CHIP_ESP32C5` in ESP-IDF
  v6.1.1), secure boot disabled, flash encryption disabled, all six key blocks
  empty. Nobody has burned anything into this board.
- `espefuse summary`: wafer version 1.0, block version 0.3, package version 0,
  the calibration values present, nothing write-protected. `FLASH_CAP` 0 and
  `FLASH_VENDOR` 0: no flash inside the chip's package, so the 8 MB flash is a
  separate part on the module. `PSRAM_CAP` 2 and `PSRAM_VENDOR` 1: the chip is
  marked as having PSRAM inside its package. What capacity the code 2 stands
  for was not found in ESP-IDF v6.1.1 or in esptool, so the size is not
  confirmed by this.

**What these readings do and do not say about damage in shipping.** The chip
answers over USB, its crystal runs at the right frequency, it loads and runs
esptool's stub program, and the flash chip answers with a sane identity, the
same every time. Not exercised by anything above: the PSRAM, the second USB
port and its bridge chip, the radio, the pins and the LED. Looking the board
over for bent pins or a cracked part is the owner's to do.

## First board: the boot test, 2026-12-21

The owner allowed the factory firmware to be overwritten. Before that the whole
8 MB of flash was read to
`data/csi_rig/factory/38-44-be-xx-xx-3c_factory_8MB.bin` (git-ignored, on this
machine only; SHA-256 `6c1ad095…cecf36e8c`), so the board can be put back as it
came with `esptool write-flash 0 <that file>`.

The empty project (Task 9's skeleton) was flashed with
`idf.py -C csi_rig/firmware -B csi_rig/firmware/build_uart -p COM3 flash`,
which used the ESP-IDF environment's esptool 5.7.0. The UART variant was
chosen because its log comes out on the chip's own USB port, the only port
connected. All three parts were written and verified by hash. esptool 5.7.0
names the chip more exactly than 5.3.1 does: **ESP32-C5HR8**, the variant with
8 MB of PSRAM in the package.

The board was then reset through the port's control lines and its log read:

```
ESP-ROM:esp32c5-eco2-20250121
I (21) boot: ESP-IDF v6.1.1 2nd stage bootloader
I (22) boot: chip revision: v1.0
I (22) boot.esp32c5: SPI Flash Size : 8MB
I (64) esp_psram: Found 8MB PSRAM device
I (64) esp_psram: Speed: 40MHz
I (1854) esp_psram: SPI SRAM memory test OK
I (1863) app_init: Project name:     csi_rig
I (1864) app_init: ESP-IDF:          v6.1.1
I (1867) esp_psram: Adding pool of 8192K of PSRAM memory to heap allocator
I (1870) csi_rig: csi_rig: project skeleton, no records yet; they will go on UART0
I (1871) main_task: Returned from app_main()
```

**Passes.** The board boots this project's firmware, and the PSRAM is 8 MB and
passes ESP-IDF's memory test, which takes 1.8 of the 1.9 seconds of boot. With
this the genuineness check of the design (section 9) is complete: the chip is
an ESP32-C5 with 8 MB of flash, its revision and MAC are read, and it boots
this firmware.

Two things seen that later work relies on:

- Resetting the chip through the port's control lines did not make the USB
  device go away: the port stayed open across the reset and nothing was lost.
- On Windows a change of RTS alone is not sent to the device. DTR has to be
  written again after it, as esptool does. Without that the reset never
  reached the board.

## First board: its own account of itself, and registration, 2026-12-21

With the Task 10 firmware (default variant, records on the chip's own USB
port) the board answers the host's protocol. Its HELLO, read with
`python -m csi_rig.board hello --port COM3`:

```
mac 3844bexxxx3c  chip 23 rev 1.0  flash 8 MB  psram 8 MB  firmware 65536  idf v6.1.1  protocol 1
```

Chip model 23 is `CHIP_ESP32C5`. The MAC, revision, flash and PSRAM sizes are
the board's own readings at run time and agree with what esptool read from
outside. A STATUS record taken 43 s after boot: nothing dropped, 8.6 MB of
heap free, die temperature 30.0 °C.

Registered with `python -m csi_rig.board register --port COM3 --name rx_a`.
After that `board list` names it, and `board hello --board rx_a` and
`board cmd --board rx_a ping` find it by asking. Finding a board by name opens
its port twice in quick succession (once to ask, once to use); that worked
three times out of three on this machine, and the `boot_id` was the same
across every open, so opening the port does not reset the board.

The hardware tests (`python -m pytest tests/test_csi_hil.py -q
--csi-port COM3`), 29 of them in the file, pass; the host-stall test skips on a board whose Windows buffer has grown (replug the board before it).

**Still to do for this board:**

- Connect the bridge port, record its USB ids and serial number here, and add
  the ids to `KNOWN_USB_IDS` (Task 9, step 6).
- The radio has been exercised, receive only (Task 13; CSI from a named device on 2.4 GHz, 2026-12-21). It has never sent anything, and that a started, unconnected station sends nothing has not been checked over the air.
