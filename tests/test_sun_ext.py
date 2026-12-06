"""test_sun_ext: --cal-model sun-ext recovers known antenna gains against a Gaussian Sun alone."""

import argparse

import astropy.units as u
import numpy as np
import pytest
from astropy.time import Time

pytest.importorskip('ska_ost_low_uv')
from ska_ost_low_uv.postx import ApertureArray  # noqa: E402
from ska_ost_low_uv.postx.calibration.simple_cal import _build_apparent_vis_model  # noqa: E402
from ska_ost_low_uv.postx.sky_model import RadioSource  # noqa: E402

from mccs_data_qa.reports.report import (  # noqa: E402
    BEAMS,
    SUN_MIN_BASELINE,
    cal_args_problem,
    cal_variant,
    calibrate_channel,
    check_cal_args,
    resolve_min_baseline,
)


@pytest.mark.parametrize('min_baseline', [0, 15])
def test_sun_ext_recovers_gains(min_baseline):
    # s8-5 at 167 MHz with the Sun at 69 deg
    aa = ApertureArray(station_id='s8-5', sim_f=[167.1875] * u.MHz, sim_t=Time(['2026-10-13T03:20:18']))
    aa.set_task_verbosity('silent')
    fwhm, nside = 1.0, 32
    sun = {'Sun': RadioSource(aa.coords.get_sun(), mag=1.0, fwhm=fwhm)}
    m = _build_apparent_vis_model(aa, extended_model=sun, nside=nside, **BEAMS['aep-harp'])

    # Known diagonal gains per antenna: V_ab = G_a M_ab G_b^H
    rng = np.random.default_rng(1)
    g = np.zeros((aa.n_ant, 2, 2), complex)
    g[:, [0, 1], [0, 1]] = rng.uniform(0.5, 2, (aa.n_ant, 2)) * np.exp(2j * np.pi * rng.uniform(size=(aa.n_ant, 2)))
    a1, a2 = aa.uvx.data.coords['ant1'].values, aa.uvx.data.coords['ant2'].values
    v = g[a1] @ m[a1, a2].reshape(-1, 2, 2) @ np.conj(np.swapaxes(g[a2], -1, -2))
    if min_baseline:
        # Junk on the short baselines, standing in for unmodelled diffuse sky: the cut must leave it out
        short = (aa.bl_matrix[a1, a2] < min_baseline) & (a1 != a2)
        v[short] += 10 * np.median(np.abs(v))
    aa.uvx.data.values[0, 0] = v.reshape(-1, 4)

    cal, _ = calibrate_channel(
        aa,
        'sun-ext',
        'none',
        'aep-harp',
        'gsm16',
        5,
        suncal_kwargs={'sun_fwhm': fwhm},
        nside=nside,
        min_baseline=min_baseline,
    )
    assert 'unit' not in cal.provenance  # 1 Jy Sun: no flux scale
    ok = ~cal.flags.antenna.values
    assert ok.sum() > 0.9 * aa.n_ant
    # C_a G_a is one common factor per pol (diagonal gains are (antenna, X/Y))
    cg = (cal.gains.values[0] * g[:, [0, 1], [0, 1]])[ok]
    np.testing.assert_allclose(cg / cg[:1], 1, atol=1e-3)


def test_min_baseline_run_name_and_models():
    """A baseline cut names its own run folder, and is refused where StefCal isn't the solver."""
    assert cal_variant('sun-ext', 'none', 'eep-feko') == 'sun-ext_noleakage_eep-feko'
    assert cal_variant('sun-ext', 'none', 'eep-feko', min_baseline=15) == 'sun-ext_noleakage_eep-feko_mb15'
    name = cal_variant('sun', 'solve', 'aep-harp', nside=64, min_baseline=7.5)
    assert name == 'sun_leakage_aep-harp_nside64_mb7.5'
    assert not cal_args_problem('sun-ext', 'none', 'aep-harp', min_baseline=15)
    assert '--min-baseline' in cal_args_problem('sun+sky', 'solve', 'aep-harp', min_baseline=15)
    assert '--min-baseline' in cal_args_problem('mccs-sun', 'none', 'aep-harp', min_baseline=15)


def test_min_baseline_default():
    """An unset baseline cut is SUN_MIN_BASELINE for Sun-only StefCal and 0 elsewhere; a set one is kept."""
    assert resolve_min_baseline('sun-ext') == resolve_min_baseline('sun', '') == SUN_MIN_BASELINE
    assert (
        resolve_min_baseline('sky') == resolve_min_baseline('sun+sky') == resolve_min_baseline('mccs-sun') == 0
    )
    assert resolve_min_baseline('sun-ext', 0) == 0
    assert resolve_min_baseline('sky', '6') == 6
    for model, want in (('sun-ext', SUN_MIN_BASELINE), ('sun+sky', 0)):  # sun+sky must not be refused
        args = argparse.Namespace(cal_model=model, leakage='solve', beam='aep-harp', min_baseline=None)
        check_cal_args(argparse.ArgumentParser(), args)
        assert args.min_baseline == want
