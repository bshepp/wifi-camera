"""Tests for export_sagemaker: IQ signedness and the train/validation split."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from export_sagemaker import load_iq_file, split_groups  # noqa: E402


@pytest.mark.parametrize('device', ['left', 'right'])
def test_rtlsdr_iq_is_read_unsigned(tmp_path, device):
    """Device keys are 'left'/'right', not 'rtlsdr_*'. Reading them as int8
    wrapped every byte above 127 to about -2.0."""
    raw = np.array([127, 128, 0, 255, 130, 125], dtype=np.uint8)
    path = tmp_path / f'{device}.bin'
    raw.tofile(path)
    iq = load_iq_file(path, device)
    expected = (raw[0::2] - 127.5) / 127.5 + 1j * (raw[1::2] - 127.5) / 127.5
    np.testing.assert_allclose(iq, expected, atol=1e-6)
    assert np.abs(iq.real).max() <= 1.0 and np.abs(iq.imag).max() <= 1.0


def test_hackrf_iq_is_read_signed(tmp_path):
    raw = np.array([0, 127, -128, 64], dtype=np.int8)
    path = tmp_path / 'hackrf.bin'
    raw.tofile(path)
    iq = load_iq_file(path, 'hackrf')
    np.testing.assert_allclose(iq, [0 + 127j / 128, -1 + 0.5j], atol=1e-6)


def _groups(n=100, spacing_s=1.0):
    order = np.random.default_rng(3).permutation(n)   # not already in time order
    return [{'timestamp': 1000.0 + float(i) * spacing_s, 'id': int(i)} for i in order]


def test_time_split_validation_is_a_later_block_with_a_gap():
    train, val = split_groups(_groups(), train_ratio=0.8, split='time', gap_s=2.0)
    t_train = [g['timestamp'] for g in train]
    t_val = [g['timestamp'] for g in val]
    assert len(val) == 20
    assert min(t_val) - max(t_train) >= 2.0
    assert len(train) == 79          # one training sample fell inside the gap
    assert not {g['id'] for g in train} & {g['id'] for g in val}


def test_time_split_max_samples_still_spans_the_capture():
    train, val = split_groups(_groups(), train_ratio=0.8, max_samples=20, split='time', gap_s=0)
    assert len(train) + len(val) == 20
    assert min(g['timestamp'] for g in train) == 1000.0
    assert max(g['timestamp'] for g in val) == 1099.0


def test_random_split_is_seeded_and_interleaved():
    a = split_groups(_groups(), train_ratio=0.8, seed=0, split='random')
    b = split_groups(_groups(), train_ratio=0.8, seed=0, split='random')
    assert [g['id'] for g in a[0]] == [g['id'] for g in b[0]]
    assert len(a[0]) == 80 and len(a[1]) == 20
    # Random validation samples sit among the training ones in time
    assert min(g['timestamp'] for g in a[1]) < max(g['timestamp'] for g in a[0])


def test_unknown_split_mode_is_rejected():
    with pytest.raises(ValueError):
        split_groups(_groups(), split='blocked')
