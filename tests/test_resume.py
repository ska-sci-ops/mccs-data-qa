"""test_resume: a calibration killed part-way resumes from the channels it solved (run_stefcal.py), and the UI
saves the jobs it interrupts and queues them again (ui/jobs.py, ui/calsets.py)."""

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

N_CHANNELS = 5


@pytest.fixture
def stefcal(monkeypatch):
    """run_stefcal with the station file, solver and cal file faked: each channel solve is counted, and the solve
    numbered `kill` raises, as if the run were killed there."""
    pytest.importorskip('mccs_data_qa.reports.report')
    from astropy import units as u

    from mccs_data_qa.reports import run_stefcal as rs

    state = {'solves': 0, 'kill': None}

    def calibrate_channel(aa, *args):
        if state['solves'] + 1 == state['kill']:
            raise KeyboardInterrupt
        state['solves'] += 1
        return SimpleNamespace(provenance={}, f=aa.f), 0.1

    def iterate_channels_cal(aa, channels, fn):
        return SimpleNamespace(provenance={}, cals=[fn(SimpleNamespace(f=f)) for f in aa.f])

    def write_cal(cal, path):
        Path(path).write_text(str(len(cal.cals)))

    aa = SimpleNamespace(
        name='s8-1',
        f=np.linspace(50, 54, N_CHANNELS) * u.MHz,
        set_task_verbosity=lambda v: None,
        calibration=SimpleNamespace(flagging=SimpleNamespace(channel_flags=None)),
    )
    monkeypatch.setattr(rs, 'read_station', lambda fn, ignore: None)
    monkeypatch.setattr(rs, 'ApertureArray', lambda uvx: aa)
    monkeypatch.setattr(rs, 'calibrate_channel', calibrate_channel)
    monkeypatch.setattr(rs, 'iterate_channels_cal', iterate_channels_cal)
    monkeypatch.setattr(rs, '_flagged_channels', lambda aa: np.zeros(N_CHANNELS, bool))
    monkeypatch.setattr(rs, 'calibrate_sweep', lambda aa, calibrate, flag_freqs: calibrate(aa, None))
    monkeypatch.setattr(rs, 'write_cal', write_cal)
    return rs, state


def test_killed_calibration_resumes_from_solved_channels(stefcal, tmp_path):
    rs, state = stefcal
    cal_path = tmp_path / 's8-1.cal'
    partial = tmp_path / '.s8-1.partial'

    state['kill'] = 3
    with pytest.raises(KeyboardInterrupt):
        rs._calibrate_sweep('s8-1.uvx', str(tmp_path), cal_model='sky')
    assert state['solves'] == 2
    assert len(list(partial.glob('*.pkl'))) == 2
    assert not list(partial.glob('*.tmp'))
    assert not cal_path.exists()

    state['kill'] = None
    rs._calibrate_sweep('s8-1.uvx', str(tmp_path), cal_model='sky', reuse=True)
    assert state['solves'] == N_CHANNELS  # Only the 3 left were solved
    assert cal_path.read_text() == str(N_CHANNELS)
    assert not partial.exists()
    assert not list(tmp_path.glob('*.tmp'))


def test_fresh_run_ignores_old_checkpoints(stefcal, tmp_path):
    rs, state = stefcal
    state['kill'] = 3
    with pytest.raises(KeyboardInterrupt):
        rs._calibrate_sweep('s8-1.uvx', str(tmp_path), cal_model='sky')
    state['kill'], state['solves'] = None, 0
    rs._calibrate_sweep('s8-1.uvx', str(tmp_path), cal_model='sky')
    assert state['solves'] == N_CHANNELS


@pytest.fixture
def queues(monkeypatch, tmp_path):
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets, jobs

    for q in (calsets.REPORTS, calsets.TOOLS):
        monkeypatch.setattr(q, 'jobs', [])
        monkeypatch.setattr(q, 'runs', {})
    monkeypatch.setattr(jobs, 'HISTORY', tmp_path / jobs.HISTORY_NAME)
    monkeypatch.setattr(jobs, 'INTERRUPTED', [])
    monkeypatch.setattr(jobs, '_stopping', False)
    return calsets, jobs


def test_job_spec_round_trip_resumes_calibration(queues, tmp_path):
    calsets, jobs = queues
    job = calsets.report_job(tmp_path, 'calibration', ['--cal-model=sky'], tmp_path / 'run1')
    back = calsets.job_from_spec(jobs.job_spec(job))
    assert isinstance(back, calsets.ReportJob)
    assert (back.dir, back.set, back.name) == (job.dir, job.set, job.name)
    assert back.argv == ['--cal-model=sky', '--reuse-cal']
    assert calsets.job_from_spec(jobs.job_spec(back)).argv == back.argv  # Added once

    fit = calsets.report_job(tmp_path, 'delay_fit', [], caldirs=[tmp_path / 'cal' / 'run1'])
    back = calsets.job_from_spec(jobs.job_spec(fit))
    assert back.argv == [] and back.caldirs == fit.caldirs


def test_shutdown_saves_queued_jobs_for_startup(queues, tmp_path, monkeypatch):
    calsets, jobs = queues
    job = calsets.report_job(tmp_path, 'calibration', ['--cal-model=sky'], tmp_path / 'run1')
    calsets.REPORTS.jobs.append(job)
    jobs.stop_all()
    assert jobs.interrupted_path().exists()

    monkeypatch.setattr(jobs, 'INTERRUPTED', [])
    jobs.load_interrupted()
    assert jobs.INTERRUPTED == [{'queue': 'reports', 'job': jobs.job_spec(job), 'running': False}]
    jobs.clear_interrupted()
    assert not jobs.INTERRUPTED and not jobs.interrupted_path().exists()
