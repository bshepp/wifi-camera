"""Raw serial log -> numpy arrays. A separate, re-runnable step: nothing here writes the raw log.

Arrival time of a record is the host monotonic time of the read that delivered its last
byte. Record types with no array here (ACK, CMD, unknown codes) are counted in
``frame.records`` and ``record_bytes`` and otherwise ignored.

``damage`` lists every maximal run of stream bytes that produced no usable record: bytes
the framer skipped (garbage, a record whose CRC or header failed, a cut-off tail) and
records that passed their CRC but whose payload would not unpack (those also count in
``unpack_failures``, not in ``frame.crc_failures``). Every byte of the stream is either in
a usable record or in ``damage``: ``record_bytes + damage[:, 1].sum() == len(stream)``.
"""
import json
import struct
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from csi_rig.protocol import (CSI_FMT, FrameReader, FrameStats, Hello, LogLine, ProtocolError,
                              STATUS_FMT, T_CSI, T_HELLO, T_LOG, T_PATTERN, T_SETTINGS,
                              T_STATUS, PatternRecord, Status, CsiRecord, _text_in)
from csi_rig.rawlog import arrival_of, read_raw
from csi_rig.testpattern import pattern_bytes

FORMAT_VERSION = 2                  # of the file save_decoded writes
_CHUNK = 1 << 20
_EXTRA = [("arrival_mono_ns", "<u8"), ("raw_offset", "<u8")]

# Field order and widths follow CSI_FMT / STATUS_FMT. src_id is raw bytes, not an "S8"
# field, because numpy strips trailing NULs from S fields and a MAC src_id ends in two.
_CSI_WIRE = [("src_class", "u1"), ("flags", "u1"), ("src_id", "u1", (8,)),
             ("rx_timestamp_us", "<u4"), ("cb_time_us", "<u8"), ("rssi", "i1"),
             ("noise_floor", "i1"), ("channel", "u1"), ("second", "u1"), ("rate", "u1"),
             ("bb_format", "u1"), ("sig_len", "<u2"), ("agc_gain", "<i2"), ("fft_gain", "<i2"),
             ("comp_gain", "<f4"), ("tx_seq", "<u4"), ("tx_boot_id", "<u4"),
             ("tx_time_us", "<u8"), ("csi_len", "<u2")]
_STATUS_WIRE = [("device_time_us", "<u8"), ("uptime_s", "<u4"), ("frames_heard", "<u4"),
                ("frames_accepted", "<u4"), ("records_sent", "<u4"), ("dropped_rig", "<u4"),
                ("dropped_ambient", "<u4"), ("queue_high_water", "<u2"), ("free_heap", "<u4"),
                ("temp_c_x100", "<i2"), ("pattern_sent", "<u4")]
_PATTERN_WIRE = [("counter", "<u4"), ("device_time_us", "<u8"), ("data_len", "<u2"),
                 ("data_ok", "?")]

CSI_META_DTYPE = np.dtype(_CSI_WIRE + _EXTRA)
STATUS_DTYPE = np.dtype(_STATUS_WIRE + _EXTRA)
PATTERN_DTYPE = np.dtype(_PATTERN_WIRE + _EXTRA)

_CSI_HEAD = struct.calcsize(CSI_FMT)
_STATUS_SIZE = struct.calcsize(STATUS_FMT)
_CSI_HEAD_DTYPE = np.dtype(_CSI_WIRE)
_STATUS_WIRE_DTYPE = np.dtype(_STATUS_WIRE)
assert _CSI_HEAD_DTYPE.itemsize == _CSI_HEAD and _STATUS_WIRE_DTYPE.itemsize == _STATUS_SIZE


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
    record_bytes: int                  # total bytes of usable records (those not in damage)
    damage: np.ndarray                 # int64 (n, 2): [offset, n_bytes] of each run with no usable record
    unpack_failures: int               # records that passed their CRC but would not unpack


def _table(dtype: np.dtype, wire: np.dtype, heads: list, offsets: list, arrivals: list) -> np.ndarray:
    out = np.zeros(len(heads), dtype=dtype)
    if heads:
        src = np.frombuffer(b"".join(heads), dtype=wire)
        for name in wire.names:
            out[name] = src[name]
    out["raw_offset"] = offsets
    out["arrival_mono_ns"] = arrivals
    return out


def _csi_matrix(rows: list) -> np.ndarray:
    width = max(map(len, rows), default=0)
    if all(len(r) == width for r in rows):
        return np.frombuffer(b"".join(rows), dtype=np.int8).reshape(len(rows), width).copy()
    out = np.zeros((len(rows), width), dtype=np.int8)
    for i, r in enumerate(rows):
        out[i, :len(r)] = np.frombuffer(r, dtype=np.int8)
    return out


def _damage_runs(usable: list, total: int) -> np.ndarray:
    """[offset, n_bytes] of every maximal run of the stream outside the usable records."""
    runs, at = [], 0
    for rec in usable:                  # stream order, non-overlapping
        if rec.offset > at:
            runs.append((at, rec.offset - at))
        at = rec.end
    if total > at:
        runs.append((at, total - at))
    return np.array(runs, dtype=np.int64).reshape(-1, 2)


def decode_stream(raw, index: np.ndarray | None = None) -> Decoded:
    """Decode a raw byte stream (bytes or uint8 array) into arrays."""
    view = np.frombuffer(raw, dtype=np.uint8) if isinstance(raw, (bytes, bytearray, memoryview)) else raw
    reader = FrameReader()
    records = []
    for i in range(0, len(view), _CHUNK):
        records += reader.feed(view[i:i + _CHUNK].tobytes())
    before_finish = reader.stats.bytes_skipped
    records += reader.finish()
    stats = reader.stats

    if index is not None and len(index) and records:
        ends = np.array([r.end - 1 for r in records], dtype=np.int64)
        arrivals = index["mono_ns"][np.maximum(arrival_of(index, ends), 0)].tolist()
    else:
        arrivals = [0] * len(records)

    usable = []                         # records that produced a result or are of a type we only count
    csi_heads, csi_bodies, csi_off, csi_arr = [], [], [], []
    st_heads, st_off, st_arr = [], [], []
    pat_rows, pat_off, pat_arr = [], [], []
    hellos, settings, logs = [], [], []
    unpack_failures = 0
    for rec, arrival in zip(records, arrivals):
        p = rec.payload
        try:
            if rec.rtype == T_CSI:
                CsiRecord.unpack(p)         # validates length and csi_len
                csi_heads.append(p[:_CSI_HEAD]); csi_bodies.append(p[_CSI_HEAD:])
                csi_off.append(rec.offset); csi_arr.append(arrival)
            elif rec.rtype == T_STATUS:
                Status.unpack(p)
                st_heads.append(p); st_off.append(rec.offset); st_arr.append(arrival)
            elif rec.rtype == T_PATTERN:
                pr = PatternRecord.unpack(p)
                ok = pr.data == pattern_bytes(pr.counter, len(pr.data))
                pat_rows.append((pr.counter, pr.device_time_us, len(pr.data), ok, arrival, rec.offset))
            elif rec.rtype == T_HELLO:
                hellos.append((rec.offset, Hello.unpack(p)))
            elif rec.rtype == T_SETTINGS:
                settings.append((rec.offset, _text_in(p)))
            elif rec.rtype == T_LOG:
                line = LogLine.unpack(p)
                logs.append((rec.offset, line.level, line.text))
        except ProtocolError:
            unpack_failures += 1
            continue
        usable.append(rec)

    pattern = np.array(pat_rows, dtype=PATTERN_DTYPE) if pat_rows else np.zeros(0, dtype=PATTERN_DTYPE)
    return Decoded(
        csi_meta=_table(CSI_META_DTYPE, _CSI_HEAD_DTYPE, csi_heads, csi_off, csi_arr),
        csi=_csi_matrix(csi_bodies),
        status=_table(STATUS_DTYPE, _STATUS_WIRE_DTYPE, st_heads, st_off, st_arr),
        pattern=pattern, hellos=hellos, settings=settings, logs=logs, frame=stats,
        tail_bytes_skipped=stats.bytes_skipped - before_finish,
        record_bytes=sum(r.end - r.offset for r in usable),
        damage=_damage_runs(usable, len(view)), unpack_failures=unpack_failures)


def decode_file(stem: Path) -> Decoded:
    raw, index = read_raw(stem)
    try:
        return decode_stream(raw, index)
    finally:
        del raw         # drop the memmap so the file is not left locked on Windows


def csi_complex(row: np.ndarray, csi_len: int) -> np.ndarray:
    """complex64 subcarriers from one CSI row: real = bytes[1::2], imag = bytes[0::2]."""
    if csi_len % 2 or csi_len > len(row):
        raise ValueError(f"csi_len {csi_len} must be even and at most the row length {len(row)}")
    b = np.asarray(row[:csi_len], dtype=np.float32)
    return (b[1::2] + 1j * b[0::2]).astype(np.complex64)


def save_decoded(d: Decoded, path: Path) -> None:
    extras = {
        "hellos": [(o, {**asdict(h), "mac": h.mac.hex()}) for o, h in d.hellos],
        "settings": d.settings, "logs": d.logs, "frame": asdict(d.frame)}
    np.savez_compressed(
        path, csi_meta=d.csi_meta, csi=d.csi, status=d.status, pattern=d.pattern, damage=d.damage,
        format_version=np.array(FORMAT_VERSION),
        counts=np.array([d.tail_bytes_skipped, d.record_bytes, d.unpack_failures], dtype=np.int64),
        extras=np.array(json.dumps(extras)))


def load_decoded(path: Path) -> Decoded:
    with np.load(path, allow_pickle=False) as z:
        found = int(z["format_version"]) if "format_version" in z.files else None
        if found != FORMAT_VERSION:
            seen = "no format version" if found is None else f"version {found}"
            raise ValueError(f"{path} has {seen}; this code reads version {FORMAT_VERSION}")
        extras = json.loads(str(z["extras"]))
        tail, record_bytes, unpack_failures = (int(x) for x in z["counts"])
        return Decoded(
            csi_meta=z["csi_meta"], csi=z["csi"], status=z["status"], pattern=z["pattern"],
            hellos=[(o, Hello(**{**h, "mac": bytes.fromhex(h["mac"])})) for o, h in extras["hellos"]],
            settings=[(o, t) for o, t in extras["settings"]],
            logs=[(o, lv, t) for o, lv, t in extras["logs"]],
            frame=FrameStats(**extras["frame"]),
            tail_bytes_skipped=tail, record_bytes=record_bytes,
            damage=z["damage"], unpack_failures=unpack_failures)
