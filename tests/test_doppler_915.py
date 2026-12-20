"""Tests for the 915 MHz beacon Doppler analysis.

The analysis reported "no motion seen" on the first real capture. That is only
worth anything if the code does see motion when it is there, so the main test
here builds a synthetic recording with a known echo and checks it is found.
"""

import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'radar_test_915mhz'))

import doppler_915 as dop  # noqa: E402

FS = 120_000          # a multiple of the 20 kHz intermediate rate; small enough to be quick
DURATION_S = 20
TONE_AMP = 6.0        # ADC counts
NOISE_STD = 3.0       # ADC counts per I and per Q, as in the real captures
ECHO_REL = 0.1        # echo 20 dB below the direct signal
ECHO_DOPPLER_HZ = 6.0
ECHO_ON_S, ECHO_OFF_S = 10.0, 17.0


def _synthetic_capture(path: Path) -> float:
    """Write an RTL-SDR style file: drifting tone + noise + DC spike + a
    Doppler-shifted echo during part of it. Returns the true C/N0 in dB-Hz."""
    rng = np.random.default_rng(1)
    n = FS * DURATION_S
    t = np.arange(n) / FS
    freq = -7000.0 - 20.0 * t                      # drifts 400 Hz over the file
    direct = TONE_AMP * np.exp(2j * np.pi * np.cumsum(freq) / FS)
    echo_on = (t >= ECHO_ON_S) & (t < ECHO_OFF_S)
    echo = ECHO_REL * direct * np.exp(2j * np.pi * ECHO_DOPPLER_HZ * t) * echo_on
    noise = NOISE_STD * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    x = direct + echo + noise + 2.0                # +2 counts of DC on I
    raw = np.empty(2 * n, dtype=np.uint8)
    raw[0::2] = np.clip(np.round(x.real + 127.5), 0, 255)
    raw[1::2] = np.clip(np.round(x.imag + 127.5), 0, 255)
    raw.tofile(path)
    return 10 * np.log10(TONE_AMP ** 2 * FS / (2 * NOISE_STD ** 2))


def test_pipeline_finds_a_known_echo(tmp_path):
    path = tmp_path / 'rtlsdr_left.bin'
    true_cn0 = _synthetic_capture(path)

    beacon = dop.find_beacon(path, FS)
    assert abs(beacon['f0_hz'] - (-7200)) < 300, beacon
    assert 250 < beacon['drift_span_hz'] < 600, beacon

    y, raw_std = dop.stage1(path, FS, beacon['f0_hz'])
    assert len(y) == DURATION_S * dop.STAGE1_RATE
    assert len(raw_std) == DURATION_S

    track = dop.track_tone(y, search_hz=beacon['drift_span_hz'] / 2 + 500)
    assert abs(track['cn0_dbhz'] - true_cn0) < 3.0, (track['cn0_dbhz'], true_cn0)

    z = dop.to_baseband(y, track)
    env = dop.envelope_features(z)
    t = np.arange(len(z)) / dop.OUT_RATE
    quiet = np.median(env['index'][(t > 3) & (t < 8)])
    moving = np.median(env['index'][(t > ECHO_ON_S + 1) & (t < ECHO_OFF_S - 1)])

    # Quiet stretch sits at the noise floor the script predicts ...
    assert 0.5 < quiet / dop.noise_flutter(true_cn0) < 2.0, (quiet, dop.noise_flutter(true_cn0))
    # ... and the echo stands well clear of it, at about ECHO_REL / sqrt(2).
    assert moving > 4 * quiet, (moving, quiet)
    assert 0.6 < moving / (ECHO_REL / np.sqrt(2)) < 1.4, moving

    # The flutter shows up at the echo's Doppler frequency.
    cols = (env['spec_t'] > ECHO_ON_S + 2) & (env['spec_t'] < ECHO_OFF_S - 2)
    peak_hz = env['spec_f'][env['spec'][:, cols].mean(axis=1).argmax()]
    assert abs(peak_hz - ECHO_DOPPLER_HZ) < 1.0, peak_hz


def test_weak_beacon_limits_match_first_real_capture():
    """40 dB-Hz, as measured on session 20251204_211702, hides anything more
    than about 25 dB below the direct signal."""
    assert 0.03 < dop.noise_flutter(40.0) < 0.045
    assert -27 < dop.weakest_visible_echo_db(40.0) < -23
    assert dop.weakest_visible_echo_db(80.0) < -60


def test_compare_separates_real_agreement_from_chance():
    rng = np.random.default_rng(0)
    n = 400
    activity = np.repeat(rng.random(n // 20) > 0.5, 20).astype(float)   # 10 s on/off blocks
    video = 1.0 + 5.0 * activity + 0.2 * rng.random(n)
    rf_linked = 0.03 * (1 + 2.0 * activity) * (1 + 0.2 * rng.standard_normal(n))
    rf_unlinked = 0.03 * (1 + 0.2 * rng.standard_normal(n))

    linked = dop.compare(np.abs(rf_linked), video, bin_s=0.5)
    assert linked['r_best'] > 0.7
    assert linked['r_best'] > linked['null_max']
    assert abs(linked['best_lag_s']) <= 1.0

    unlinked = dop.compare(np.abs(rf_unlinked), video, bin_s=0.5)
    assert unlinked['r_best'] < 0.3
