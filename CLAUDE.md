# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

WiFi Camera is an experimental passive WiFi radar/imaging system that captures synchronized RF signals from multiple software-defined radios (SDRs) and correlates them with webcam video. The goal is to explore passive radar techniques using ambient 2.4 GHz WiFi signals.

## CSI Rig (main line since December 2026)

The main line of this project is now a purpose-built WiFi CSI rig: three
ESP32-C5 boards as a channel sounder (one sender, two receivers) with a
Logitech C920 webcam for ground truth. Its host is the Windows machine
`lion-o` (this checkout), not `panthro`. The SDR system described in the rest
of this file is kept as a 915 MHz side track. Read these before working on the
rig:

- Design, approved 2026-12-19: `docs/superpowers/specs/2026-12-19-csi-rig-design.md`
- Build plan for steps 0 and 1: `docs/superpowers/plans/2026-12-19-csi-rig-foundation.md`.
  Its "Corrections after the step 0 review" section overrides the older task
  text above it.
- Host package and commands: `csi_rig/README.md`. `csi_rig/protocol.py` is the
  source of truth for the wire format.
- Log of the build run, with every ruling made (git-ignored, this machine
  only): `.superpowers/sdd/2026-12-19-csi-rig-foundation/progress.md`

**State:** step 0 (host software, tested against a simulated board) is done.
Step 1 (Tasks 9–13) is done on the first board, which arrived 2026-12-21, and
is merged to `main`; only Task 9's step 6 (the USB ids of the board's bridge
port) waits for a second cable. The board passed the genuineness check (`csi_rig/BOARDS.md`), is
registered as `rx_a`, and runs firmware that answers HELLO, STATUS and
commands over the chip's own USB port (Task 10), keeps its settings in flash
(Task 11), generates the test pattern (Task 12) and, with `role=receiver`,
listens on the radio and sends CSI records only for devices on its named list
(Task 13, steps 1 to 4). The link gate passed on 2026-12-21; capacity and what
happens when the host stops reading are in `csi_rig/firmware/LINK_CAPACITY.md`.
Task 13 step 5 is done: on 2026-12-21 the board sent its first CSI records,
from the owner's access point on 2.4 GHz (9.8 a second, one per beacon; report
in `output/csi_rig/step1_named_csi.json` on this machine). Its 5 GHz radio is
on a DFS channel, which the design excludes, so on 5 GHz the board has been
shown to start but never to receive from a named device. The access point's
addresses are kept only in the git-ignored `output/csi_rig/ap.txt`.
The radio has only ever received; that a started, unconnected station sends
nothing has not been checked over the air. The board's second USB port (the
UART bridge) has never been connected, so the UART link variant is untested.
Windows doubles its serial buffer for the board each time that buffer
overflows, until the board is replugged (a reboot by command does not reset
it): do not run long reader pauses without need, and expect
`test_host_stall_is_counted_not_hidden` to skip, with instructions, once the
buffer has grown. That test passed on its real path on 2026-12-21, straight
after the owner restarted the board.
Step 1 had its whole-step review on 2026-12-21; its three important findings
(the UART variant's receive path, a record cut by `reboot`, the drop counter
for named devices) are fixed, and the plan's last note lists what it hands to
the step 2 plan. The board runs build `10d7ae41`.
Toolchain: `csi_rig/firmware/TOOLCHAIN.md`. Tests:
`python -m pytest tests -q`; tests that need a board are skipped unless
`--csi-port` names one (`--csi-port COM3` on this machine, as the owner named
it on 2026-12-21; check that it is still the board before trusting that).

**Rules for all rig work:**

- Serial ports: open a port only if the owner names it or its USB ids and
  serial number match a board registered in `csi_rig/boards.json`. Never open
  or write to any other port; other projects' boards share this machine. A
  board is identified by asking it (the MAC in its HELLO), never by its USB
  serial number, which several boards may share. Send nothing but `hello` to a
  port until a registered MAC has answered.
- Privacy: no real address of an unlisted device leaves a receiver, no payload
  of a non-rig frame is stored, and camera frames stay on local disk under the
  git-ignored `data/`. Video is recorded only of people who have agreed to it.
- This repo is public on GitHub, by the owner's choice (2026-12-20). The MAC
  and network name of the owner's access point never go into a tracked file, a
  commit message or a pull request: an access point's MAC can be looked up to
  a street address. Session output goes under the git-ignored `output/` and
  `data/`. The board registry `csi_rig/boards.json` is git-ignored.
- People in a recording: flag it for review, never discard it automatically
  (the owner's example: someone 200 m away on a beach is no reason to lose a
  recording). If an identifiable person appears who was not expected, ask the
  owner who was there; do not say who a person is, and delete nothing before
  the owner answers. Do not open camera frames yourself: viewing a frame sends
  it off this machine, and the owner chose review by the output of a detector
  run locally (2026-12-20). If the numbers cannot settle a flag, name the
  frames and ask the owner to look. The full rule is in section 5 of the
  design.
- The rig transmits. Never run it at the owner's workplace or at Noisebridge.

## Hardware Architecture (SDR rig)

The system uses 4 synchronized devices:
- **2x RTL-SDR dongles** (surveillance channels): Left and right positions with omnidirectional antennas, 38cm baseline
- **1x HackRF One** (reference channel): Directional log-periodic antenna, 8 MSPS
+
Physical layout:
```
[RTL-SDR LEFT] <--38cm--> [HackRF+WEBCAM] <--38cm--> [RTL-SDR RIGHT]
```

## Key Concepts

**Passive Radar Theory:**
1. Reference signal captures direct WiFi transmissions (HackRF with directional antenna)
2. Surveillance signals capture reflections from objects (RTL-SDRs with omni antennas)
3. Cross-correlation reveals range and Doppler shifts of reflecting targets
4. Phase difference between RTL-SDR pair estimates angle of arrival

**Data Formats:**
- RTL-SDR: **unsigned** 8-bit IQ (center: 127.5), 2.56 MSPS
- HackRF: **signed** 8-bit IQ (center: 0), 8 MSPS
- This format difference is critical and handled in `load_iq_data()` in process.py

## Code Architecture

### Core Modules

**devices.py** - Hardware detection and identification
- `DeviceManager` class handles all device enumeration
- RTL-SDRs identified by USB path (stored in `RTLSDR_POSITIONS` dict)
- Important: RTL-SDRs have identical serial numbers, differentiated only by USB path
- Detects HackRF, webcam, and GPS devices

**config.py** - System configuration
- Dataclasses for device-specific configs: `RTLSDRConfig`, `HackRFConfig`, `WebcamConfig`, `GPSConfig`
- `CaptureConfig` ties everything together
- WiFi channel frequencies defined in `WIFI_CHANNELS_24GHZ` dict
- `__post_init__` automatically converts channel to frequency in Hz

**capture.py** - Main synchronized capture script
- `StreamCapture` class manages individual device capture threads
- `CaptureMetadata` stores complete session information
- Uses subprocess for rtl_sdr, hackrf_transfer, and ffmpeg commands
- Critical: Each device records `first_data_time` when first bytes arrive for time alignment
- Outputs to `data/<session_id>/` with metadata, timing, IQ files, and frames

**process.py** - Signal processing algorithms
- `load_iq_data()` handles both signed (HackRF) and unsigned (RTL-SDR) formats
- Cross-correlation, FFT, range-Doppler processing functions
- `ProcessingParams` dataclass with physical constants (wavelength, range resolution)
- CFAR (Constant False Alarm Rate) detection parameters

**monitor.py** - Real-time capture monitoring
- Standalone tool to watch active captures
- Monitors file sizes, data rates, device processes
- Can run in live mode (`--live`) for continuous monitoring

**sanity_check.py** - Data validation and quality analysis
- Analyzes IQ data: DC offset, power levels, SNR, spectrum
- Validates frame timestamps and timing synchronization
- Identifies capture issues (clipping, weak signals, timing gaps)

**sync.py** - Synchronization analysis module
- Cross-correlation based stream alignment (more accurate than timestamps)
- Clock drift measurement between RTL-SDR devices
- Sample loss detection and validation
- Generates comprehensive sync reports with warnings/recommendations

**gps.py** - GPS time source
- NMEA parsing for u-blox and compatible GPS receivers
- System clock offset measurement vs GPS UTC
- Position metadata for captures
- Background threaded reading

**spectrum_sweep.py** - Lockstep synchronized spectrum capture
- Sweeps 25 MHz - 6 GHz with all SDRs + webcam
- Barrier synchronization at each frequency step
- RTL-SDRs active ≤1750 MHz, HackRF covers full range
- Outputs per-frequency IQ files with timestamp correlation
- Modes: `--quick` (test), `--full` (~2 hours), `--start/--end` (custom)

**spectrum_sweep_async.py** - Async parallel spectrum sweep (faster)
- All SDRs sweep independently at maximum speed
- RTL-SDRs loop continuously (multiple passes)
- HackRF: single sweep (default) or continuous with `--continuous`
- Duration-based capture: `--duration 1800` for 30 minutes
- Per-device timing logs for post-capture correlation
- Better thermal distribution and more total RF data

## Common Development Tasks

### Environment Setup
```bash
cd ~/Projects/wifi-camera
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Running a Basic Capture
```bash
source venv/bin/activate
python capture.py                    # 10 second default
python capture.py --duration 300     # 5 minutes
python capture.py --channel 1        # WiFi channel 1, 6, or 11
python capture.py --no-hackrf        # Skip HackRF if unavailable
```

### Monitoring a Running Capture
```bash
# In separate terminal
python monitor.py --live             # Continuous monitoring
python monitor.py --devices          # Check device status only
```

### Validating Captured Data
```bash
python sanity_check.py data/<session_id>
```

### Analyzing Synchronization
```bash
# Generate sync report with alignment, drift, and sample loss analysis
python sync.py data/<session_id>
```

### Loading IQ Data for Processing
```python
from process import load_rtlsdr_iq, load_hackrf_iq
import numpy as np

# RTL-SDR (unsigned 8-bit)
iq_left = load_rtlsdr_iq('data/session/rtlsdr_left.bin', samples=1000000)

# HackRF (signed 8-bit)
iq_ref = load_hackrf_iq('data/session/hackrf.bin', samples=1000000)
```

### Time Alignment Between Devices
```python
import json

with open('data/session/timing.json') as f:
    timing = json.load(f)

with open('data/session/frame_timestamps.json') as f:
    frames = json.load(f)

# Calculate IQ sample index for a video frame
frame_time = frames['frames'][100]['timestamp']
rtl_start = timing['streams']['rtlsdr_right']['first_data_time']
sample_rate = timing['sample_rates']['rtlsdr']
sample_index = int((frame_time - rtl_start) * sample_rate)
```

## Output Structure

Each capture session creates:
```
data/<session_id>/
├── rtlsdr_left.bin          # Left RTL-SDR IQ data (uint8)
├── rtlsdr_right.bin         # Right RTL-SDR IQ data (uint8)
├── hackrf.bin               # HackRF IQ data (int8)
├── frames/                  # JPEG frames at ~30fps
│   └── frame_NNNNNN_TIMESTAMP.jpg
├── metadata.json            # Capture configuration
├── timing.json              # Per-device first_data_time for sync
├── frame_timestamps.json    # Per-frame timestamps
└── DATA_FORMAT.md           # Auto-generated format documentation
```

## Important Implementation Details

### Device Detection Order
RTL-SDR devices must be consistently identified across captures:
1. USB path is queried from sysfs
2. Path is matched against `DeviceManager.RTLSDR_POSITIONS` dict
3. Position (left/right) determines which antenna is which for interferometry
4. Update `RTLSDR_POSITIONS` if USB ports change

### Time Synchronization
- All timestamps use `time.time()` (system clock, not GPS yet)
- Each device records `first_data_time` when first bytes arrive
- Capture uses barrier synchronization for coordinated SDR process starts
- `first_data_time` reflects USB buffer delivery, not ADC start
- **Cross-correlation alignment** (via `sync.py`) is more accurate than timestamps
- Typical alignment: <10ms between RTL-SDRs after correlation
- Clock drift: ~10-50 ppm between RTL-SDRs (measurable over 5+ minutes)
- Frame timestamps embedded in filenames: `frame_000000_1763938203.738430.jpg`

### Data Rate Management
5-minute capture produces ~8 GB:
- RTL-SDR (each): ~4.8 MB/s → 1.4 GB
- HackRF: ~10 MB/s → 3 GB
- Webcam: ~5 MB/s → 2 GB

Total sustained rate: ~25 MB/s

### Signal Processing Workflow
1. Load IQ data with correct signedness (unsigned for RTL-SDR, signed for HackRF)
2. Normalize to [-1, 1] range (formulas differ by device)
3. Cross-correlate reference (HackRF) with surveillance (RTL-SDR)
4. FFT for Doppler processing
5. Phase difference between RTL-SDR pair for angle estimation

### Physical Parameters
- Channel 6: 2437 MHz → wavelength 12.5 cm
- RTL-SDR bandwidth: 2.4 MHz → range resolution 62.5m
- HackRF bandwidth: 10 MHz → range resolution 15m
- Antenna baseline: 38 cm (~3 wavelengths at 2.4 GHz)

## Known Issues & Quirks

1. **RTL-SDR Serial Numbers**: Both devices report "00000001" - must use USB path
2. **Signed vs Unsigned IQ**: HackRF uses int8, RTL-SDR uses uint8 - easy to mix up
3. **Antenna Mismatch**: Current setup uses mismatched antennas → weaker correlation
4. **GPS Time Offset**: `gps.get_time_offset()` returns `(system_recv_time - gps_time)` anchored at the moment the NMEA sentence completing the last fix arrived on the serial port. This is (true clock offset) + (NMEA transport latency from the GPS instant to serial delivery), and the NMEA-latency floor is typically tens to ~150 ms depending on the receiver. Sub-ms accuracy requires PPS hardware sync.
5. **Buffer Overflows**: At high CPU load, SDR processes may drop samples
6. **RTL-SDR Thermal Throttling**: Devices overheat during extended captures (>30 min). Add heatsinks or cooling breaks. Full spectrum sweeps (~2 hours) will likely cause thermal crashes without cooling.

## Testing & Validation

Successful capture indicators (from sanity_check.py):
- SNR: 20-50 dB across all devices
- DC offset within tool tolerance: RTL-SDR raw I/Q mean within ±15 of 127.5
  (uint8 center); HackRF DC offset check is not enforced (int8, centered at 0)
- I/Q channel std > 1 (i.e., not stuck or saturated)
- Cross-correlation between LEFT and RIGHT > 0.5 = strong

Frame-rate and per-device timing-gap checks live in `sync.py` (see
`SessionSync.generate_report`), not `sanity_check.py`.

## Future Development Areas

1. **AWS-side processing**: heavy compute (range-Doppler over long captures,
   ML training on the SageMaker manifests) runs on AWS — not locally.
   `export_sagemaker.py` produces the upload-ready training packages;
   the capture node only does sanity-checking locally.
2. **GPS PPS Sync**: Hardware timing from GPS 1PPS signal (u-blox 7 installed)
3. **Real-time Processing**: Live correlation display during capture
4. **Matched Antennas**: Identical antennas for better phase coherence
5. **Machine Learning**: Pattern recognition correlating RF and visual data

## 915 MHz Bistatic Radar Subsystem

**Location:** `radar_test_915mhz/`

**Rationale:** RTL-SDR dongles (NESDR SMArt v5) have a maximum frequency of 1.75 GHz and cannot receive 2.4 GHz WiFi signals. A separate 915 MHz ISM band passive radar system was created for testing and development.

**Hardware Configuration:**
```
[RTL-SDR LEFT] <--38cm--> [HackRF TX] <--38cm--> [RTL-SDR RIGHT]
                            [WEBCAM]
```

**Key Differences from Main System:**
- **Frequency:** 915 MHz (902-928 MHz ISM band)
- **HackRF:** Transmits CW beacon (`beacon_900mhz_cw.iq`) - not receiving
- **RTL-SDRs:** Both act as surveillance channels (bistatic configuration)
- **Sample Rate:** 2.56 MSPS (same as main system)
- **Synchronization:** Uses same barrier sync and timing infrastructure

**Main Script:** `capture_bistatic_915.py`
- Simplified version of `capture.py` adapted for bistatic operation
- Records `first_data_time` for microsecond-precision synchronization
- Outputs same structure: timing.json, metadata.json, IQ bins, frames/

**Validation Results (5-minute test):**
```
Capture duration: 302.1s
Streams:
  ✓ rtlsdr_left:  722,993,152 samples - loss: -0.02%
  ✓ rtlsdr_right: 723,255,296 samples - loss: -0.06%
  ✓ webcam: 9,000 frames @ 29.8 fps

Cross-correlation (retracted, see below):
  Offset: +40,120 samples (+16.72 ms)
  Confidence: 1.00
  Clock drift: 0.76 ppm
```

The cross-correlation offset and drift above were a false positive: the old
`sync.py` confidence scored ~1.0 on unrelated noise. With the corrected
measure this capture gives confidence 0.00 for both (no shared wideband signal
to correlate on). Sample counts and loss are unaffected. Treat any
pre-December-2026 "confidence" figure from `sync.py` as unverified.

**Status:** Capture works (sample counts, timing files, frames). The radar signal does not yet: `radar_test_915mhz/doppler_915.py` (December 2026) found the beacon arriving at only 25–40 dB-Hz in the 5-minute test, far too weak to show a person, and no motion was detected with the rig standing still. Fix the beacon level and re-capture before further processing work. A CW beacon gives Doppler only, never range.

**Documentation:** See `radar_test_915mhz/README.md` for complete usage guide and the analysis result.

## System Context

This system runs on Dell Latitude 7404/7414 (Ubuntu 24.04 LTS):
- Hostname: panthro
- User: tempest
- Related projects: data-sponge (mobile sensors), wt6000-remote-access (dashboard)
- See ~/Projects/CLAUDE.md for full system documentation
