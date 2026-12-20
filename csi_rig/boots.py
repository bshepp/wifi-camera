"""Where a board rebooted: the one place that decides it.

A boot is a stretch of the log between two reboots of the board. The evidence, read in stream
order (``raw_offset``), is every STATUS ``device_time_us``, every CSI ``cb_time_us``, every
PATTERN ``device_time_us`` and every HELLO ``boot_id``. The three times are the board's 64-bit
microsecond clock, which never wraps (the 32-bit ``rx_timestamp_us`` is deliberately not used:
a reboot from above 2**31 looks like a wrap).

1. A board time more than REBOOT_FALL_US below the highest board time seen so far in the
   current boot means the board rebooted: a new boot begins.
2. A HELLO whose boot_id differs from the boot_id already seen in the current boot means the
   board rebooted: a new boot begins at that HELLO.
3. Any other HELLO starts nothing. HELLO is also the reply to the ``hello`` command, so it is
   not a reboot marker by itself. It records the current boot's boot_id.
4. One reboot gives one boundary. If rule 1 fires and, since the last time-bearing record, a
   HELLO arrived that gave the current boot its FIRST boot_id, that HELLO may belong to either
   side, so the new boot begins at it and takes its boot_id. A HELLO that only repeated a
   boot_id the boot had already shown was a reply to ``hello`` in the old boot: it starts
   nothing, the new boot begins at the record whose time fell, and its boot_id is unknown until
   a HELLO shows it. After rule 2 fires the new boot has no highest time yet, so the first small
   board time after it starts nothing.

Known limit: if the very first HELLO a log contains is immediately followed by a reboot whose own
HELLO is lost, with no time-bearing record between, the boundary is placed at that first HELLO and
a later HELLO from the new boot starts a spurious extra boot. A capture that asks for ``hello`` at
its start, as the tools do, has already seen the boot's id and is not exposed to this.
"""
from dataclasses import dataclass

import numpy as np

from csi_rig.decode import Decoded

REBOOT_FALL_US = 1_000_000


@dataclass
class BoardBoots:
    starts: np.ndarray                       # uint64 raw offsets, ascending; starts[0] == 0

    @property
    def count(self) -> int:
        return len(self.starts)

    def index_of(self, raw_offset) -> np.ndarray:
        """Boot number (0-based) of each raw offset."""
        off = np.asarray(raw_offset, dtype=np.uint64)
        return np.searchsorted(self.starts, off, side="right") - 1

    def slices(self, raw_offset) -> list[slice]:
        """For a table in stream order: one contiguous slice per boot that has rows."""
        boot = self.index_of(raw_offset)
        if not len(boot):
            return []
        cuts = np.concatenate(([0], np.flatnonzero(np.diff(boot)) + 1, [len(boot)]))
        return [slice(int(a), int(b)) for a, b in zip(cuts[:-1], cuts[1:])]


def _first_fall(times: np.ndarray, highest: int | None) -> int | None:
    """Index of the first time more than REBOOT_FALL_US below the highest before it, or None."""
    top = np.maximum.accumulate(times)
    if highest is not None:
        top = np.maximum(top, highest)
    ref = np.concatenate(([highest if highest is not None else times[0]], top[:-1]))
    fell = np.flatnonzero(times < ref - REBOOT_FALL_US)
    return int(fell[0]) if len(fell) else None


def board_boots(d: Decoded) -> BoardBoots:
    off = np.concatenate((d.csi_meta["raw_offset"], d.status["raw_offset"], d.pattern["raw_offset"],
                          np.array([o for o, _ in d.hellos], dtype=np.uint64))).astype(np.uint64)
    time = np.concatenate((d.csi_meta["cb_time_us"], d.status["device_time_us"],
                           d.pattern["device_time_us"])).astype(np.int64)
    n_time = len(time)
    hello_ids = [h.boot_id for _, h in d.hellos]
    order = np.argsort(off, kind="stable")
    is_hello = order >= n_time
    sorted_off = off[order]
    sorted_time = np.concatenate((time, np.zeros(len(hello_ids), dtype=np.int64)))[order]

    starts = [0]
    boot_id = None                      # boot_id seen in the current boot
    highest = None                      # highest board time seen in the current boot
    pending = None                      # (offset, boot_id) of the first HELLO since the last time record

    hello_pos = np.flatnonzero(is_hello)
    bounds = np.concatenate(([0], hello_pos, [len(order)]))
    for seg in range(len(bounds) - 1):
        if seg:                         # the HELLO that ends the previous run of time records
            k = int(bounds[seg])
            h_off, h_id = int(sorted_off[k]), hello_ids[int(order[k]) - n_time]
            if boot_id is not None and h_id != boot_id:
                starts.append(h_off)                    # rule 2
                boot_id, highest, pending = h_id, None, None
            else:                                       # rule 3
                if boot_id is None:             # the boot's first boot_id: may belong to either side of a fall
                    boot_id = h_id
                    pending = (h_off, h_id)
        lo, hi = int(bounds[seg]) + (1 if seg else 0), int(bounds[seg + 1])
        t, o = sorted_time[lo:hi], sorted_off[lo:hi]
        pos = 0
        while pos < len(t):
            j = _first_fall(t[pos:], highest)
            if j is None:
                highest = int(t[pos:].max()) if highest is None else max(highest, int(t[pos:].max()))
                pending = None
                break
            j += pos
            if j == 0 and pending is not None:         # rule 4: the reboot's HELLO came first
                starts.append(pending[0])
                boot_id = pending[1]
            else:
                starts.append(int(o[j]))
                boot_id = None
            highest, pending = int(t[j]), None
            pos = j + 1
    return BoardBoots(starts=np.array(starts, dtype=np.uint64))
