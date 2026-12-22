"""Helpers that read a decoded log and its raw file for what is not a record, for the hardware tests and their no-board tests."""
from csi_rig import protocol


def _is_record_prefix(b):
    """True if b is the beginning of a record as far as it goes, and shorter than the whole record."""
    sync, known = protocol.SYNC, (protocol.T_HELLO, protocol.T_STATUS, protocol.T_SETTINGS, protocol.T_LOG,
                                  protocol.T_ACK, protocol.T_CMD, protocol.T_CSI, protocol.T_PATTERN)
    if b[:len(sync)] != sync[:len(b)]:
        return False
    if len(b) > 2 and b[2] not in known:
        return False
    if len(b) > 3 and b[3] != protocol.PROTOCOL_VERSION:
        return False
    if len(b) >= 6:
        length = int.from_bytes(b[4:6], "little")
        if length > protocol.MAX_PAYLOAD or len(b) >= 6 + length + 4:
            return False
    return True


def first_bytes_hex(stem, offset, n):
    raw = stem.with_name(stem.name + ".raw").read_bytes()
    return raw[offset:offset + min(n, 8)].hex()


def split_cut_record(d, stem):
    """(damage runs that are not records, the one excused run or None) of a decoded log.

    Closing the port can cut the record that was arriving. The excuse is exactly this wide: the last run, ending at
    the very end of the raw file, which begins with a valid header, as far as it goes (sync, a known type, protocol version, a
    length within the maximum) and is shorter than the whole record that header declares. Whatever bytes follow
    the header are excused too, because a cut record has no CRC to check them against; so a run of the right
    length that is not really a record, but starts like one, passes. A run that is a whole record's length or
    longer, or that is not at the end of the file, is never excused.
    """
    runs = [(int(o), int(n)) for o, n in d.damage.tolist()]
    if not runs:
        return [], None
    raw = stem.with_name(stem.name + ".raw").read_bytes()
    o, n = runs[-1]
    if o + n == len(raw) and _is_record_prefix(raw[o:o + n]):
        return runs[:-1], (o, n)
    return runs, None


def bytes_that_are_not_records(d, stem):
    """The damage runs of a decoded log except a last record cut by closing the port."""
    return split_cut_record(d, stem)[0]
