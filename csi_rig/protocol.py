"""Wire protocol between the ESP32 boards and the host (version 1).

This module is the single source of truth for the format. All integers are
little-endian. A record on the wire is:

    sync C5 1D | type u8 | version u8 (=1) | length u16 | payload | crc32 u32

The CRC is zlib CRC-32 over type, version, length and payload.

Text fields are ASCII. On pack, non-ASCII text or text that does not fit
raises ProtocolError. On unpack, bytes outside ASCII never raise: they are
decoded as U+FFFD (errors="replace"), so a corrupted but CRC-valid text cannot
crash a decoder. Fixed-width text fields (Hello.build, Hello.idf_version) also
have trailing NUL padding stripped.
"""

import struct
import zlib
from dataclasses import dataclass
from typing import Self

SYNC = b"\xC5\x1D"
PROTOCOL_VERSION = 1
MAX_PAYLOAD = 1024
CHIP_ESP32C5 = 23                   # CHIP_ESP32C5 in ESP-IDF v6.1.1, esp_chip_info.h
T_HELLO, T_STATUS, T_SETTINGS, T_LOG, T_ACK, T_CMD, T_CSI, T_PATTERN = 1, 2, 3, 4, 5, 6, 0x10, 0x20

HELLO_FMT = "<6sBBHBBI8s16sI"
STATUS_FMT = "<QIIIIIIHIhI"
# STATUS queue_high_water (the H): peak bytes of record data (headers and CRCs included) that have waited in
# the board's out ring at one time since boot, saturating at 65535.
CSI_FMT = "<BB8sIQbbBBBBHhhfIIQH"
PATTERN_FMT = "<IQ"
_ACK_FMT = "<HB"
_CMD_FMT = "<H"
_LOG_FMT = "<B"

_HEADER = struct.Struct("<2sBBH")
_HEADER_LEN = _HEADER.size          # 6
_CRC_LEN = 4

FRAME_OVERHEAD = 10                 # sync 2, type 1, version 1, length 2, CRC 4
PATTERN_RECORD_OVERHEAD = FRAME_OVERHEAD + struct.calcsize(PATTERN_FMT)     # 22
CSI_RECORD_OVERHEAD = FRAME_OVERHEAD + struct.calcsize(CSI_FMT)             # 66


class ProtocolError(ValueError):
    pass


def crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def encode_record(rtype: int, payload: bytes) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError(f"payload of {len(payload)} bytes exceeds {MAX_PAYLOAD}")
    body = struct.pack("<BBH", rtype, PROTOCOL_VERSION, len(payload)) + payload
    return SYNC + body + struct.pack("<I", crc32(body))


@dataclass(frozen=True)
class Record:
    rtype: int
    payload: bytes
    offset: int     # absolute stream offset of the first sync byte
    end: int        # absolute stream offset one past the CRC


@dataclass
class FrameStats:
    records: int = 0
    crc_failures: int = 0
    bytes_skipped: int = 0


class FrameReader:
    """Incremental record extractor that resynchronises after garbage or corruption.

    A rejected candidate (bad version, bad length, bad CRC) costs exactly one
    byte, so a real record starting inside it is still found. Results do not
    depend on how the stream is split across feed() calls.
    """

    def __init__(self, start_offset: int = 0):
        self._buf = bytearray()
        self._base = start_offset       # absolute offset of _buf[0]
        self.stats = FrameStats()

    @property
    def pending(self) -> int:
        return len(self._buf)

    def feed(self, data: bytes) -> list[Record]:
        self._buf += data
        return self._drain(final=False)

    def finish(self) -> list[Record]:
        """End of stream: nothing more will arrive, so give up on candidates that cannot complete."""
        return self._drain(final=True)

    def _drain(self, final: bool) -> list[Record]:
        buf, pos, out = self._buf, 0, []
        while pos < len(buf):
            i = buf.find(SYNC, pos)
            if i < 0:
                # a lone trailing C5 may be the start of a sync, unless nothing more is coming
                keep = 1 if (not final and buf[-1] == SYNC[0]) else 0
                self.stats.bytes_skipped += len(buf) - pos - keep
                pos = len(buf) - keep
                break
            self.stats.bytes_skipped += i - pos
            pos = i
            if len(buf) - pos < _HEADER_LEN:
                incomplete = True
            else:
                _, rtype, version, length = _HEADER.unpack_from(buf, pos)
                if version != PROTOCOL_VERSION or length > MAX_PAYLOAD:
                    self.stats.bytes_skipped += 1
                    pos += 1
                    continue
                total = _HEADER_LEN + length + _CRC_LEN
                incomplete = len(buf) - pos < total
            if incomplete:
                if not final:
                    break
                self.stats.bytes_skipped += 1       # cannot complete: give up on this one byte
                pos += 1
                continue
            (want,) = struct.unpack_from("<I", buf, pos + total - _CRC_LEN)
            if crc32(bytes(buf[pos + 2:pos + total - _CRC_LEN])) != want:
                self.stats.crc_failures += 1
                self.stats.bytes_skipped += 1
                pos += 1
                continue
            start = self._base + pos
            out.append(Record(rtype, bytes(buf[pos + _HEADER_LEN:pos + total - _CRC_LEN]),
                              start, start + total))
            self.stats.records += 1
            pos += total
        del buf[:pos]
        self._base += pos
        return out


def _need(payload: bytes, size: int, name: str, exact: bool = False):
    if len(payload) < size or (exact and len(payload) != size):
        want = f"{size}" if exact else f"at least {size}"
        raise ProtocolError(f"{name} payload is {len(payload)} bytes, expected {want}")


def _text_out(text: str, name: str, width: int | None = None) -> bytes:
    try:
        raw = text.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ProtocolError(f"{name} is not ASCII") from exc
    if width is not None and len(raw) > width:
        raise ProtocolError(f"{name} longer than {width} bytes")
    return raw.ljust(width, b"\0") if width is not None else raw


def _text_in(raw: bytes, padded: bool = False) -> str:
    return (raw.rstrip(b"\0") if padded else raw).decode("ascii", errors="replace")


@dataclass(frozen=True)
class Hello:
    mac: bytes
    proto_version: int
    chip_model: int
    chip_rev: int
    flash_mb: int
    psram_mb: int
    fw_version: int
    build: str
    idf_version: str
    boot_id: int

    def pack(self) -> bytes:
        if len(self.mac) != 6:
            raise ProtocolError(f"mac is {len(self.mac)} bytes, expected 6")
        return struct.pack(HELLO_FMT, self.mac, self.proto_version, self.chip_model, self.chip_rev,
                           self.flash_mb, self.psram_mb, self.fw_version,
                           _text_out(self.build, "build", 8),
                           _text_out(self.idf_version, "idf_version", 16), self.boot_id)

    @classmethod
    def unpack(cls, payload: bytes) -> Self:
        _need(payload, struct.calcsize(HELLO_FMT), "HELLO", exact=True)
        f = struct.unpack(HELLO_FMT, payload)
        return cls(f[0], f[1], f[2], f[3], f[4], f[5], f[6], _text_in(f[7], padded=True), _text_in(f[8], padded=True), f[9])


@dataclass(frozen=True)
class Status:
    device_time_us: int
    uptime_s: int
    frames_heard: int
    frames_accepted: int
    records_sent: int
    dropped_rig: int
    dropped_ambient: int
    queue_high_water: int
    free_heap: int
    temp_c_x100: int
    pattern_sent: int

    def pack(self) -> bytes:
        return struct.pack(STATUS_FMT, self.device_time_us, self.uptime_s, self.frames_heard,
                           self.frames_accepted, self.records_sent, self.dropped_rig,
                           self.dropped_ambient, self.queue_high_water, self.free_heap,
                           self.temp_c_x100, self.pattern_sent)

    @classmethod
    def unpack(cls, payload: bytes) -> Self:
        _need(payload, struct.calcsize(STATUS_FMT), "STATUS", exact=True)
        return cls(*struct.unpack(STATUS_FMT, payload))


@dataclass(frozen=True)
class CsiRecord:
    src_class: int
    flags: int
    src_id: bytes
    rx_timestamp_us: int
    cb_time_us: int
    rssi: int
    noise_floor: int
    channel: int
    second: int
    rate: int
    bb_format: int
    sig_len: int
    agc_gain: int
    fft_gain: int
    comp_gain: float
    tx_seq: int
    tx_boot_id: int
    tx_time_us: int
    csi_len: int
    csi: bytes

    def pack(self) -> bytes:
        if self.csi_len != len(self.csi):
            raise ProtocolError(f"csi_len {self.csi_len} does not match {len(self.csi)} csi bytes")
        if len(self.src_id) != 8:
            raise ProtocolError(f"src_id is {len(self.src_id)} bytes, expected 8")
        return struct.pack(CSI_FMT, self.src_class, self.flags, self.src_id, self.rx_timestamp_us,
                           self.cb_time_us, self.rssi, self.noise_floor, self.channel, self.second,
                           self.rate, self.bb_format, self.sig_len, self.agc_gain, self.fft_gain,
                           self.comp_gain, self.tx_seq, self.tx_boot_id, self.tx_time_us,
                           self.csi_len) + self.csi

    @classmethod
    def unpack(cls, payload: bytes) -> Self:
        head = struct.calcsize(CSI_FMT)
        _need(payload, head, "CSI")
        fields = struct.unpack_from(CSI_FMT, payload)
        csi = payload[head:]
        if fields[-1] != len(csi):
            raise ProtocolError(f"CSI csi_len {fields[-1]} but {len(csi)} bytes follow")
        return cls(*fields, csi)


@dataclass(frozen=True)
class PatternRecord:
    counter: int
    device_time_us: int
    data: bytes

    def pack(self) -> bytes:
        return struct.pack(PATTERN_FMT, self.counter, self.device_time_us) + self.data

    @classmethod
    def unpack(cls, payload: bytes) -> Self:
        head = struct.calcsize(PATTERN_FMT)
        _need(payload, head, "PATTERN")
        counter, device_time_us = struct.unpack_from(PATTERN_FMT, payload)
        return cls(counter, device_time_us, payload[head:])


@dataclass(frozen=True)
class Ack:
    cmd_seq: int
    status: int
    text: str

    def pack(self) -> bytes:
        return struct.pack(_ACK_FMT, self.cmd_seq, self.status) + _text_out(self.text, "text")

    @classmethod
    def unpack(cls, payload: bytes) -> Self:
        head = struct.calcsize(_ACK_FMT)
        _need(payload, head, "ACK")
        cmd_seq, status = struct.unpack_from(_ACK_FMT, payload)
        return cls(cmd_seq, status, _text_in(payload[head:]))


@dataclass(frozen=True)
class Cmd:
    cmd_seq: int
    line: str

    def pack(self) -> bytes:
        return struct.pack(_CMD_FMT, self.cmd_seq) + _text_out(self.line, "line")

    @classmethod
    def unpack(cls, payload: bytes) -> Self:
        head = struct.calcsize(_CMD_FMT)
        _need(payload, head, "CMD")
        (cmd_seq,) = struct.unpack_from(_CMD_FMT, payload)
        return cls(cmd_seq, _text_in(payload[head:]))


@dataclass(frozen=True)
class LogLine:
    level: int
    text: str

    def pack(self) -> bytes:
        return struct.pack(_LOG_FMT, self.level) + _text_out(self.text, "text")

    @classmethod
    def unpack(cls, payload: bytes) -> Self:
        _need(payload, 1, "LOG")
        return cls(payload[0], _text_in(payload[1:]))
