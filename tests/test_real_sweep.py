"""test_real_sweep: end to end on a real station sweep cut by tests/make_fixture.py. Calibrates on the Sun, kills
and resumes a calibration, and fits delays, with the real ApertureArray and StefCal that the fakes in test_resume.py
stand in for.

Skipped unless tests/data/sweep.uvx exists, or MCCS_SWEEP_FIXTURE names another small sweep.
"""

import os
from pathlib import Path

import numpy as np
import pytest
from mccs_data_qa.reports import run_stefcal as rs
from mccs_data_qa.reports.delay_fit_report import COMPARED, delay_fit_summary, run_delay_fits
from mccs_data_qa.reports.report import SUN_MIN_BASELINE, read_station

from ska_ost_low_uv.io import read_cal

FIXTURE = Path(os.environ.get('MCCS_SWEEP_FIXTURE', Path(__file__).parent / 'data' / 'sweep.uvx'))
pytestmark = pytest.mark.skipif(not FIXTURE.exists(), reason=f'No {FIXTURE}: make one with tests/make_fixture.py')


def calibrate(outdir, reuse=False) -> str:
    return rs._calibrate_sweep(
        str(FIXTURE), str(outdir), cal_model='sun', leakage='none', min_baseline=SUN_MIN_BASELINE, reuse=reuse
    )


@pytest.fixture(scope='module')
def fresh_cal(tmp_path_factory) -> str:
    """One uninterrupted calibration, shared by the tests."""
    return calibrate(tmp_path_factory.mktemp('fresh'))


def test_cal_has_each_channel(fresh_cal):
    """The cal has the sweep's frequencies, and each solved channel its own gains."""
    cal = read_cal(fresh_cal)
    np.testing.assert_allclose(cal.gains.frequency.values, read_station(str(FIXTURE)).data.frequency.values)
    g = cal.gains.values[~cal.flags.channel.values]
    assert len(g) >= 3, 'Too few channels solved to test anything'
    assert len({gi.tobytes() for gi in g}) == len(g)


def test_killed_calibration_resumes_to_the_same_cal(fresh_cal, tmp_path, monkeypatch):
    """Killed at the third channel then resumed, the cal matches the uninterrupted one."""
    real, calls = rs.calibrate_channel, []

    def killed_at_third(*args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return real(*args, **kwargs)

    monkeypatch.setattr(rs, 'calibrate_channel', killed_at_third)
    with pytest.raises(KeyboardInterrupt):
        calibrate(tmp_path)
    monkeypatch.setattr(rs, 'calibrate_channel', real)

    resumed, fresh = read_cal(calibrate(tmp_path, reuse=True)), read_cal(fresh_cal)
    np.testing.assert_array_equal(resumed.gains.frequency.values, fresh.gains.frequency.values)
    np.testing.assert_array_equal(resumed.flags.channel.values, fresh.flags.channel.values)
    np.testing.assert_allclose(resumed.gains.values, fresh.gains.values, rtol=1e-5, atol=1e-7)


def test_delay_fit_on_real_cal(fresh_cal, tmp_path):
    """Delay fit runs on the cal and fits most antennas."""
    fit = next(iter(run_delay_fits([fresh_cal], tmp_path).values()))['fit']
    ok = ~fit['flags']
    assert ok.mean() > 0.5, f'Only {ok.sum()} of {ok.size} antenna-pols fitted'
    assert np.isfinite(fit['delay_ns'][ok]).all()


def test_delay_compare_records_runs(fresh_cal, tmp_path):
    """A comparison page records the runs it compares, for the batch's staleness check; a single run's doesn't."""
    import json

    fitdir, outdir = tmp_path / 'delay_fit', tmp_path / 'delay_compare'
    for run in ('r1', 'r2'):
        (fitdir / run).mkdir(parents=True)
        run_delay_fits([fresh_cal], fitdir / run)
    assert delay_fit_summary(fitdir, outdir, compare=True, runs=['r2', 'r1']) == outdir / 'index.html'
    assert json.loads((outdir / COMPARED).read_text()) == {'runs': ['r2', 'r1']}

    delay_fit_summary(fitdir, outdir, compare=True, runs=['r1'])  # Redirects to r1's page
    assert not (outdir / COMPARED).exists()
