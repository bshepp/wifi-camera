# CSI rig: purpose-built WiFi sensing instrument

Design, 2026-12-19. Status: approved by the owner on 2026-12-19. Step 0 of
section 9 (the host software, tested against a simulated board) was built on
2026-12-19 and 20. Step 1 (the first board: firmware, link gate, first CSI from
a named device) was built on 2026-12-21; the build plan's notes hold its
results. Amended since approval, in
dated notes: section 5 (consent to video, people in a recording), section 7.3
(finding boards), section 7.6 (labels) and section 12 (item 9, telling
materials apart).

## 1. Intent

The owner has wanted to see a room by its radio reflections since radar school
around 2000. The SDR rig was the first attempt. This week's analysis showed why
it could not work as built: the 915 MHz beacon arrived 25–40 dB-Hz at the
receivers, the transmitter sat 38 cm from them so a person's echo was about
−40 dB against the direct path, the "perfect sync" figure was a scoring
artefact, and the December model did worse than a constant image.

This design replaces the main line with an instrument that fixes those causes:
a coherent 2.4/5 GHz channel sounder built from ESP32-C5 boards, a camera for
truth, and checks that can fail. The project has no deadline. It is built for
the love of it, so the instrument is built properly first and the inference
comes second.

**What "CSI" is, in radar terms.** A WiFi receiver estimates the channel from
the training field at the start of every packet. The ESP32 exposes that
estimate: one complex number per OFDM subcarrier. It is a sampled channel
frequency response H(f) across the signal bandwidth, one snapshot per packet.
A stream of packets at a fixed rate is therefore a slow-time series of H(f),
exactly the raw material of a pulse-Doppler radar with the packet as the pulse.

**What the physics allows on this hardware.** Stated now so nobody is surprised:

| Quantity | Value | Consequence |
|---|---|---|
| Bandwidth | 20 MHz (HT20, HE20) or 40 MHz (HT40) | Path-length resolution c/B is 15 m or 7.5 m. A room is one or two cells. No ranging inside a room from one channel. |
| Slow-time rate | 200 packets/s default | Doppler to ±100 Hz. A 1.5 m/s walker gives up to 24 Hz at 2.4 GHz and 52 Hz at 5.2 GHz. |
| Phase between packets | Random on stock boards | Carrier and timing offsets change per packet. Amplitude is trustworthy, raw phase is not. Doppler comes from amplitude beating against the direct path, as in `doppler_915.py`. |
| Phase between receivers | Not coherent | Two stock boards have separate crystals. No angle of arrival until two receivers share a clock. |

So version 1 measures Doppler and the frequency-selective fading pattern of the
room, on two receivers, with exact packet-level alignment between them. Range
and angle are on the growth path (section 12) and the firmware must not
preclude them.

## 2. Goals

**Stage A, the instrument.** A rig and toolchain that:

1. Records every packet's CSI from two receivers with nothing altered between
   the radio and the disk.
2. Accounts for every packet: sent, heard, logged, or lost, and where.
3. Ties both receivers and the camera to one timeline, with a check on each tie
   that can fail.
4. Has a measured noise floor that agrees with prediction, or a known reason
   why it does not.
5. Shows a walking person, rig standing still, clearly above the empty-room
   level, on two separate days.

**Stage B, the inference.** From radio alone: is someone in the room, and
roughly where. Scored against the camera under the rules in section 10. The
model itself gets its own design once Stage A data exists. This document fixes
only the scoring rules and the data contract, so the instrument records what
scoring will need.

## 3. Non-goals for version 1

- Reconstructing a picture. That comes after Stage B passes.
- Measuring range or angle.
- 5 GHz as the default band. It is surveyed, not relied on.
- The XM125 60 GHz radar. The owner's decision on 60 GHz emission is pending.
  The session format leaves room for it.
- Controlling the sender over the air.
- A graphical live display. The capture tool prints live numbers only.
- Any change to the 915 MHz SDR side track, or to `capture.py`.

## 4. Anti-goals

These would make the work a failure even if everything runs:

- **A result reported without its control.** Every claim of detection carries
  its empty-room level and its no-radio baseline. December's 18.7 dB PSNR
  looked like a result until the constant-image baseline scored 19.6.
- **A timing claim with no way to fail.** The old `sync.py` scored 1.00 on
  noise. Every alignment figure here comes with an independent check.
- **Firmware that improves the data.** No scaling, averaging, filtering or
  gain compensation before logging. The exporter's signedness bug corrupted
  half the RTL-SDR samples and nobody could tell from the output.
- **Silent loss.** A dropped packet or record that cannot be counted.
- **Storing anything that identifies someone else's device, or any frame
  content.** See section 5.

## 5. Constraints

- **Hardware is what the owner has or has ordered.** Three
  ESP32-C5-DevKitC-1-N8R8 (one arrives first; two more follow if it checks out
  as genuine), the Logitech C920, an ABS project box with nylon hardware and
  brass corner inserts, USB cabling. No downconverters.
- **Emissions.** Only at a place where the owner has the say over the radio
  environment. Never at work or at Noisebridge, where active emitters are
  barred. Use the certified module through the standard ESP-IDF WiFi API
  with the country code set, so channel and power limits are enforced by the
  stack. On 5 GHz use non-DFS channels only (36–48, 149–165).
- **Airtime.** The sender occupies a few percent of one channel at 200
  packets/s. Pick the quietest channel. Prefer 20 MHz modes on 2.4 GHz, since
  HT40 there takes two of the three non-overlapping channels.
- **Privacy.** CSI comes from a frame's preamble, so no design here reads
  frame content, and no payload from a non-rig frame is ever stored. What a
  receiver could store about a stranger's device is its address, when it
  transmitted and how strongly: a record of other people's comings and goings.
  The rule is that no real address of an unlisted device ever leaves a
  receiver. A receiver sorts what it hears into three classes:
  - **Rig senders**, recognised by the payload. Logged in full.
  - **Named devices**, on an explicit list of the owner's own equipment, such
    as the owner's access point. Logged under their real address.
  - **Ambient**, everything else, and off unless a session asks for it. The
    address is replaced inside the receiver by a keyed hash. The key is random
    for each session, held in memory only, never written anywhere, and gone
    when the session ends. So a pseudonym is stable within a session, cannot
    be turned back into an address, and cannot be linked to another session.
    No other address from the frame is kept.

  A plain salted hash would not do: there are few enough possible addresses
  that anyone holding the salt could try them all. Hence a secret key that is
  thrown away. Camera frames show people and stay on local disks under the
  gitignored `data/`.
- **Consent to video.** Video is recorded only of people who have agreed to
  it: the owner, and anyone else in the camera's view only with their consent.
  The camera runs only during a session the owner starts and ends. A
  session's notes name who is expected in view. *Added 2026-12-20 at the
  owner's instruction. The owner notes that this rule, like the imaging policy
  of the other projects, has to be revisited before any camera runs
  constantly.*
- **People in a recording: flag and review, never discard automatically.**
  Owner, 2026-12-20: a recording is not to be thrown away because someone is
  200 m off on a beach. A recording in which a person is detected is flagged.
  Being flagged deletes nothing. A flagged recording is held until its review
  is done: not used for training, not copied off the machine. The review puts
  each person seen into one of three classes:
  - *Expected.* Named in the session's notes as present and agreeing, normally
    the owner. Nothing to do.
  - *Not identifiable.* Too small, too blurred or too far for someone who
    knows them to recognise them. The recording is kept and the fact is noted.
    Working test, to be checked against real frames (builder's proposal): a
    person standing under about 100 pixels tall in the frame. That is the
    "observe" level of the video-surveillance standard EN 62676-4, 62 pixels
    per metre of scene; its "recognise" level is 125. Someone 200 m from the
    C920 stands about 12 pixels tall.
  - *Identifiable and not expected.* The reviewer asks the owner who was there
    and whether they agreed, and the owner decides what happens to the
    recording. Nothing is deleted or released before the owner answers.

  The reviewer is Claude. It can say that a person is clearly visible. It does
  not say who a person is, which is why it asks. The owner chose on 2026-12-20
  how it looks: at the output of a detector that runs on this machine (counts,
  box sizes, confidences, times), never at the frames themselves, which would
  leave the machine to be processed by the model's provider. The detector is
  the one section 7.6 already needs for labels, and its box height is the
  pixel test above. A detector misses people who are partly hidden or at the
  edge of the frame and raises false alarms on pictures and screens, so the
  flag is set generously, at a low confidence. Where the numbers cannot settle
  a flag, the reviewer names the frames and the owner looks at them.
- **Shared machines.** Other projects use the same computers. Offline jobs run
  at low priority with few threads, and check free RAM, GPU and disk first.
  Heavy training runs on AWS, as the project already does.
- **Other repos.** `F:\utility-projects\machines` and the inventory are
  read-only for this work. Registering the new boards there is the owner's job.
- **Version control.** Nothing is committed unless the owner asks.

## 6. Approaches considered

1. **Stock firmware first.** Flash Espressif's `csi_send` and `csi_recv`
   examples unmodified and parse their text output. Fastest route to a first
   answer. Gives up control of format, timing and loss accounting: the example
   prints text rows through `ets_printf`, carries only a bare counter, and has
   no record of what was dropped.
2. **Purpose-built.** Own firmware and host tools: numbered and timestamped
   packets, binary records, loss accounting, verified timing. Slower to first
   data. Everything after it rests on a known instrument.
3. **Home router as the sender.** One receiver listens to the access point.
   Closest to the original ambient-WiFi idea. The owner controls neither rate,
   power, position nor waveform, so a null result cannot be interpreted.

**Chosen: 2**, by the owner: "We have no deadlines. This is for the love of
it." Approach 3 survives as the named-device and ambient classes of the
receiver. Approach 1 survives as the reference to read while writing the
firmware.

## 7. The design

### 7.1 Physical layout

```
                      about 4 m, across the space people use
   SENDER  . . . . . . . . . . . . . . . . . . . . . . .  BOX (ABS)
   C5 #1                                                  C5 #2  rx_a
   on a USB charger                                       C5 #3  rx_b
   or power bank,                                         C920, looking back
   LED facing the box                                     along the link
                                                          |
                                                          USB to the host
```

The sender stands alone across the room. The box holds both receivers and the
camera. This is a long-baseline bistatic layout, and the baseline is the point.
The echo-to-direct power ratio for a target of cross-section σ is

    P_echo / P_direct = σ d² / (4π R_t² R_r²)

with d the sender-to-receiver distance. For σ = 1 m²:

| Geometry | Ratio | Amplitude ripple |
|---|---|---|
| December: d = 0.38 m, person at 3 m | −38 dB | 1.2 % |
| New: d = 4 m, person 1.5 m off the midpoint | −15 dB | 18 % |
| New: d = 4 m, person 3 m off the midpoint | −21 dB | 9 % |

About 20 dB comes from geometry alone. The numbers are estimates; σ for a
person at these frequencies is taken as 0.5–1 m².

Rules for the box: boards rigidly fixed, no loose cable near an antenna, each
board's antenna end at least 15 mm from a brass insert or wiring, receivers as
far apart as the box allows. A board that wobbles reads as motion.

Geometry is a recorded variable, not a fixed property. Each session's metadata
holds the measured distances and a photo. Moving `rx_b` out of the box onto a
long cable, to form a second independent link, is an experiment the format
already supports.

**Test spots.** The rig is portable and has no permanent home. It is set up and
taken down at a regular test spot. The static response of a room is its clutter
map, and it changes whenever the rig or the furniture moves, so comparing one
day with another depends on putting the rig back the same way.

- A spot is a named thing with its own record: where it is, a photo, the
  measured sender and box positions and heights, the walking paths, and the
  empty-room response last seen there.
- Positions are marked on the floor. The sender stands on a fixed-height stand.
- At the start of every session the tool compares the empty-room response with
  the spot's reference and prints how closely the rig was put back.
- A good spot: 4–5 m clear between sender and box, furniture that stays put,
  power at both ends, a floor that can be marked, a room that can be emptied.
- The first regular spot is the owner's living room. The owner chose it so
  that nobody sits beside the rig during a session, and to keep it away from
  the large metal objects in the shop area.

### 7.2 Firmware

One ESP-IDF project in C. One image for every board. The role and settings are
runtime configuration held in flash, so a board keeps them across power cycles
and the sender can run from a power bank with no computer attached.

**Settings, all changeable over the serial port without reflashing:** role
(sender, receiver, idle), band and channel, PHY mode (HT20, HT40, HE20),
packet rate (50–500 per second, default 200), transmit power, the list of named
devices, ambient logging on or off with its session key and rate cap, CSI
acquisition flags, gain mode (automatic, or frozen at a measured baseline), LED
flash schedule.

**Roles stay symmetric.** Any board can be told to send or receive, and the
channel can be changed at runtime. Version 1 never uses both at once, but the
growth path needs it (section 12).

**Sender.** Transmits ESP-NOW broadcast frames at the set rate and PHY mode, as
Espressif's example does. Each frame's payload carries:

- a magic number and protocol version
- the sender's MAC and a boot id (random at each power-up)
- a 32-bit sequence number
- the sender's microsecond clock at the moment of the send call
- its current settings (channel, mode, rate, power)
- its uptime and die temperature
- one bit saying whether its LED was lit for this packet

The sender has no link to the host during a session. Everything known about it
comes from what the receivers hear, so its settings are recorded as observed
and a mid-session reboot shows up as a new boot id.

**Sync flash.** On a schedule tied to the sequence number, the sender lights
its LED for a fixed number of packets. The camera sees the flash. This ties
video frames to packet numbers without using the signal under test.

**Receiver.** For every accepted frame the CSI callback copies the estimate and
its metadata to a queue and returns. Espressif's documentation requires this:
the callback runs in the WiFi task. A lower-priority task frames each entry
into a binary record and writes it to the serial port. A record holds:

- the receiver's microsecond receive timestamp
- from the sender's payload: sequence number, boot id, send timestamp, LED bit
- RSSI, noise floor, channel, secondary channel, rate, signal format
- AGC gain, FFT gain, and the vendor library's compensation factor
- the validity flags (`first_word_invalid`, `rx_channel_estimate_info_vld`)
- the CSI length and the CSI bytes exactly as delivered

Other record types: a hello record at boot (MAC, firmware version and build
hash, settings), a status record once a second (uptime, packets heard, packets
accepted, records dropped because the queue or port was full, free memory,
temperature), a settings record whenever anything changes, and text log lines.

**Named and ambient frames.** These produce the same record without the
sender's payload fields, carrying the real address or the pseudonym. Rig
packets always go first. Ambient records are capped per second and dropped
first when the port is busy, and those drops are counted separately. A busy
channel must never cost a rig packet.

**Record framing.** Every record has a sync marker, type, length and checksum,
so the host can find its place after garbage and reject a damaged record.

**No processing in firmware.** The CSI bytes are logged as delivered. Gains are
logged beside them and applied later on the host.

**Test pattern.** A board can be told to emit synthetic records of any size at
any rate, with content the host can regenerate. This soaks the serial path and
checks it bit for bit with no radio involved. It is the positive control for
everything downstream of the antenna, and it is what a single board can prove
on its own.

**Throughput.** Worst case at the default rate is HE20: 490 CSI bytes plus
about 60 bytes of record per packet, 110 kB/s at 200 packets/s. A UART at
921,600 baud carries 92 kB/s and is not enough. The board offers a UART bridge
rated to 3 Mbit/s (300 kB/s) and a native full-speed USB port. The capacity of
the chosen port is measured with the test pattern. The capture tool refuses any
mode and rate whose data rate exceeds half that measured capacity. So 500
packets/s is available in HT20 (87 kB/s) and HT40 (147 kB/s) on either port,
and in HE20 (275 kB/s) only if the native port proves to carry 550 kB/s.

### 7.3 Host capture

A new Python package beside the existing code. It does not modify `capture.py`.

The rig is portable, so the recorder runs on both systems from the start:
Windows on lion-o, the workstation where development and bench work happen, and
Linux on a laptop at the test spot. panthro, which ran the SDR rig, is the
expected laptop. This costs a second camera backend.

- **Finding boards.** Open each candidate serial port and read the hello
  record. Boards are known by the MAC they report, mapped to a name (`tx`,
  `rx_a`, `rx_b`) in a small config file. Port numbers and USB paths play no
  part, which removes the fragility of `RTLSDR_POSITIONS`.
  *Amended 2026-12-19 after the step 0 review (builder's call, for the owner
  to check):* a port is a candidate only if the owner names it, or if its USB
  serial number is in that config file (`csi_rig/boards.json`, written by
  `board register`). USB ids alone are not enough, because every ESP32 with
  native USB shares them and the machine has other projects' boards on it.
  The first time a board is plugged in, its port is named once to register it.
  *Amended 2026-12-20 at the owner's instruction, after the inventory showed
  all three of the owner's ESP32 devkits reporting the same USB serial number,
  `0001`:* the USB serial number says only that a port may be opened and asked.
  It never says which board is there, and several registered boards may share
  one. A board is identified by the MAC in its hello, as the first sentence of
  this item says, and a tool may be given a board's name in place of a port.
  A port opened because it matches the registry is sent `hello` and nothing
  else; if the MAC that answers is not registered, the port is closed and not
  used. If more ports share a USB identity than there are registered boards
  with it, one of them is not a rig board, and none is opened until the owner
  names it (builder's call, for the owner to check).
- **Raw first.** Each receiver's byte stream goes to disk verbatim. Beside it
  goes an index of host read times: for each read, the byte offset, a monotonic
  clock reading and the wall-clock time. Decoding is a separate step that can
  be rerun, so a decoder bug can never cost a recording.
- **Camera.** The C920's own MJPEG frames, saved unmodified with a host arrival
  time each, in the existing `frames/` and `frame_timestamps.json` layout. The
  existing `WebcamCapture` class already does this on Linux. Exposure is fixed
  so the frame rate cannot drop in dim light.
- **Session start.** The tool reads each receiver's settings, refuses to start
  if the two receivers disagree, waits until both hear the sender, runs the
  put-back comparison for the named spot, then records. If ambient logging is
  on, it makes the session key, gives the same key to both receivers so one
  device gets one pseudonym on both, and never writes it down. It prints live
  per-receiver packet rate, loss, RSSI and one motion number.
- **Session folder.** Same family as existing sessions:

```
data/<session_id>/
├── metadata.json           settings, firmware versions, board MACs, host,
│                           spot name, geometry, put-back score, named
│                           devices, ambient on or off, notes, session type
├── timing.json             start and stop times, per-stream first-data times
├── rx_a.raw  rx_a.index    verbatim receiver bytes + host read-time index
├── rx_b.raw  rx_b.index
├── frames/                 camera JPEGs as delivered
├── frame_timestamps.json
└── derived/                everything re-creatable: decoded CSI, check
                            report, labels, analysis output
```

Expect about 0.4 GB per receiver per hour in HE20, plus about 18 GB per hour of
camera frames at the current 1280×720, 30 frames/s and 5 MB/s. That camera
setting is kept, because the eventual picture goal needs it and existing
sessions use it. The default session length is 10 minutes, about 3 GB. Before
starting, the tool checks that free disk is at least twice the expected session
size and refuses otherwise.

### 7.4 One timeline

Four clocks exist: the sender's microsecond counter, each receiver's, and the
host's. The camera has no clock the rig can read; its frames take host time on
arrival.

- **Receiver to receiver.** Both receivers hear the same numbered packet at the
  same instant, to within nanoseconds of path difference. Alignment between
  receivers is by sequence number and is exact. No correlation is involved and
  no clock is needed.
- **Receiver to host.** Every record carries the receiver's clock. Host arrival
  time is receiver time plus a delay that is never less than some minimum. A
  straight line through the lower edge of (arrival − receiver time) gives
  offset and drift. This mapping is what places radio data on the camera's
  timeline, so it is the one that needs checking.
- **The check that can fail.** Map both receivers' timestamps for the same
  packet into host time through their two separate fits. They must agree. The
  spread of the difference is the measured error of the host-time mapping.
- **Sender clock.** Not needed for alignment. The send timestamp against the
  receive timestamp shows channel-access delay and sender stalls, and gives an
  independent count of elapsed time.
- **Camera to radio.** The sync flash gives the offset between camera frames
  and packet numbers directly. Independently, radio motion energy and video
  motion energy are compared across a range of lags, as `doppler_915.py` does.
  The two estimates must agree to within a frame.

### 7.5 Checks and first light

**Session check** (the counterpart of `sanity_check.py`). Per receiver: packets
sent, heard and logged; loss split into over-the-air and serial; gap histogram;
checksum failures; sender reboots; gain behaviour; RSSI and noise floor; CSI
length and format against the configured mode; the timing figures of 7.4; the
put-back score. For ambient sessions, a table per pseudonym: frames, rate,
formats, and how steady its signal strength is, which marks the stationary
transmitters worth using as illuminators. Exit status reflects pass or fail.

**Mode survey** (bench tool). Steps the rig through each band and mode and
reports for each: whether CSI arrives at all, its length, delivery rate, and
amplitude stability in an empty room. The default mode is chosen from this
table, not from the datasheet.

**First light** (the counterpart of `doppler_915.py`). Gain-corrected amplitude
per subcarrier on a uniform time grid built from sequence numbers, with lost
packets as gaps. From it: a motion level over time, an amplitude-Doppler
spectrogram, the empty-room noise floor against its prediction from the
reported signal-to-noise ratio, and the comparison with video motion including
the lag scan and the shifted-data null.

**Definitions, frozen before any data is seen.** These are the quantities the
gates in section 9 use. They follow `doppler_915.py`.

    a_k(t)   gain-corrected amplitude of valid subcarrier k
    x_k(t) = a_k / lowpass_0.3Hz(a_k) − 1, then band-limited to 0.3 Hz .. W
    W      = 40 Hz at 2.4 GHz, 80 Hz at 5 GHz   (a 2.4 m/s target)
    M(t)   = sqrt( mean over k and over a 1 s window of x_k² )     motion level

    Predicted empty-room floor, for packet rate R:
    SNR    = 10^((RSSI − noise floor)/10), both as reported per packet
    A_k    = mean raw amplitude of subcarrier k, in counts
    s_k    = sqrt(2W/R) · sqrt( 1/(2·SNR) + 1/(12·A_k²) )
    M_pred = sqrt( mean over k of s_k² )

The first term is receiver noise. The second is the quantisation of signed
8-bit I and Q. At 30 dB, R = 200 and W = 40 Hz, the prediction is 1.4 %. The
geometry of 7.1 predicts a walker at 6–13 % RMS, so 4 to 9 times the floor.
The live motion number printed during capture is M(t).

### 7.6 Labels

An offline step run on lion-o turns frames into labels: per frame, the number
of people, a box for each, body keypoints, and confidences. The file records
the detector's name, version and weight hash. Before any label set is trusted,
the owner looks at a contact sheet of about 200 sampled frames with the boxes
drawn on. Empty-room sessions are run through the detector too, to measure its
false-alarm rate. The same output drives the review of people in a recording
(section 5).

Position in version 1 is position in the image: box centre and box height.
Floor coordinates from marks on the floor can come later.

## 8. Facts this rests on

Checked on 2026-12-19 against Espressif's documentation and example source.

| Fact | Source | Status |
|---|---|---|
| Subcarriers on the C5: 53 (legacy), 57 (HT20), 117 (HT40), 245 (HE20); 106, 114, 234 and 490 bytes. The docs table also lists 228 and 468 bytes for some 40 MHz and HE cases, and was not fully legible when fetched. The decoder takes the length from each record and never assumes it | ESP-IDF vendor-features page for esp32c5 | Documented |
| Each subcarrier is two signed bytes, imaginary first | same | Documented |
| The first four CSI bytes can be invalid, flagged by `first_word_invalid` | same | Documented |
| The CSI callback runs in the WiFi task and must not block | same | Documented |
| CSI calls fail unless promiscuous mode is on | ESP-IDF API reference | Documented |
| The example sends ESP-NOW broadcast at 100/s in HT40 at MCS0, with a 4-byte counter, and the receiver reads it from the frame payload | `csi_send` and `csi_recv` source | Read in source |
| Per-packet AGC and FFT gain are available through `esp_csi_gain_ctrl` | `csi_recv` source (call sites only; the header was not found) | Partly verified |
| The board has two USB-C ports: a UART bridge to 3 Mbit/s and the chip's own full-speed USB. RGB LED on GPIO27 | DevKitC-1 user guide v1.2 | Documented |
| Stable ESP-IDF is v6.1.1 and supports the C5 | ESP-IDF stable docs | Documented |
| Espressif ranks the C5 best of its chips for CSI | ESP-Techpedia | Vendor claim, no numbers |
| HE20 CSI (245 subcarriers) is delivered for ESP-NOW frames sent in HE20 | none | **Unverified. Bench test.** |
| CSI on 5 GHz works; a frozen-buffer fault is cured by a config field | third-party report of an Espressif issue | **Unverified. Bench test.** |
| Access-point beacons on 2.4 GHz yield no CSI, being non-OFDM | general knowledge | **Unverified.** Affects ambient mode only |
| A receiver sees the sender's send timestamp jittered by channel access delay | general knowledge | Expected; measured by the checks |
| Ambient frames on a busy channel can outrun the serial port | estimate | **Unverified.** Handled by the cap and priority rule in 7.2 |
| The chip can compute a keyed hash per frame at ambient frame rates | estimate | **Unverified. Step 6.** |
| Timing error of the chain under 1 ms | estimate | **Unverified. Measured by 7.4.** |

HT40, the mode Espressif's own example uses, is the fallback if HE20 does not
deliver.

## 9. Order of work and gates

Hardware arrives in two steps, and the order follows it.

| Step | Needs | Delivers | Gate |
|---|---|---|---|
| 0 | Nothing | Record format, decoder, a simulated receiver that emits a byte stream with known gaps, drift and corruption, and tests against it | Decoder recovers every injected fault exactly |
| 1 | One C5 | The genuineness check below. Toolchain installed and pinned. Firmware boots, reports hello and status, and runs the test pattern | Test pattern received bit for bit, zero drops, for ten minutes at twice the default data rate. Real CSI from the owner's access point as a named device is tried and reported, but is not a gate, since it depends on what that access point happens to send |
| 2 | Three C5s | Sender role, two receivers, mode survey, throughput soak | G1, G2 below |
| 3 | Camera | Session capture, session check, sync flash | G3 |
| 4 | A person and an empty room | First light | G4, G5 |
| 5 | Sessions from two or more days | Labels | Contact sheet accepted by the owner |
| 6 | Any time after step 2 | Ambient logging | With a known test device left off the named list and transmitting nearby, its real address appears nowhere in the session folder, its pseudonym is the same on both receivers, and differs in the next session. Rig packet loss is no worse with ambient on |

**Genuineness check, the first task of step 1.** The owner buys the other two
boards only if the first is genuine. The check: `esptool` identifies the chip
as an ESP32-C5 with 8 MB of flash on two readings that agree, the chip
revision and MAC are read and reported, and the board boots this firmware. Radio performance is not part of
it. The owner decides on the order from that report.

Stage A gates. Thresholds marked * are first estimates, to be revised once and
in writing after the first real data, never tuned to make a result pass. The
quantities are those defined in 7.5.

- **G1 Integrity.** Ten minutes at 200 packets/s in the chosen mode: zero
  records dropped on the serial path, by the firmware's own counter.
  Over-the-air loss is reported, not required to be zero; above 2 %* is flagged.
- **G2 Host-time mapping.** Same-packet time difference between receivers,
  each mapped to host time through its own fit: spread under 1 ms*, no trend
  over the session.
- **G3 Camera timing.** Flash-derived offset steady to one frame over ten
  minutes, and within one frame of the motion-lag estimate.
- **G4 Noise floor.** Empty-room median M within a factor of 2* of M_pred, or
  the difference explained.
- **G5 First light.** Rig untouched, person walking 2–4 m from the link: median
  M while walking at least 3×* the empty-room median, and correlation of M with
  video motion above the 99 % point of the shifted-data null. Reproduced on a
  second day. This is the test December's capture failed: 3.53 % moving against
  3.46 % still, and r = +0.08 against a threshold of +0.10.

## 10. Stage B scoring rules, fixed now

- **Headline number:** a session recorded on a different day from all training
  sessions, at the same spot. With a portable rig that means after a take-down
  and a fresh set-up, which is the harder test and the honest one. The put-back
  score is reported beside it.
- **Within a session:** validation is a contiguous block in time with a gap
  either side, as `export_sagemaker.py` now does.
- **Baselines without radio:** majority class for presence, mean training
  position for location. The model must beat them on the headline number.
- **Radio-swap control:** fed CSI from a different time, the model must fall to
  the baseline. If it does not, it is not using the radio.
- **Empty room:** false-alarm rate on empty-room sessions is reported beside
  every result.
- **Session types to record each day**, rig untouched throughout: empty room;
  a person standing still at marked spots; walking marked paths; free movement.

## 11. Left to the builder

- Exact record layout, sync marker and checksum.
- Which USB port carries data and which carries logs, subject to the capacity
  rule in 7.2.
- The ESP-IDF version, pinned along with every component version in the repo.
  Whether `esp_csi_gain_ctrl` is taken from the component registry or its
  source is read and ported.
- Whether the sender also builds for the original ESP32. Optional.
- The on-disk form of decoded CSI.
- The camera input on Windows, and how exposure is fixed on each system.
- Whether the on-board LED is bright enough for the camera at working distance.
  If it is not, an external LED on a spare GPIO.
- The person detector, given: weights from a known source, name and hash
  recorded, runs within the shared-machine limits.
- Module and command names, and where in the repo the package lives. Expected:
  a new top-level directory holding the firmware project and the host package,
  with tests under the existing `tests/`.
- Documentation: a README for the subsystem, and an update to the project's
  `CLAUDE.md` and `README.md` when Stage A passes.

## 12. Growth path

Not built now. Listed so that nothing in version 1 closes the door.

1. **Live Doppler waterfall.** A scope for the bench.
2. **Second link.** Move one receiver out of the box.
3. **5 GHz.** Half the wavelength, twice the Doppler, a quieter band, 40 MHz
   without crowding.
4. **Angle.** Two receivers on one crystal, as in Espressif's two-chip C5
   reference design, form a coherent interferometer: the original 38 cm
   baseline idea, with phase that means something.
5. **Range.** Hop the pair across many channels and exchange packets in both
   directions on each. Multiplying forward and reverse estimates cancels the
   per-packet phase offsets, and the channels stitch into a synthetic bandwidth
   of hundreds of MHz at 5 GHz, enough to resolve paths inside a room. This is
   a published technique on other WiFi hardware. It is untested here, and it is
   the reason roles are symmetric and the channel is a runtime setting.
6. **Illuminators of opportunity.** Every stationary transmitter that ambient
   logging finds is another bistatic baseline at no cost in airtime. This is
   the original passive-radar idea. Its limits are an uncontrolled and uneven
   pulse rate, unknown transmitter positions, and frames whose transmit
   beamforming changes from one to the next.
7. **XM125** as independent range truth, if the owner allows 60 GHz emission.
8. **The picture.** The original goal, attempted once Stage B shows the radio
   carries position at all.
9. **Telling materials apart without labels.** *Added 2026-12-20 at the
   owner's instruction. Speculation: nothing in this item is tested.* The aim:
   without being told what anything is, find that a plaster wall, a wooden
   desk, a wire metal shelf and the air between them are different things;
   then place those classes in a 3D map of the room; then show the map as
   something to look at. Polarimetric SAR has classified terrain this way,
   without labels, for decades.

   The obstacle is that a return depends on range, incidence angle and shape
   before it depends on material. Plasterboard and dry wood reflect about 6 %
   and 3 % of the power at normal incidence (relative permittivity near 2.7
   and 2.0; figures recalled, not looked up for this note). That is 3 dB
   apart, which a small tilt exceeds. So the work splits into what and where,
   in that order:

   - *What, with geometry removed.* Sender and receiver fixed about a metre
     apart. Slabs are placed in the path in random order (nothing,
     plasterboard, a wood board, a metal sheet, a shelf panel), each about
     twenty times, in both bands, and again with a board turned 90° for the
     other polarization. The estimates are clustered blind. Two things count
     as different only if they lie further apart than the same thing measured
     twice. This needs a sender and one receiver, so it can follow step 2. A
     network analyser can try it sooner, below WiFi frequencies. Expected, not
     shown: metal, mesh and air separate easily; plaster and wood separate
     only on several features together (both bands, both polarizations,
     transmission loss); and what separates is a structure (a thin slab over a
     cavity, a thick lossy slab with a grain) more than a pure material.
   - *Where.* A depth camera supplies the geometry and the radio features are
     hung on its surfaces. Known range and incidence angle for each patch are
     what allow a return to be corrected to a reflectivity. Radio alone would
     need items 4 and 5 or a synthetic aperture (the owner's 3D printer gantry
     could carry a board), and by a rough estimate would give voxels of 10 to
     25 cm at 5 GHz.
   - *Something to look at.* First, false colours by cluster laid over the
     camera's picture. Then the same colours on the depth camera's point
     cloud.

   What the radio adds to a camera: painted plaster and painted wood look the
   same to light, and the radio responds to the bulk and to what is behind it.
   The item rests on things version 1 already has: gains logged beside every
   estimate, a gain mode that can be frozen, and band and channel as runtime
   settings. The owner's mineral collection is a separate project and is not
   part of this.
