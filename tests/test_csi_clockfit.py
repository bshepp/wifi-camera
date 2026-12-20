import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import numpy as np
import pytest

from csi_rig.boots import board_boots
from csi_rig.clockfit import ClockFitError, fit_clock, unwrap_u32
from csi_rig.decode import decode_stream
from csi_rig.simulator import SimConfig, simulate
from tests.csi_helpers import stream_and_index


def _fit(cfg):
    res = simulate(cfg); d = decode_stream(*stream_and_index(res))
    dev = unwrap_u32(d.csi_meta["rx_timestamp_us"])
    return fit_clock(dev, d.csi_meta["arrival_mono_ns"]), dev, res


@pytest.mark.parametrize("ppm", [20.0, -35.0])
def test_recovers_drift_and_offset(ppm):
    fit, dev, res = _fit(SimConfig(duration_s=120, drift_ppm=ppm, stall_every_s=7))
    assert abs(fit.drift_ppm - ppm) < 1.0
    err_ns = fit.to_host_ns(dev) - (res.truth.emit_host_ns + 1_500_000)
    assert np.abs(err_ns).max() < 200_000


def test_two_receivers_agree_on_every_packet():
    a, dev_a, _ = _fit(SimConfig(seed=1, duration_s=120, drift_ppm=20, boot_offset_s=5))
    b, dev_b, _ = _fit(SimConfig(seed=2, duration_s=120, drift_ppm=-12, boot_offset_s=900, latency_jitter_s=0.004))
    diff = a.to_host_ns(dev_a) - b.to_host_ns(dev_b)
    spread = 1.4826 * np.median(np.abs(diff - np.median(diff)))
    assert spread < 200_000 and abs(np.polyfit(np.arange(len(diff)), diff, 1)[0] * len(diff)) < 200_000


def test_unwrap_u32():
    v = np.array([2**32 - 10, 2**32 - 1, 3, 500, 2**31 + 7, 4], dtype=np.uint32)
    assert list(unwrap_u32(v)) == [2**32 - 10, 2**32 - 1, 2**32 + 3, 2**32 + 500, 2**32 + 2**31 + 7, 2**33 + 4]


def test_wrap_then_fit():
    fit, _, _ = _fit(SimConfig(duration_s=120, drift_ppm=20, u32_wrap=True))
    assert abs(fit.drift_ppm - 20) < 1.0


def _fit_each_boot(cfg):
    """Fit and check every boot of a simulated stream on its own; returns the number of boots."""
    res = simulate(cfg); d = decode_stream(*stream_and_index(res))
    boots = board_boots(d)
    slices = boots.slices(d.csi_meta["raw_offset"])
    for sl in slices:
        rx = d.csi_meta["rx_timestamp_us"][sl]
        dev = unwrap_u32(rx)
        fit = fit_clock(dev, d.csi_meta["arrival_mono_ns"][sl])
        err_ns = fit.to_host_ns(dev) - (res.truth.emit_host_ns[sl] + 1_500_000)
        assert np.abs(err_ns).max() < 200_000
        assert abs(fit.drift_ppm - cfg.drift_ppm) < 1.0
    return boots.count, len(slices)


def test_board_reboot_above_2_pow_31_is_two_boots_each_fitted_alone():
    cfg = SimConfig(duration_s=60, drift_ppm=20, boot_offset_s=3000, board_reboot_at_s=30.0)
    res = simulate(cfg); d = decode_stream(res.data)
    rx = d.csi_meta["rx_timestamp_us"].astype(np.int64)
    assert rx[:6000].min() > 2**31 and rx[6000:].max() < 2**31      # the reboot falls by more than 2**31
    assert _fit_each_boot(cfg) == (2, 2)


def test_a_wrap_and_a_later_reboot_in_one_stream():
    cfg = SimConfig(duration_s=60, drift_ppm=-15, u32_wrap=True, board_reboot_at_s=40.0)
    res = simulate(cfg); d = decode_stream(res.data)
    first = d.csi_meta["rx_timestamp_us"][:8000].astype(np.int64)
    assert np.any(np.diff(first) < -(2**31))                         # a genuine wrap inside boot 0
    assert _fit_each_boot(cfg) == (2, 2)


def test_fit_refuses_empty_and_unequal_inputs():
    with pytest.raises(ClockFitError):
        fit_clock(np.zeros(0, dtype=np.uint64), np.zeros(0, dtype=np.uint64))
    with pytest.raises(ClockFitError):
        fit_clock(np.arange(10, dtype=np.uint64), np.arange(9, dtype=np.uint64))


def test_sub_microsecond_residuals_cannot_reject_points():
    # one point per window, nine exactly on the line and one 500 ns above it (quantisation, not an outlier)
    dev = np.arange(0, 20_000_000, 2_000_000, dtype=np.int64)
    arr = dev * 1000 + 5_000_000_000
    arr[4] += 500
    assert fit_clock(dev.astype(np.uint64), arr.astype(np.uint64)).n_points == 10


def test_fit_refuses_too_little_data():
    with pytest.raises(ClockFitError):
        fit_clock(np.arange(0, 3_000_000, 5000, dtype=np.uint64), np.arange(600, dtype=np.uint64) * 5_000_000)
