"""Delay fit with the phase offset pinned to 0."""

import astropy.units as u
import numpy as np
import pytest
from mccs_data_qa.reports.delay_fit_report import (
    MEAN_REF_LABEL,
    _residual_caption,
    check_channels,
    fit_station_delays,
    pin_phase0,
)

from ska_ost_low_uv.datamodel.cal import create_uvx_antenna_cal
from ska_ost_low_uv.postx.calibration.delay_fit import LIGHT_SPEED, fit_delays


def test_pin_phase0():
    """Pinned fit recovers delays of zero-offset phases, and gives phase0 = 0 where the free fit doesn't."""
    rng = np.random.default_rng(1)
    f = np.linspace(50e6, 350e6, 384)
    delay_ns = rng.uniform(-20, 20, (16, 2))
    phs = 2 * np.pi * f[:, None, None] * delay_ns[None] * 1e-9 + rng.normal(0, 0.2, (len(f), 16, 2))
    cal = create_uvx_antenna_cal(
        telescope='test',
        method='test',
        antenna_gains_arr=np.exp(1j * phs).astype('complex64'),
        antenna_flags_arr=np.zeros(16, dtype=bool),
        f=f * u.Hz,
        a=np.arange(16),
        p=np.array(('X', 'Y')),
    )
    fit = pin_phase0(fit_delays(cal), f)
    assert fit['phase0_pinned'] and not fit['phase0'].any()
    assert not fit['flags'].any()
    # Within 5 sigma of the fit's own Cramer-Rao error (~7 ps here)
    assert np.all(np.abs(fit['delay_ns'] - delay_ns) < 5 * fit['delay_err'] / LIGHT_SPEED * 1e9)
    assert np.all(fit['coherence'] > 0.95)


def test_check_channels_rejects_repeated_frequency():
    """A cal with one frequency in every channel (the old resume bug) gets a clear error, not arange's."""
    cal = create_uvx_antenna_cal(
        telescope='test',
        method='test',
        antenna_gains_arr=np.ones((8, 4, 2), dtype='complex64'),
        antenna_flags_arr=np.zeros(4, dtype=bool),
        f=np.full(8, 50e6) * u.Hz,
        a=np.arange(4),
        p=np.array(('X', 'Y')),
    )
    with pytest.raises(ValueError, match='distinct frequencies'):
        check_channels(cal, 's8-1')


def _ripple_cal(n_ant=32, seed=2, flag=()):
    """Delays, a random common phase per channel (as stefcal leaves), 2 deg noise, and a 15 deg ripple on antenna 0."""
    rng = np.random.default_rng(seed)
    f = np.linspace(100e6, 350e6, 321)
    delay_ns = rng.uniform(-5, 5, (n_ant, 2))
    common = rng.uniform(-np.pi, np.pi, (len(f), 1, 2))
    noise = np.deg2rad(2) * rng.standard_normal((len(f), n_ant, 2))
    phs = 2 * np.pi * f[:, None, None] * delay_ns[None] * 1e-9 + common + noise
    phs[:, 0] += np.deg2rad(15) * np.sin(2 * np.pi * f / 20e6)[:, None]
    flags = np.zeros(n_ant, dtype=bool)
    flags[list(flag)] = True
    cal = create_uvx_antenna_cal(
        telescope='test',
        method='test',
        antenna_gains_arr=np.exp(1j * phs).astype('complex64'),
        antenna_flags_arr=flags,
        f=f * u.Hz,
        a=np.array([f'a{i}' for i in range(n_ant)]),
        p=np.array(('X', 'Y')),
    )
    return cal, delay_ns


def test_mean_reference_removes_reference_antenna_ripple():
    """Referenced to antenna 0, its ripple lands on every antenna; the station-mean reference leaves just the noise."""
    cal, delay_ns = _ripple_cal()
    one = fit_station_delays(cal, ref_ant='a0')
    mean = fit_station_delays(cal)
    others = np.arange(1, delay_ns.shape[0])
    rms_one = np.rad2deg(np.median(one['resid_rms'][others]))
    rms_mean = np.rad2deg(np.median(mean['resid_rms'][others]))
    assert rms_one > 8  # sqrt(2^2 + 15^2 / 2)
    assert 1.8 < rms_mean < 2.3
    assert mean['ref_ant'] == MEAN_REF_LABEL
    # Delays are relative to a common frame: compare after removing the median
    rel = mean['delay_ns'] - np.median(mean['delay_ns'][others], axis=0)
    true = delay_ns - np.median(delay_ns[others], axis=0)
    assert np.all(np.abs(rel - true)[others] < 0.05)


def test_mean_reference_ignores_flagged_antennas():
    """A flagged antenna holding garbage phase doesn't spoil the mean reference."""
    cal, _ = _ripple_cal(flag=(5,))
    g = cal.gains.values.copy()
    g[:, 5] = np.exp(1j * np.random.default_rng(3).uniform(-np.pi, np.pi, g[:, 5].shape))
    cal.gains.values[:] = g
    fit = fit_station_delays(cal)
    good = np.setdiff1d(np.arange(1, 32), [5])
    assert fit['flags'][5].all()
    assert np.rad2deg(np.median(fit['resid_rms'][good])) < 2.3


def test_other_ref_ant_matches_fit_delays():
    """Any ref_ant but 'mean' is fit_delays() unchanged."""
    cal, _ = _ripple_cal()
    for ref in ('auto', 'a3', None):
        a, b = fit_station_delays(cal, ref_ant=ref), fit_delays(cal, ref_ant=ref)
        np.testing.assert_array_equal(a['delay'], b['delay'])
        assert a['ref_ant'] == b['ref_ant']


def test_residual_caption():
    assert 'station mean' in _residual_caption('s8-1', MEAN_REF_LABEL)
    assert 'reference antenna (a0)' in _residual_caption('s8-1', 'a0')
    assert _residual_caption('s8-1', None).endswith('channels are blank.')
