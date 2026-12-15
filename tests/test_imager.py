"""test_imager: the report UI's Imager back end (imager.py) on the real sweep fixture: channel snapping, every
projection and polarisation view drawn to PNG, the image cache, and forgetting a set."""

import os
from pathlib import Path

import numpy as np
import pytest

FIXTURE = Path(os.environ.get('MCCS_SWEEP_FIXTURE', Path(__file__).parent / 'data' / 'sweep.uvx'))
pytestmark = pytest.mark.skipif(not FIXTURE.exists(), reason=f'no sweep fixture at {FIXTURE}')

imager = pytest.importorskip('mccs_data_qa.reports.ui.imager')
plt = pytest.importorskip('matplotlib.pyplot')

PNG = b'\x89PNG\r\n\x1a\n'


@pytest.fixture(scope='module')
def set_dir(tmp_path_factory):
    """A set of one station: a link to the fixture and a yaml naming it."""
    d = tmp_path_factory.mktemp('sets') / 'set_test'
    d.mkdir()
    (d / 'eb-test_s8-1_sweep.uvx').symlink_to(FIXTURE.resolve())
    (d / 'calibration_set.yaml').write_text(
        'set_id: 1\nfilelist:\n  - {station_id: s8-1, file: eb-test_s8-1_sweep.uvx}\n'
    )
    yield d
    imager.clear()


def test_channels(set_dir):
    freqs = imager.frequencies_mhz(imager.stations(set_dir)['s8-1'])
    assert len(freqs) > 1 and np.all(np.diff(freqs) > 0)
    assert imager.nearest_channel(freqs, freqs[2] + 0.4 * imager.channel_step(freqs)) == 2
    assert imager.nearest_channel(freqs, 0) == 0
    assert imager.nearest_channel(freqs, 1e6) == len(freqs) - 1


def test_no_cal_runs(set_dir):
    assert imager.cal_choices(set_dir, 's8-1') == []
    assert imager.default_cal([('old', True), ('new', False)]) == 'old'
    assert imager.default_cal([('new', False)]) is None


@pytest.mark.parametrize('projection', ['orth', 'healpix'])
def test_every_view_draws(set_dir, projection):
    fig = plt.figure()
    try:
        freqs = imager.frequencies_mhz(imager.stations(set_dir)['s8-1'])
        for view in imager.VIEWS:
            s = imager.Settings('s8-1', None, float(freqs[1]), projection, view, n_pix=64, n_side=16)
            r = imager.render(fig, set_dir, s)
            assert r.channel == 1 and r.f_mhz == pytest.approx(freqs[1])
            assert len(fig.axes) >= (4 if imager.VIEWS[view][2] else 1)
            assert imager.png_bytes(fig, dpi=40).startswith(PNG)
            # The image is made once per projection; the other views only redraw it
            assert r.imaged == (view == 'I')
    finally:
        plt.close(fig)


def test_stage_and_forget(set_dir):
    s = imager.Settings('s8-1', None, 0.0, 'orth', 'I', n_pix=64)
    fig = plt.figure()
    try:
        imager.render(fig, set_dir, s)
        assert imager.stage(set_dir, s) == 'draw'
        assert imager.stage(set_dir, imager.Settings('s8-1', None, 1e6, 'orth', 'I', n_pix=64)) == 'image'
        imager.forget(set_dir)
        assert imager.stage(set_dir, s) == 'load'
    finally:
        plt.close(fig)


def test_png_name():
    s = imager.Settings('s8-1', 'sun-gsm16', 160.0, 'healpix', 'stokes4')
    assert imager.png_name('set_x', s, 160.15625) == 'set_x_s8-1_160.156MHz_sun-gsm16_healpix_stokes4.png'
    assert 'nocal' in imager.png_name('set_x', imager.Settings('s8-1'), 160.0)
