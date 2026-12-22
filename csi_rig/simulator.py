"""Simulated receiver: the byte stream a real board would produce, with faults injected at known places.

simulate() returns the chunks as a host would read them from the serial port plus the exact ground
truth, so the decoder, loss accounting and clock fit can be tested against it. Everything is
deterministic from SimConfig.seed: one numpy generator, drawn in a fixed order (new draws are
added after the existing ones, so earlier seeds keep their over-the-air losses).

The stream begins as a real capture does: a HELLO (the reply to ``hello``), then a STATUS at host
time 0 (the reply to ``status``), then the records, with a STATUS every second to ``duration_s``.

What this simulator still cannot produce, so nobody reads a passing gate as covering it:
  * duplicated records and reordered records (the sender sequence is always strictly increasing);
  * bytes that vanish without trace, e.g. a whole record lost between the board's write and the
    host's read (every destroyed record leaves damage in the stream for the accounting to see);
  * drops in the last second before a board reboot (a real board cannot report those either:
    its last STATUS before the reboot precedes them);
  * rig records of mixed lengths, and damage other than corrupted records and garbage;
  * CSI traffic from other transmitters (named devices, ambient): every record is from the rig sender;
  * ``status_flips`` never hits the first or last STATUS of a boot, so the gate never loses the
    STATUS that brackets a gap at the start or end of a boot.
"""

from dataclasses import dataclass

import numpy as np

from .protocol import (SYNC, T_CSI, T_HELLO, T_LOG, T_PATTERN, T_STATUS, CsiRecord, Hello, PatternRecord,
                       Status, encode_record)
from .testpattern import pattern_bytes

SENDER_BOOT_IDS = (0x11110001, 0x11110002)
SENDER_SRC_ID = bytes.fromhex("1a0000000000") + b"\0\0"
EDGE = 10                       # first and last packets of each sender boot never take a fault
CHUNK_S = 0.010                 # one simulated read per 10 ms of host time
STALL_S = 0.050
WALL_EPOCH = 1_700_000_000.0
BOARD_MAC = bytes.fromhex("246f28000001")
FALSE_START_CLAIMED = 6 + 1000 + 4      # bytes a record with the claimed 1000-byte payload needs
FALSE_START = SYNC + bytes([T_LOG, 1, 0xE8, 0x03]) + bytes(20)    # claims a 1000-byte payload

LOGGED, OVER_AIR, SERIAL_DROP, CORRUPTED = range(4)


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
    initial_dropped_rig: int = 0           # drops the board had counted before the log began (board boot 0)
    hello_on_request_at_s: tuple = ()      # host times of extra HELLOs carrying the current boot_id
    status_flips: int = 0                  # STATUS records (never a boot's first or last) with one bit flipped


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

    @property
    def data(self) -> bytes:
        return b"".join(c[0] for c in self.chunks)


def simulate(cfg: SimConfig) -> SimResult:
    if cfg.kind not in ("csi", "pattern"):
        raise ValueError(f"unknown kind {cfg.kind!r}: expected 'csi' or 'pattern'")
    rng = np.random.default_rng(cfg.seed)
    pattern = cfg.kind == "pattern"
    n = round(cfg.duration_s * cfg.rate_hz)
    k = np.arange(n)
    emit_t = k / cfg.rate_hz

    # sender boots: packet k belongs to boot 0, or to boot 1 from sender_reboot_at
    reboot_k = None if pattern or cfg.sender_reboot_at is None else cfg.sender_reboot_at
    s_boot = np.zeros(n, dtype=int) if reboot_k is None else (k >= reboot_k).astype(int)
    boot_start = np.where(s_boot == 1, reboot_k or 0, 0)
    boot_len = np.where(s_boot == 1, n - (reboot_k or 0), n if reboot_k is None else reboot_k)
    tx_seq = k - boot_start
    eligible = (tx_seq >= EDGE) & (tx_seq < boot_len - EDGE)

    # faults, in a fixed draw order
    air_draw = rng.random(n)
    jitter = rng.exponential(cfg.latency_jitter_s, n)
    fate = np.full(n, LOGGED)
    if not pattern:
        fate[eligible & (air_draw < cfg.over_air_loss)] = OVER_AIR
    for first, count in cfg.serial_drop_runs:
        fate[np.flatnonzero(eligible & (fate == LOGGED) & (k >= first))[:count]] = SERIAL_DROP
    flipped = rng.choice(np.flatnonzero(eligible & (fate == LOGGED)), size=cfg.bit_flips, replace=False)
    flip_draw = rng.integers(0, 1 << 30, size=(cfg.bit_flips, 2))
    fate[flipped] = CORRUPTED
    flip_at = {int(i): (int(a), int(b)) for i, (a, b) in zip(flipped, flip_draw)}

    # host arrival times
    arrival = emit_t + cfg.latency_min_s + jitter
    if cfg.stall_every_s > 0:
        for j in range(1, int(cfg.duration_s / cfg.stall_every_s) + 2):
            start = j * cfg.stall_every_s
            arrival[(arrival >= start) & (arrival < start + STALL_S)] = start + STALL_S
    arrival = np.maximum.accumulate(arrival)

    # board clock
    reboot_t = cfg.board_reboot_at_s
    drift = 1.0 + cfg.drift_ppm * 1e-6
    offset_s = cfg.boot_offset_s
    if cfg.u32_wrap:
        offset_s = 2**32 / 1e6 - cfg.duration_s / 3 * drift

    def booted(t):                      # board boot index at host time t
        return (np.asarray(t) >= reboot_t).astype(int) if reboot_t is not None else np.zeros(np.shape(t), dtype=int)

    def clock_us(t):
        t = np.asarray(t, dtype=float)
        since = np.where(booted(t) == 1, t - (reboot_t or 0.0), t + offset_s / drift)
        return np.rint(since * drift * 1e6).astype(np.int64)

    device_us = clock_us(emit_t)

    # records
    def hello(boot):
        return encode_record(T_HELLO, Hello(BOARD_MAC, 1, 1, 301, 4, 2, 1, "sim", "v6.1.1", 0xB0070001 + boot).pack())

    delivered_cum = np.concatenate(([0], np.cumsum((fate == LOGGED) | (fate == CORRUPTED))))
    dropped_cum = np.concatenate(([0], np.cumsum(fate == SERIAL_DROP)))

    def status(s):
        b = int(booted(s))
        lo = int(np.searchsorted(emit_t, reboot_t if b else 0.0, "left"))
        hi = int(np.searchsorted(emit_t, s, "left"))
        sent, dropped = int(delivered_cum[hi] - delivered_cum[lo]), int(dropped_cum[hi] - dropped_cum[lo])
        device = int(clock_us(s))
        heard = sent + dropped
        reported = dropped + (cfg.initial_dropped_rig if b == 0 else 0)
        return encode_record(T_STATUS, Status(device, device // 1_000_000, heard, heard, sent, reported, 0, 10,
                                       200_000, 4500, heard if pattern else 0).pack())

    bad_content = set(cfg.bad_content_at)

    def packet(i):
        seq, dev = int(tx_seq[i]), int(device_us[i])
        if pattern:
            data = bytearray(pattern_bytes(int(i), cfg.data_len))
            if i in bad_content and data:
                data[0] ^= 0xFF
            rec = encode_record(T_PATTERN, PatternRecord(int(i), dev, bytes(data)).pack())
        else:
            csi = CsiRecord(0, 2, SENDER_SRC_ID, dev % 2**32, dev + 40, -50, -95, 6, 0, 0, 1, 100, 30, 10,
                            1.0, seq, SENDER_BOOT_IDS[s_boot[i]], round(float(emit_t[i] - boot_start[i] / cfg.rate_hz) * 1e6),
                            cfg.data_len, pattern_bytes(seq, cfg.data_len))
            rec = encode_record(T_CSI, csi.pack())
        if i in flip_at:
            where, bit = flip_at[i]
            buf = bytearray(rec)
            buf[where % len(buf)] ^= 1 << (bit % 8)
            rec = bytes(buf)
        return rec

    # merge packets, STATUS (one at host time 0 and one per simulated second) and HELLOs into stream order
    stream: list[list] = []             # [arrival, record bytes, packet index or -1]

    def push(at, rec, pkt):
        stream.append([max(at, stream[-1][0]) if stream else at, rec, pkt])

    status_times = [float(s) for s in range(0, int(cfg.duration_s) + 1)]
    status_slot: dict[int, int] = {}    # status number -> index in stream
    # timed items other than packets, in time order: (time, STATUS before HELLO, number)
    timed = sorted([(t, 0, j) for j, t in enumerate(status_times)]
                   + [(float(t), 1, j) for j, t in enumerate(cfg.hello_on_request_at_s)])
    next_timed = 0
    second_hello_done = reboot_t is None

    def flush_status(upto):             # anything from the second boot waits for its HELLO
        nonlocal next_timed
        while next_timed < len(timed) and timed[next_timed][0] <= upto:
            at, what, j = timed[next_timed]
            if not (second_hello_done or not booted(at)):
                break
            if what == 0:
                status_slot[j] = len(stream)
                push(at, status(at), -1)
            else:
                push(at, hello(int(booted(at))), -1)
            next_timed += 1

    push(0.0, hello(0), -1)
    for i in np.flatnonzero((fate == LOGGED) | (fate == CORRUPTED)):
        if not second_hello_done and emit_t[i] >= reboot_t:
            flush_status(reboot_t)
            push(reboot_t, hello(1), -1)
            second_hello_done = True
        flush_status(arrival[i])
        push(arrival[i], packet(i), int(i))
    if not second_hello_done:
        push(reboot_t, hello(1), -1)
        second_hello_done = True
    flush_status(float("inf"))

    # garbage goes between records; a false start sits before the last packet record and can never complete
    prefix = [b""] * len(stream)
    for at in rng.integers(1, max(len(stream), 2), size=cfg.garbage_runs):
        prefix[at] += bytes(rng.integers(0, 256, size=int(rng.integers(1, 65))).astype(np.uint8))
    if cfg.status_flips:
        boot_of = [int(booted(t)) for t in status_times]
        first_of = {b: boot_of.index(b) for b in set(boot_of)}
        last_of = {b: len(boot_of) - 1 - boot_of[::-1].index(b) for b in set(boot_of)}
        eligible = [j for j, b in enumerate(boot_of) if first_of[b] < j < last_of[b]]
        chosen = rng.choice(eligible, size=cfg.status_flips, replace=False)
        for j, (where, bit) in zip(chosen, rng.integers(0, 1 << 30, size=(cfg.status_flips, 2))):
            buf = bytearray(stream[status_slot[int(j)]][1])
            buf[int(where) % len(buf)] ^= 1 << (int(bit) % 8)
            stream[status_slot[int(j)]][1] = bytes(buf)
    if cfg.false_sync_at_end:
        last = max(i for i, item in enumerate(stream) if item[2] >= 0)
        after = len(FALSE_START) + sum(len(prefix[i]) + len(stream[i][1]) for i in range(last + 1, len(stream)))
        after += len(stream[last][1])
        if after >= FALSE_START_CLAIMED:
            raise ValueError(f"false_sync_at_end: {after} bytes follow the false start, so its "
                             f"{FALSE_START_CLAIMED}-byte candidate would complete; use a shorter data_len")
        prefix[last] += FALSE_START

    # lay the stream out, cut the tail, and read off which packets a perfect decoder still finds
    end_of = np.full(n, -1, dtype=np.int64)
    pieces, at = [], 0
    for (_, rec, pkt), pre in zip(stream, prefix):
        pieces.append(pre + rec)
        at += len(pre) + len(rec)
        if pkt >= 0:
            end_of[pkt] = at
    keep_len = at - cfg.truncate_tail_bytes
    kept = (fate == LOGGED) & (end_of <= keep_len)

    in_range = np.zeros(n, dtype=bool)
    sent = 0
    for boot in (0, 1):
        ks = np.flatnonzero(kept & (s_boot == boot))
        if ks.size:
            sent += int(ks[-1] - ks[0] + 1)
            in_range |= (s_boot == boot) & (k >= ks[0]) & (k <= ks[-1])

    def rows(mask):
        idx = np.flatnonzero(mask)
        ids = np.array(SENDER_BOOT_IDS)[s_boot[idx]] if not pattern else np.zeros(idx.size, dtype=int)
        return np.column_stack((ids, tx_seq[idx])).astype(np.int64)

    truth = SimTruth(sent=sent, logged=rows(kept), over_air_lost=rows((fate == OVER_AIR) & in_range),
                     serial_dropped=rows((fate == SERIAL_DROP) & in_range),
                     corrupted=rows((fate == CORRUPTED) & in_range),
                     emit_host_ns=np.rint(np.flatnonzero(kept) / cfg.rate_hz * 1e9).astype(np.int64))

    # one chunk per 10 ms of host time, stamped with the latest arrival in it
    chunks: list[tuple[bytes, int, float]] = []
    bucket, parts, latest = None, [], 0.0
    for (arrive, _, _), piece in zip(stream, pieces):
        b = int(arrive // CHUNK_S)
        if b != bucket and parts:
            chunks.append((b"".join(parts), round(latest * 1e9), 0.0))
            parts = []
        bucket, latest = b, arrive
        parts.append(piece)
    chunks.append((b"".join(parts), round(latest * 1e9), 0.0))

    cut = cfg.truncate_tail_bytes
    while cut and chunks:
        data, mono, wall = chunks.pop()
        if len(data) > cut:
            chunks.append((data[:len(data) - cut], mono, wall))
            break
        cut -= len(data)
    chunks = [(d, m, WALL_EPOCH + m / 1e9) for d, m, _ in chunks]
    return SimResult(chunks, truth, cfg)
