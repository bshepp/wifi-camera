#!/usr/bin/env python3
"""
Doppler / motion analysis for 915 MHz CW-beacon captures.

The bistatic rig transmits an unmodulated tone from the HackRF and records it
on the two RTL-SDRs. A tone has no bandwidth, so it cannot measure range. What
it can measure is movement: an echo off a moving body arrives Doppler-shifted
by a few Hz and beats against the much stronger direct signal, which makes the
received tone flutter in amplitude at the Doppler frequency.

For each RTL-SDR this script:

  1. finds the beacon tone (it sits a few kHz off centre because the HackRF and
     RTL-SDR oscillators disagree, and it drifts as they warm up),
  2. follows the drift and shifts the tone to 0 Hz,
  3. decimates 2.4 MSPS down to 100 Hz, keeping +/-50 Hz around the tone,
  4. measures how much the tone's amplitude flutters (the "RF motion index")
     and how that flutter is spread over 0-20 Hz.

Amplitude is used rather than phase on purpose: the transmitter and receiver
oscillators are free-running, so their phase wanders by more than any echo
would shift it, while amplitude is untouched by that wander.

It then measures motion in the webcam frames (mean absolute difference between
consecutive frames) and reports how well the two agree, including a
shifted-in-time null so the correlation can be judged against chance.

Usage:
    python radar_test_915mhz/doppler_915.py <session_dir>
    python radar_test_915mhz/doppler_915.py <session_dir> --start 205 --end 300

--start/--end restrict the RF-vs-video comparison to part of the capture, in
seconds from capture start. Use them to exclude stretches where the rig itself
was being moved: then everything changes at once and agreement proves nothing.

Needs numpy, scipy and pillow; matplotlib is optional (figure is skipped
without it). Single-threaded and reads the IQ files one second at a time, so
it is safe to run next to other work. A 5-minute capture takes a few minutes.
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from scipy import signal

STAGE1_RATE = 20_000   # Hz, intermediate rate that still contains the drifting tone
OUT_RATE = 100         # Hz, final rate: +/-50 Hz around the tone
FLUTTER_BAND_HZ = 15.0 # Hz, flutter rates kept (about 5 m/s of path change at 915 MHz)
WEAK_BEACON_DBHZ = 70  # below this, noise hides the echo of a person across a room
WAVELENGTH_M = 299_792_458 / 915e6


def noise_flutter(cn0_dbhz: float) -> float:
    """Flutter (fractional, RMS) that receiver noise alone puts on the beacon."""
    return float(np.sqrt(FLUTTER_BAND_HZ / 10 ** (cn0_dbhz / 10)))


def weakest_visible_echo_db(cn0_dbhz: float) -> float:
    """Echo strength relative to the direct signal at which its flutter equals
    the noise flutter in a one-second window. Weaker echoes are hidden."""
    return float(20 * np.log10(np.sqrt(2) * noise_flutter(cn0_dbhz)))


# ---------------------------------------------------------------------------
# RF
# ---------------------------------------------------------------------------

def _read_seconds(f, fs: int, n_seconds: float = 1.0) -> np.ndarray:
    """Read the next chunk of an RTL-SDR file as complex64 (uint8 IQ, centre 127.5)."""
    raw = np.fromfile(f, dtype=np.uint8, count=2 * int(fs * n_seconds))
    raw = raw[:len(raw) // 2 * 2]
    x = raw.astype(np.float32)
    x -= 127.5
    return x.view(np.complex64)


def find_beacon(path: Path, fs: int, n_probe: int = 12, span_hz: float = 100e3,
                dc_guard_hz: float = 1000.0) -> dict:
    """Locate the strongest off-centre tone at several points in the file.

    The RTL-SDR's own DC spike sits at exactly 0 Hz, so +/-dc_guard_hz is skipped.
    """
    n_total = path.stat().st_size // 2
    dec = max(1, int(fs // (2 * span_hz)))
    probe_t = np.linspace(0, max(0.0, n_total / fs - 1.0), n_probe)
    freqs, snrs = [], []
    with open(path, 'rb') as f:
        for t in probe_t:
            f.seek(2 * int(t * fs))
            x = _read_seconds(f, fs)
            x = x[:len(x) // dec * dec].reshape(-1, dec).mean(axis=1)
            p = np.abs(np.fft.fft(x * np.hanning(len(x)))) ** 2
            fr = np.fft.fftfreq(len(x), dec / fs)
            floor = np.median(p)
            p[np.abs(fr) < dc_guard_hz] = 0
            k = int(p.argmax())
            freqs.append(float(fr[k]))
            snrs.append(float(10 * np.log10(p[k] / floor)))
    freqs = np.array(freqs)
    return {
        'probe_t_s': probe_t.tolist(),
        'probe_freq_hz': freqs.tolist(),
        'probe_peak_over_floor_db': snrs,
        'f0_hz': int(round((freqs.min() + freqs.max()) / 2)),
        'drift_span_hz': float(freqs.max() - freqs.min()),
    }


def stage1(path: Path, fs: int, f0_hz: int) -> tuple:
    """Mix the tone to near 0 Hz and box-car decimate to STAGE1_RATE.

    f0 is a whole number of Hz and chunks are exactly one second, so the mixer
    repeats every chunk and is computed once. Also returns the raw sample
    standard deviation per second, a check that receiver gain held steady.
    """
    dec = fs // STAGE1_RATE
    if fs % STAGE1_RATE:
        raise ValueError(f'sample rate {fs} is not a multiple of {STAGE1_RATE}')
    mixer = np.exp(-2j * np.pi * f0_hz * np.arange(fs) / fs).astype(np.complex64)
    out, raw_std = [], []
    with open(path, 'rb') as f:
        while True:
            x = _read_seconds(f, fs)
            if len(x) < dec:
                break
            raw_std.append(float(x.real.std()))
            x = x * mixer[:len(x)]
            out.append(x[:len(x) // dec * dec].reshape(-1, dec).mean(axis=1))
    return np.concatenate(out).astype(np.complex64), np.array(raw_std)


def track_tone(y: np.ndarray, search_hz: float, win_s: float = 0.5, hop_s: float = 0.1) -> dict:
    """Follow the tone's frequency through the stage-1 stream."""
    nwin, hop = int(win_s * STAGE1_RATE), int(hop_s * STAGE1_RATE)
    w = np.hanning(nwin)
    fr = np.fft.fftfreq(nwin, 1 / STAGE1_RATE)
    band = np.where(np.abs(fr) <= search_hz)[0]
    band = band[np.argsort(fr[band])]
    fb = fr[band]
    starts = np.arange(0, len(y) - nwin + 1, hop)
    f_pk = np.empty(len(starts))
    ratio = np.empty(len(starts))
    for i, s in enumerate(starts):
        p = np.abs(np.fft.fft(y[s:s + nwin] * w)[band]) ** 2
        k = int(np.clip(p.argmax(), 1, len(p) - 2))
        a, b, c = np.log(p[k - 1:k + 2] + 1e-30)
        delta = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
        f_pk[i] = fb[k] + delta * (fb[1] - fb[0])
        ratio[i] = p[k] / np.median(p)
    t = (starts + nwin / 2) / STAGE1_RATE
    # Reject outliers (wrong peaks in weak stretches), then keep only the slow
    # thermal drift so that real Doppler flutter is not tracked away.
    f_med = signal.medfilt(f_pk, 21)
    n_sg = min(len(f_med) // 2 * 2 - 1, 101)
    f_smooth = signal.savgol_filter(f_med, n_sg, 2) if n_sg >= 5 else f_med
    # Peak-over-median of a Hann-windowed tone in white noise -> C/N0.
    cn0 = 10 * np.log10(np.median(ratio) * 1.5 / (win_s * 1.4427))
    return {'t': t, 'f_raw': f_pk, 'f': f_smooth, 'cn0_dbhz': float(cn0)}


def to_baseband(y: np.ndarray, track: dict) -> np.ndarray:
    """Remove the tracked drift and decimate to OUT_RATE."""
    n = np.arange(len(y)) / STAGE1_RATE
    f_inst = np.interp(n, track['t'], track['f'])
    phase = 2 * np.pi * np.cumsum(f_inst) / STAGE1_RATE
    z = y * np.exp(-1j * phase).astype(np.complex64)
    return signal.resample_poly(z, 1, STAGE1_RATE // OUT_RATE).astype(np.complex64)


def envelope_features(z: np.ndarray, max_doppler_hz: float = FLUTTER_BAND_HZ) -> dict:
    """Amplitude flutter of the tone, as a time series and as a spectrogram."""
    amp = np.abs(z)
    slow = signal.sosfiltfilt(signal.butter(2, 0.3, fs=OUT_RATE, output='sos'), amp)
    slow = np.maximum(slow, 1e-9)
    flutter = signal.sosfiltfilt(
        signal.butter(4, max_doppler_hz, fs=OUT_RATE, output='sos'), amp / slow - 1.0)
    k = OUT_RATE  # 1-second RMS
    index = np.sqrt(np.convolve(flutter ** 2, np.ones(k) / k, mode='same'))
    f, t, sxx = signal.spectrogram(flutter, fs=OUT_RATE, nperseg=256, noverlap=236,
                                   window='hann', scaling='density', mode='psd')
    # Signed Doppler view: take out the slow phase wander, keep both sidebands.
    ref = signal.sosfiltfilt(signal.butter(2, 0.4, fs=OUT_RATE, output='sos'), z)
    zc = z * np.conj(ref) / np.maximum(np.abs(ref) ** 2, 1e-12)
    f2, t2, sxx2 = signal.spectrogram(zc, fs=OUT_RATE, nperseg=256, noverlap=236,
                                      window='hann', return_onesided=False, mode='psd')
    order = np.argsort(f2)
    return {
        'level_db': 20 * np.log10(slow),
        'flutter': flutter,
        'index': index,
        'spec_f': f, 'spec_t': t, 'spec': sxx,
        'coh_f': f2[order], 'coh_t': t2, 'coh': sxx2[order],
    }


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------

def video_motion(session: Path) -> tuple:
    """Mean absolute grey-level change between consecutive frames (0-255 scale)."""
    from PIL import Image
    meta = json.loads((session / 'frame_timestamps.json').read_text())
    frames = meta['frames']
    t = np.array([fr['timestamp'] for fr in frames])
    motion = np.zeros(len(frames))
    prev = None
    for i, fr in enumerate(frames):
        with Image.open(session / 'frames' / fr['filename']) as im:
            im.draft('L', (160, 90))  # JPEG decodes straight to 1/8 size: fast
            cur = np.asarray(im.convert('L'), dtype=np.int16)
        if prev is not None and prev.shape == cur.shape:
            motion[i] = np.abs(cur - prev).mean()
        prev = cur
        if (i + 1) % 2000 == 0:
            print(f'    {i + 1}/{len(frames)} frames', flush=True)
    return t, motion


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------

def bin_series(t: np.ndarray, x: np.ndarray, edges: np.ndarray) -> np.ndarray:
    idx = np.digitize(t, edges) - 1
    ok = (idx >= 0) & (idx < len(edges) - 1)
    sums = np.bincount(idx[ok], weights=x[ok], minlength=len(edges) - 1)
    counts = np.bincount(idx[ok], minlength=len(edges) - 1)
    return np.where(counts > 0, sums / np.maximum(counts, 1), np.nan)


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 8:
        return float('nan')
    a, b = a[ok] - a[ok].mean(), b[ok] - b[ok].mean()
    d = np.sqrt((a ** 2).sum() * (b ** 2).sum())
    return float((a * b).sum() / d) if d > 0 else float('nan')


def compare(rf: np.ndarray, vid: np.ndarray, bin_s: float, max_lag_s: float = 5.0,
            min_shift_s: float = 10.0) -> dict:
    """Correlation of log RF flutter with log video motion.

    Scans small lags (the webcam's start-up delay is not recorded) and builds a
    null from large circular shifts, which keep each series' own smoothness but
    destroy any real alignment.
    """
    a, b = np.log10(rf + 1e-6), np.log10(vid + 1e-3)
    n = len(a)
    lags = np.arange(-int(max_lag_s / bin_s), int(max_lag_s / bin_s) + 1)
    r_lag = []
    for L in lags:  # positive lag: RF series taken later than video
        if L >= 0:
            r_lag.append(_pearson(a[L:], b[:n - L]))
        else:
            r_lag.append(_pearson(a[:n + L], b[-L:]))
    r_lag = np.array(r_lag)
    best = int(np.nanargmax(r_lag))
    k0 = int(min_shift_s / bin_s)
    null = np.array([_pearson(np.roll(a, k), b) for k in range(k0, n - k0)])
    null = null[np.isfinite(null)]
    r0 = float(r_lag[len(lags) // 2])
    out = {
        'n_bins': int(n),
        'r_zero_lag': r0,
        'r_best': float(r_lag[best]),
        'best_lag_s': float(lags[best] * bin_s),
    }
    if len(null) >= 20:
        out.update({
            'null_mean': float(null.mean()),
            'null_p95': float(np.percentile(null, 95)),
            'null_max': float(null.max()),
            'fraction_of_null_at_or_above_r_best': float((null >= r_lag[best]).mean()),
        })
    return out


# ---------------------------------------------------------------------------
# Figure
# ---------------------------------------------------------------------------

def make_figure(path: Path, title: str, chans: dict, vid_t, vid_m, window, strongest: str):
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
    except ImportError:
        print('  matplotlib not installed: skipping figure')
        return False
    colors = {name: c for name, c in zip(chans, ('#1f77b4', '#d95f02', '#2ca02c'))}
    fig, ax = plt.subplots(5, 1, figsize=(13, 13), sharex=True, constrained_layout=True)
    fig.suptitle(title, fontsize=12)

    if vid_t is not None:
        k = 15
        sm = np.convolve(vid_m, np.ones(k) / k, mode='same')
        ax[0].semilogy(vid_t, np.maximum(sm, 1e-2), color='0.2', lw=0.8)
    ax[0].set_ylabel('video motion\n(grey levels / frame)')
    ax[0].set_title('Webcam: how much the picture changes', loc='left', fontsize=10)

    for name, c in chans.items():
        ax[1].plot(c['t'], c['env']['level_db'] - np.median(c['env']['level_db']),
                   color=colors[name], lw=0.8, label=name)
    ax[1].set_ylabel('beacon level\n(dB vs median)')
    ax[1].set_title('Received beacon strength', loc='left', fontsize=10)
    ax[1].legend(loc='upper right', fontsize=8, ncol=2)

    e = chans[strongest]['env']
    t_off = chans[strongest]['t'][0]
    db = 10 * np.log10(e['spec'] + 1e-12)
    keep = e['spec_f'] <= 20
    vmin, vmax = np.percentile(db[keep], [30, 99.7])
    ax[2].pcolormesh(e['spec_t'] + t_off, e['spec_f'][keep], db[keep], shading='auto',
                     cmap='magma', vmin=vmin, vmax=vmax, rasterized=True)
    ax[2].set_ylabel('flutter rate (Hz)')
    ax[2].set_title(f'{strongest}: amplitude flutter of the beacon '
                    f'(1 m/s of path change = {1 / WAVELENGTH_M:.1f} Hz)', loc='left', fontsize=10)

    db2 = 10 * np.log10(e['coh'] + 1e-12)
    keep2 = np.abs(e['coh_f']) <= 25
    vmin2, vmax2 = np.percentile(db2[keep2], [30, 99.5])
    ax[3].pcolormesh(e['coh_t'] + t_off, e['coh_f'][keep2], db2[keep2], shading='auto',
                     cmap='viridis', vmin=vmin2, vmax=vmax2, rasterized=True)
    ax[3].set_ylabel('Doppler (Hz)')
    ax[3].set_title(f'{strongest}: signed Doppler around the beacon (limited by oscillator phase wander)',
                    loc='left', fontsize=10)

    for name, c in chans.items():
        ax[4].semilogy(c['t'], np.maximum(c['env']['index'], 1e-4), color=colors[name], lw=0.8, label=name)
    ax[4].set_ylabel('RF motion index\n(fractional flutter, RMS)')
    ax[4].set_title('RF: how much the beacon flutters', loc='left', fontsize=10)
    ax[4].legend(loc='upper right', fontsize=8, ncol=2)
    ax[4].set_xlabel('seconds from capture start')

    if window is not None:
        for a in ax:
            a.axvspan(window[0], window[1], color='tab:green', alpha=0.08, lw=0)
    for a in ax:
        a.grid(alpha=0.25, lw=0.5)
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('session', type=Path, help='Capture session directory')
    ap.add_argument('--output', type=Path, default=None, help='Output directory (default <session>/doppler)')
    ap.add_argument('--channels', nargs='+', default=['rtlsdr_left', 'rtlsdr_right'])
    ap.add_argument('--start', type=float, default=None, help='Comparison window start, s from capture start')
    ap.add_argument('--end', type=float, default=None, help='Comparison window end, s from capture start')
    ap.add_argument('--bin', type=float, default=0.5, help='Comparison bin size in seconds (default 0.5)')
    ap.add_argument('--no-video', action='store_true', help='Skip the webcam comparison')
    ap.add_argument('--no-cache', action='store_true', help='Do not reuse or write intermediate files')
    args = ap.parse_args()

    session = args.session
    out = args.output or session / 'doppler'
    out.mkdir(parents=True, exist_ok=True)
    timing = json.loads((session / 'timing.json').read_text())
    fs = int(timing['sample_rates']['rtlsdr'])
    t_start = float(timing['capture_start_time'])
    summary = {'session': timing.get('session_id', session.name), 'sample_rate': fs, 'channels': {}}

    chans = {}
    for name in args.channels:
        path = session / f'{name}.bin'
        if not path.exists():
            print(f'{name}: no {path.name}, skipping')
            continue
        print(f'{name}:', flush=True)
        beacon = find_beacon(path, fs)
        if max(beacon['probe_peak_over_floor_db']) < 15:
            print('  no clear tone found away from 0 Hz; skipping this channel')
            continue
        if beacon['drift_span_hz'] > STAGE1_RATE / 2:
            print(f"  tone candidates span {beacon['drift_span_hz']:.0f} Hz; not one drifting tone, skipping")
            continue
        print(f"  beacon near {beacon['f0_hz']:+d} Hz, drifts over {beacon['drift_span_hz']:.0f} Hz", flush=True)

        cache = out / f'stage1_{name}.npz'
        if cache.exists() and not args.no_cache and int(np.load(cache)['f0_hz']) == beacon['f0_hz']:
            d = np.load(cache)
            y, raw_std = d['y'], d['raw_std']
        else:
            print('  reading IQ and decimating ...', flush=True)
            y, raw_std = stage1(path, fs, beacon['f0_hz'])
            if not args.no_cache:
                np.savez(cache, y=y, raw_std=raw_std, f0_hz=beacon['f0_hz'])
        track = track_tone(y, search_hz=beacon['drift_span_hz'] / 2 + 500)
        z = to_baseband(y, track)
        env = envelope_features(z)
        t0 = float(timing['streams'][name]['first_data_time']) - t_start
        chans[name] = {'t': t0 + np.arange(len(z)) / OUT_RATE, 'env': env}
        quiet = float(np.percentile(env['index'], 10))
        summary['channels'][name] = {
            'beacon_offset_hz': beacon['f0_hz'],
            'beacon_drift_span_hz': beacon['drift_span_hz'],
            'beacon_cn0_dbhz': track['cn0_dbhz'],
            'noise_flutter_expected': noise_flutter(track['cn0_dbhz']),
            'weakest_visible_echo_db_vs_direct': weakest_visible_echo_db(track['cn0_dbhz']),
            'tone_track_start_end_hz': [float(track['f'][0] + beacon['f0_hz']),
                                        float(track['f'][-1] + beacon['f0_hz'])],
            'raw_std_min_max': [float(raw_std.min()), float(raw_std.max())],
            'motion_index_quietest_10pct': quiet,
            'motion_index_median': float(np.median(env['index'])),
            'motion_index_p95': float(np.percentile(env['index'], 95)),
        }
        print(f"  beacon strength (C/N0) about {track['cn0_dbhz']:.0f} dB-Hz; raw level "
              f"{raw_std.min():.2f}-{raw_std.max():.2f} counts", flush=True)
        print(f"  noise alone makes the beacon flutter by {100 * noise_flutter(track['cn0_dbhz']):.1f}%; "
              f"echoes more than {-weakest_visible_echo_db(track['cn0_dbhz']):.0f} dB below the "
              f"direct signal are hidden", flush=True)
        if track['cn0_dbhz'] < WEAK_BEACON_DBHZ:
            print(f"  WARNING: beacon is weak (under {WEAK_BEACON_DBHZ} dB-Hz). A person a few metres "
                  f"away returns an echo roughly 40 dB below the direct signal,\n"
                  f"           so this capture cannot show them. Check that the HackRF is really "
                  f"transmitting and that all antennas are connected.", flush=True)
    if not chans:
        sys.exit('No usable channels.')
    strongest = max(chans, key=lambda n: summary['channels'][n]['beacon_cn0_dbhz'])

    vid_t = vid_m = None
    if not args.no_video and (session / 'frame_timestamps.json').exists():
        vcache = out / 'video_motion.npz'
        if vcache.exists() and not args.no_cache:
            d = np.load(vcache)
            vid_t, vid_m = d['t'], d['motion']
        else:
            print('video: measuring frame-to-frame change ...', flush=True)
            vt, vid_m = video_motion(session)
            vid_t = vt - t_start
            if not args.no_cache:
                np.savez(vcache, t=vid_t, motion=vid_m)

    # --- RF vs video ------------------------------------------------------
    t_lo = max(c['t'][0] for c in chans.values())
    t_hi = min(c['t'][-1] for c in chans.values())
    if vid_t is not None:
        t_lo, t_hi = max(t_lo, vid_t[1]), min(t_hi, vid_t[-1])
    windows = {'whole_capture': (t_lo, t_hi)}
    window = None
    if args.start is not None or args.end is not None:
        window = (max(t_lo, args.start if args.start is not None else t_lo),
                  min(t_hi, args.end if args.end is not None else t_hi))
        windows['selected_window'] = window
    summary['comparison'] = {}
    for wname, (a, b) in windows.items():
        edges = np.arange(a, b + 1e-9, args.bin)
        binned = {n: bin_series(c['t'], c['env']['index'], edges) for n, c in chans.items()}
        res = {'window_s': [float(a), float(b)]}
        if vid_t is not None:
            vb = bin_series(vid_t, vid_m, edges)
            res['video_motion_median'] = float(np.nanmedian(vb))
            for n in chans:
                res[f'{n}_vs_video'] = compare(binned[n], vb, args.bin)
        names = list(chans)
        if len(names) >= 2:
            res[f'{names[0]}_vs_{names[1]}'] = compare(binned[names[0]], binned[names[1]], args.bin)
        summary['comparison'][wname] = res

    np.savez(out / 'timeseries.npz',
             video_t=vid_t if vid_t is not None else np.array([]),
             video_motion=vid_m if vid_m is not None else np.array([]),
             **{f'{n}_t': c['t'] for n, c in chans.items()},
             **{f'{n}_motion_index': c['env']['index'] for n, c in chans.items()},
             **{f'{n}_level_db': c['env']['level_db'] for n, c in chans.items()})
    (out / 'doppler_summary.json').write_text(json.dumps(summary, indent=2))
    made = make_figure(out / 'doppler.png', f"915 MHz beacon Doppler / motion - session {summary['session']}",
                       chans, vid_t, vid_m, window, strongest)

    print('\nRF flutter vs video motion (Pearson r of log values, %.1f s bins)' % args.bin)
    for wname, res in summary['comparison'].items():
        print(f"  {wname} [{res['window_s'][0]:.0f}-{res['window_s'][1]:.0f} s]")
        for key, v in res.items():
            if isinstance(v, dict):
                extra = ''
                if 'null_p95' in v:
                    extra = (f"   chance: 95% of shifted trials below {v['null_p95']:+.2f}, "
                             f"max {v['null_max']:+.2f}")
                print(f"    {key:<30} r={v['r_best']:+.2f} at lag {v['best_lag_s']:+.1f} s{extra}")
    print(f"\nWrote {out / 'doppler_summary.json'}" + (f" and {out / 'doppler.png'}" if made else ''))


if __name__ == '__main__':
    main()
