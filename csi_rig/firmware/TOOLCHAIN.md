# Toolchain

The firmware is built with **ESP-IDF v6.1.1**, target `esp32c5`. The version is
pinned: a build with any other version is a different build and has to be
recorded here first.

## What is installed on lion-o

Installed 2026-12-20.

| | |
|---|---|
| ESP-IDF | `C:\esp\v6.1.1\esp-idf`, tag `v6.1.1`, commit `051e4c4eb20346e043cdd47bc388fde75ff8af63` (a shallow clone) |
| `idf.py --version` | `ESP-IDF v6.1.1` |
| Tools | `C:\Espressif\tools` |
| Downloads kept by the installer | `C:\Espressif\dist` |
| Python environment | `C:\Espressif\tools\python\v6.1.1\venv`, made from Python 3.13.5 at `C:\Python313` |
| Compiler | `riscv32-esp-elf` esp-15.2.0_20251204 |
| CMake, Ninja, ccache | 4.0.3, 1.12.1, 4.12.1 (the installer's own copies; the machine's CMake 4.2.0 is not used) |
| esptool inside the environment | 5.7.0 |
| esptool on the machine's own Python | 5.3.1, the one the genuineness check in the plan names |
| Disk used on C: | 8.9 GB: 0.6 GB ESP-IDF, 6.6 GB tools, 1.5 GB downloads, 0.1 GB compiler cache |

**How.** Espressif's installation manager, command-line version 0.23.4, which
their v6.1.1 get-started page gives as the method for Windows:

```
winget install --id Espressif.EIM-CLI -e
eim install -i v6.1.1 -t esp32c5 -n true --do-not-track true
```

`eim_config.toml` beside this file is what the installer saved.
`eim install -c eim_config.toml` repeats the installation with the same choices.

**What it left on the machine besides those folders:** the winget package
`Espressif.EIM-CLI` and its entry on the user's PATH, a desktop shortcut
`IDF_v6.1.1_Powershell`, and its log under `%LOCALAPPDATA%\eim`. Usage
reporting was turned off for the installation.

## Building

From the repo root, in a shell where the environment is active (the desktop
shortcut, or `eim shell`):

```
idf.py -C csi_rig/firmware set-target esp32c5 build
idf.py -C csi_rig/firmware -B csi_rig/firmware/build_uart -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.uart" build
```

Each ends with `Project build complete`. The first puts the records on the
chip's own USB port and the log on UART0. The second puts the records on UART0
at 3,000,000 baud and the log on the chip's USB port. Which link the rig uses
is decided by measurement (`LINK_CAPACITY.md`, Task 12).

Without opening a shell, `eim run "<command>"` runs one command in the
environment. It hands the text to PowerShell, so the list in the second command
needs single quotes there, or PowerShell splits it at the semicolon:

```
eim run "idf.py -C csi_rig/firmware set-target esp32c5 build"
eim run "idf.py -C csi_rig/firmware -B csi_rig/firmware/build_uart -D SDKCONFIG_DEFAULTS='sdkconfig.defaults;sdkconfig.uart' build"
```

First builds on 2026-12-20, on four cores at low priority: 3.5 minutes for
each variant from nothing, 65 seconds to build the first again from an empty
directory with the compiler cache warm. No compiler warnings. Images:
`build/csi_rig.bin` 175,312 bytes, `build_uart/csi_rig.bin` 173,888 bytes.

## Rules this project adds to a stock ESP-IDF project

- **Each build directory keeps its own `sdkconfig`** (`CMakeLists.txt` sets
  `SDKCONFIG` to `<build dir>/sdkconfig`). The configuration comes only from the
  tracked `sdkconfig.defaults` files, so deleting a build directory loses
  nothing. Do not run `menuconfig` and expect the change to last: put it in a
  defaults file.
- **The record port carries records and nothing else.** `app_main.c` refuses to
  compile a configuration whose console, or secondary console, is on the record
  port. Checked 2026-12-20: three wrong configurations were refused and the
  default one compiled.
- `-B` is relative to the directory the command is run from, not to the project.
  From the repo root, write `-B csi_rig/firmware/build_uart`.

## Where v6.1.1 differs from the plan

The plan's API and option names were recalled from v5.x. v6.1.1 wins.

| Plan | v6.1.1, as found | What was done |
|---|---|---|
| The two variants are built into two directories from one project | Both builds shared the project's one `sdkconfig`. The second build got a mix: records on the USB port **and** the console on the USB port | Each build directory keeps its own `sdkconfig`. With that the plan's two commands work as written |
| `-B build_uart` | Resolved against the current directory, so from the repo root it made `build_uart/` in the repo root | `-B csi_rig/firmware/build_uart` |
| `sdkconfig.defaults` as listed | With the console on UART0, v6.1.1 by default also copies the log text to the USB Serial/JTAG port ("secondary console") | `CONFIG_ESP_CONSOLE_SECONDARY_NONE=y` added |
| Console options | Now defined in the component `esp_stdio`, not `esp_system`. The names are unchanged | Nothing |
| `dependencies.lock` stays tracked | None is written while the project has no managed components | Track it when one appears |
| esptool 5.3.1 | The ESP-IDF environment carries 5.7.0. The machine's own Python has 5.3.1 | The genuineness check uses 5.3.1 as planned. Flashing through `idf.py` uses 5.7.0. Record which one printed what |
| `CHIP_ESP32C5` expected to be 23 | 23, in `components/esp_hw_support/include/esp_chip_info.h` | Set in `csi_rig/protocol.py` (Task 10) |
| MAC "from the factory eFuse" with `esp_efuse_mac_get_default` into a 6-byte field | On the C5 it writes **8 bytes** (EUI-64, `38:44:be:ff:fe:xx:xx:3c`), overrunning a 6-byte field. The header says "6 bytes/8 bytes" depending on `SOC_IEEE802154_SUPPORTED` | `esp_base_mac_addr_get` into an 8-byte buffer, first 6 bytes kept: `38:44:be:xx:xx:3c`, the base MAC in `BOARDS.md` |
| Flash size "from the running system" | `esp_flash_get_size` gives the size in the image header; the chip's real size is `esp_flash_get_physical_size` | HELLO uses `esp_flash_get_physical_size` |
| `build` "from the app description" | The description has date, time and version strings; 8 bytes fit none of them | The first 8 hex characters of the ELF SHA-256 (`esp_app_get_elf_sha256`), which names the exact binary |
| Write to the USB Serial/JTAG port may return a short count | `usb_serial_jtag_write_bytes` in v6.1.1 makes one ring-buffer send of the whole buffer: all of it or none (returns 0 on timeout) | `link_send` relies on that and stops (`configASSERT`) on any other result |
| `uart_write_bytes` as a bounded write | It waits for ever (`portMAX_DELAY`) for room and writes in pieces | UART variant checks `uart_get_tx_buffer_free_size` first and writes only when the whole record fits |
| `uart_read_bytes` returns what has arrived | In v6.1.1 it waits until the whole length asked for has arrived or the wait ends (`esp_driver_uart/src/uart.c`, the `while (length)` loop), so a short command sat in the driver until about a kilobyte more came | UART variant: `link_recv` waits up to `wait` for one byte, then takes what `uart_get_buffered_data_len` says is already buffered, never more than `cap`. Fixed by reading the vendor's code; this path has never been run (the bridge port has no cable) |
| (not in the plan) The first bytes on the record port are records | At every reset the chip's ROM prints about 3 kB of text on the USB Serial/JTAG port before any firmware runs (3,082 bytes measured). Firmware cannot stop it; the only switch is an eFuse, which is irreversible and is not to be burned without the owner's decision | The host's reader counts those bytes as skipped |
| (not in the plan) The record port delivers every byte the driver accepts | The v6.1.1 USB Serial/JTAG driver sends full 64-byte packets, so one host read spans many packets. When Windows' `usbser.sys` stops reading because its own buffer is full (the host program has stopped reading), it drops the one or two packets it had already acknowledged into the read it was still filling: 64 or 128 bytes vanish from the middle of the stream with no error anywhere. Measured 2026-12-21 with counters in the driver's interrupt (every byte taken from the ring reached the FIFO and was taken by the host); report `.superpowers/sdd/2026-12-19-csi-rig-foundation/task-12-usb-loss-report.md`. Not an ESP-IDF fault; no upstream change applies | The project overrides the component with a copy, `components/esp_driver_usb_serial_jtag/`, identical to v6.1.1 except one line marked `CSI_RIG CHANGE`: the interrupt sends at most 63 bytes a packet, so every packet ends its transfer and the host never holds a part-filled read. When moving to another ESP-IDF version, compare the copy with the new upstream file and carry the change over `tests/test_csi_firmware_guards.py` needs no board and fails if the copy loses the change (the `CSI_RIG_TX_PACKET_MAX` definition, its use in the interrupt, both `CSI_RIG CHANGE` marks). The hardware stall test (`test_host_stall_is_counted_not_hidden`) is the only hardware witness of the change, and it runs only on a freshly plugged board: it skips once Windows' buffer for the port has grown |
| After a reboot the port goes away and comes back (the plan's `wait_for_port`) | The port stays listed across a software reset (`esp_restart`) as it did across a reset through the control lines. The board takes about 2.2 s from reset to its first record (1.9 s of it the PSRAM memory test); a command written meanwhile is kept by the chip and answered when the firmware starts | `test_reboot_gives_a_new_boot_id` waits up to 10 s for the HELLO |
| `esp_restart` after a flush leaves the wire clean | `esp_restart` does not wait for the USB Serial/JTAG transmit ring. A producer that queued a record after the flush returned (the command task, answering a `hello` written during the shutdown, or the pattern task) had it cut by the restart: measured 2026-12-21 with `test_a_reboot_under_load_cuts_no_record`, 11 of 30 reboots under load (firmware without `out_close`, the pattern left running) put the front of a record on the wire, and 2 of 10 on the firmware that stopped the pattern first | `out_close()` makes every later `out_send2` refuse (counting for OUT_RIG and OUT_AMBIENT, nothing for OUT_CONTROL); `reboot_task` calls it, then `out_flush`, then `esp_restart`. If the flush runs out of its 2 s bound (no host reading) a record in flight can still be cut: the host sees a damaged run, not a silent loss. `test_a_reboot_under_load_cuts_no_record` |
| `esp_wifi_init` can be retried after a failed later step | A second `esp_wifi_init` returns `ESP_ERR_INVALID_STATE` for good (`esp_wifi/src/wifi_init.c`) | `csi.c` keeps `s_wifi_inited` (set right after `esp_wifi_init`) apart from `s_wifi_ready` (storage and mode set), so a refused start is retried by the next one with only the step that failed |
| The NVS partition is this firmware's own | Wi-Fi and the PHY calibration data keep their state in the same partition | `settings_init` erases it only when it is unusable, checks the result of the erase, and runs on defaults with `set` refused if the store cannot be made usable; the cost of an erase is one PHY recalibration |
| (not in the plan) A record built in place in a NOSPLIT ring (`xRingbufferSendAcquire`, encode, `xRingbufferSendComplete`) is hidden from the reader until it is complete | Only for one producer. If producer A acquires an item that does not fit before the end of the buffer, the ring writes a dummy item there and puts A's item at the head. If producer B then acquires and completes the next item while A is still encoding, `prvSendItemDoneNoSplit` marks the dummy written and moves the write pointer to A's unwritten header; `xRingbufferReceive` (`prvCheckItemAvail`, `prvGetItemDefault`) skips the dummy and returns A's item without looking at its written flag. The writer sends A's record unfinished: full length, wrong CRC, directly followed by B's. Seen on the board as damaged PATTERN records while `status` commands were answered | `out_send2` lets one task at a time be between acquire and complete (a mutex), and acquires with no wait: a producer that finds the ring full releases the mutex and waits for the writer's "room" semaphore instead. Test: `test_two_producers_never_send_an_unfinished_record` |
| `csi_recv` example (esp-csi, master) names `WIFI_BW_HT40` and `ESP_IF_WIFI_STA` | v6.1.1's `wifi_bandwidth_t` has `WIFI_BW20` and `WIFI_BW40` only; the interface is `WIFI_IF_STA` | `csi.c` uses `WIFI_BW20`, `WIFI_BW40`, `WIFI_IF_STA` |
| CSI fields "copied across" from the receive control | On the C5 (`CONFIG_SOC_WIFI_HE_SUPPORT`, MAC version 3) `wifi_pkt_rx_ctrl_t` is `esp_wifi_rxctrl_t` (`esp_wifi_he_types.h`): `rssi`, `rate`, `timestamp`, `noise_floor`, `channel`, `second`, `cur_bb_format`, `rx_channel_estimate_info_vld`, `sig_len`. It has no `sig_mode`, `mcs`, `cwb`, `ant`; `rx_channel_estimate_info_vld` is the flag for "channel estimate valid" | CSI `flags` bit 1 = `rx_channel_estimate_info_vld`; `bb_format` = `cur_bb_format` (0 11b, 1 11g/11a, 2 HT, 3 VHT, 4 HE SU, 5 HE MU, 6 HE ER SU, 7 HE TB) |
| `wifi_csi_config_t` with `acquire_csi_he_stbc_mode`, `val_scale_cfg` 0 | Exists as named on the C5 (MAC version 3 layout of `wifi_csi_acquire_config_t`, which also has `lltf_bit_mode`, left 0 = 12-bit; `val_scale_cfg` is 4 bits wide there) | Used as named |
| Band, protocols and bandwidth "from the settings" | On the C5 these calls must come after `esp_wifi_start` (`esp_wifi_set_band_mode`, `esp_wifi_set_protocols`, `esp_wifi_set_bandwidths` take `wifi_protocols_t` / `wifi_bandwidths_t` with a 2.4 GHz and a 5 GHz member). `esp_wifi_set_band` works only in band mode AUTO, so it is not used. On 5 GHz `esp_wifi_set_channel` ignores the secondary channel and pairs it itself | Order as in the example; band mode 2G_ONLY or 5G_ONLY |
| Protocol set per band and mode | `esp_wifi.h` (v6.1.1) lists the 5 GHz sets as a, an, an+ac, an+ac+ax; no set without 11AC but with 11AX | 2g: ht20/ht40 b/g/n, he20 b/g/n/ax. 5g: ht20/ht40 a/n, he20 a/n/ac/ax (fix round 1; the old a/n/ax set was also accepted by the radio on build f7e730ed, but is not documented). CSI of VHT frames off |

All seven options the configuration relies on were checked in the generated
`sdkconfig.h` of both builds: target `esp32c5`, flash size 8MB, `SPIRAM` (quad
mode, 40 MHz), `ESP_WIFI_CSI_ENABLED`, `FREERTOS_HZ` 1000, the link choice, and
the console choice.

PSRAM is set up at boot and `SPIRAM_IGNORE_NOTFOUND` is off. In v6.1.1
(`components/esp_system/port/cpu_start.c`) that means a board whose PSRAM does
not answer logs `Failed to init external RAM!` and aborts. So "the board boots
this firmware" in the genuineness check is also a check that the PSRAM is
there. Not yet seen on a board.

## Oddities seen during installation

- The installer reported success, but one of its optional steps failed inside
  it: copying Espressif's component registry to `C:\Espressif\tools\components`
  stopped at the first archive with a Windows "file is being used by another
  process" error. That copy is only for building without a network, and this
  project uses no registry components, so it was left as it is. If a managed
  component is ever added and will not download, start here.
- The installer warned that the machine's CMake is 4.2.0 where it expects
  4.0.3. It installed and uses its own 4.0.3.
- Every build prints five CMake warnings about `wpa_supplicant` using private
  include directories of `esp_wifi`, and notes about Bluetooth Kconfig choices.
  They come from ESP-IDF's own components, not from this project.
