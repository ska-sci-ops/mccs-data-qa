"""test_sun_ext: --cal-model sun-ext recovers known antenna gains against a Gaussian Sun alone."""

import astropy.units as u
import numpy as np
import pytest
from astropy.time import Time

pytest.importorskip('ska_ost_low_uv')
from ska_ost_low_uv.postx import ApertureArray  # noqa: E402
from ska_ost_low_uv.postx.calibration.simple_cal import _build_apparent_vis_model  # noqa: E402
from ska_ost_low_uv.postx.sky_model import RadioSource  # noqa: E402

from mccs_data_qa.reports.report import BEAMS, calibrate_channel  # noqa: E402


def test_sun_ext_recovers_gains():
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
    aa.uvx.data.values[0, 0] = v.reshape(-1, 4)

    cal, _ = calibrate_channel(
        aa, 'sun-ext', 'none', 'aep-harp', 'gsm16', 5, suncal_kwargs={'sun_fwhm': fwhm}, nside=nside
    )
    assert 'unit' not in cal.provenance  # 1 Jy Sun: no flux scale
    ok = ~cal.flags.antenna.values
    assert ok.sum() > 0.9 * aa.n_ant
    # C_a G_a is one common factor per pol (diagonal gains are (antenna, X/Y))
    cg = (cal.gains.values[0] * g[:, [0, 1], [0, 1]])[ok]
    np.testing.assert_allclose(cg / cg[:1], 1, atol=1e-3)
