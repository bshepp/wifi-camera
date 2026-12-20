"""Device-to-host clock fit.

Host arrival time is board time plus a delay that never drops below some
minimum, so a line through the lower edge of (arrival - board time) gives the
offset and drift between the two clocks.

Boots come from ``csi_rig.boots.board_boots(d).slices(...)``, and ``unwrap_u32`` is applied
WITHIN one boot, never across a reboot: a reboot from a 32-bit clock above 2**31 falls by more
than 2**31 and looks exactly like a wrap. Fit each boot on its own.
"""
from dataclasses import dataclass

import numpy as np

_WRAP = 2**32
_MAD_TO_SIGMA = 1.4826
_MIN_WINDOWS = 3
_QUANTUM_NS = 1000.0        # device time has 1 us resolution: residuals below this are quantisation


class ClockFitError(ValueError):
    pass


def unwrap_u32(values: np.ndarray) -> np.ndarray:
    """Add 2**32 after each fall of more than 2**31; returns uint64."""
    v = np.asarray(values).astype(np.int64)
    falls = (np.diff(v) < -(_WRAP // 2)).astype(np.int64)
    wraps = np.concatenate(([0], np.cumsum(falls)))
    return (v + wraps * _WRAP).astype(np.uint64)


@dataclass
class ClockFit:
    a_ns: float
    b_ns_per_us: float
    t0_us: int
    n_points: int
    envelope_mad_ns: float      # how straight the lower envelope is; NOT the accuracy of the mapping
                                # (comparing two receivers is)

    @property
    def drift_ppm(self) -> float:
        """Positive means the board clock runs fast."""
        return (1000.0 / self.b_ns_per_us - 1.0) * 1e6

    def to_host_ns(self, device_us: np.ndarray) -> np.ndarray:
        rel = np.asarray(device_us).astype(np.int64) - np.int64(self.t0_us)
        return self.a_ns + self.b_ns_per_us * rel.astype(np.float64)


def _line(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    slope, intercept = np.polyfit(x, y, 1)
    return float(slope), float(intercept)


def fit_clock(device_us: np.ndarray, arrival_ns: np.ndarray, window_s: float = 2.0) -> ClockFit:
    dev = np.asarray(device_us).astype(np.int64)
    arr = np.asarray(arrival_ns).astype(np.int64)
    if len(dev) == 0 or len(dev) != len(arr):
        raise ClockFitError(f"need equal, non-empty inputs, got {len(dev)} device times and {len(arr)} arrivals")
    t0_us = int(dev[0])
    arr_ref = int(arr[0])
    rel_us = dev - t0_us
    # Integer-exact d relative to the first arrival; the large offset is added back at the end.
    d = ((arr - arr_ref) - 1000 * rel_us).astype(np.float64)

    window = rel_us // int(round(window_s * 1e6))
    order = np.lexsort((d, window))
    first_in_window = np.concatenate(([True], window[order][1:] != window[order][:-1]))
    keep = order[first_in_window]
    if len(keep) < _MIN_WINDOWS:
        raise ClockFitError(f"need data in at least {_MIN_WINDOWS} windows of {window_s} s, got {len(keep)}")

    x = rel_us[keep].astype(np.float64)
    y = d[keep]
    slope, intercept = _line(x, y)
    resid = y - (intercept + slope * x)
    cut = np.median(resid) + max(3 * _MAD_TO_SIGMA * np.median(np.abs(resid - np.median(resid))), _QUANTUM_NS)
    good = resid <= cut
    if good.sum() < 2:
        raise ClockFitError("too few points left after outlier rejection")
    slope, intercept = _line(x[good], y[good])
    resid = y[good] - (intercept + slope * x[good])
    mad = float(np.median(np.abs(resid - np.median(resid))))
    return ClockFit(a_ns=arr_ref + intercept, b_ns_per_us=1000.0 + slope, t0_us=t0_us,
                    n_points=int(good.sum()), envelope_mad_ns=mad)
