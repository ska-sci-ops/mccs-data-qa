"""test_resume: a calibration killed part-way resumes from the channels it solved (run_stefcal.py); the UI saves
its jobs, on every change, and queues them again (ui/jobs.py, ui/calsets.py); and a run another UI on the root
started keeps this UI out of its folder."""

import json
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
        return SimpleNamespace(provenance={}, f=aa.f[aa.idx['f']].to_value('Hz')), 0.1

    def iterate_channels_cal(aa, channels, fn):
        # As ApertureArray does: aa.f stays the whole sweep, the channel is selected by aa.idx
        cals = []
        for i in range(len(aa.f)):
            aa.idx['f'] = i
            cals.append(fn(aa))
        return SimpleNamespace(provenance={}, cals=cals)

    def write_cal(cal, path):
        Path(path).write_text(json.dumps([c.f for c in cal.cals]))

    def read_cal(path):
        return SimpleNamespace(gains=SimpleNamespace(frequency=SimpleNamespace(values=np.array(json.loads(Path(path).read_text())))))

    aa = SimpleNamespace(
        name='s8-1',
        f=np.linspace(50, 54, N_CHANNELS) * u.MHz,
        idx={'f': 0},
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
    monkeypatch.setattr(rs, 'read_cal', read_cal)
    return rs, state, aa


def test_killed_calibration_resumes_from_solved_channels(stefcal, tmp_path):
    rs, state, aa = stefcal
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
    assert json.loads(cal_path.read_text()) == aa.f.to_value('Hz').tolist()  # Each channel its own solution
    assert not partial.exists()
    assert not list(tmp_path.glob('*.tmp'))


def test_fresh_run_ignores_old_checkpoints(stefcal, tmp_path):
    rs, state, aa = stefcal
    state['kill'] = 3
    with pytest.raises(KeyboardInterrupt):
        rs._calibrate_sweep('s8-1.uvx', str(tmp_path), cal_model='sky')
    state['kill'], state['solves'] = None, 0
    rs._calibrate_sweep('s8-1.uvx', str(tmp_path), cal_model='sky')
    assert state['solves'] == N_CHANNELS


def test_reuse_recalibrates_a_cal_without_the_sweeps_channels(stefcal, tmp_path):
    """A cal written with every channel the first's (the old checkpoint bug) is solved again, not kept."""
    rs, state, aa = stefcal
    cal_path = tmp_path / 's8-1.cal'
    cal_path.write_text(json.dumps([aa.f[0].to_value('Hz')] * N_CHANNELS))
    rs._calibrate_sweep('s8-1.uvx', str(tmp_path), cal_model='sky', reuse=True)
    assert state['solves'] == N_CHANNELS
    state['solves'] = 0
    rs._calibrate_sweep('s8-1.uvx', str(tmp_path), cal_model='sky', reuse=True)
    assert state['solves'] == 0  # Now it has them, kept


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

    # Started again: empty queues
    monkeypatch.setattr(jobs, 'INTERRUPTED', [])
    monkeypatch.setattr(jobs, '_stopping', False)
    calsets.REPORTS.jobs.clear()
    jobs.load_interrupted()
    assert jobs.INTERRUPTED == [{'queue': 'reports', 'job': jobs.job_spec(job), 'running': False}]
    jobs.clear_interrupted()
    assert not jobs.INTERRUPTED and not jobs.interrupted_path().exists()


def test_queue_saved_on_every_change(queues, tmp_path, monkeypatch):
    """Not only at shutdown: a UI that crashes still offers its queued jobs when it starts again."""
    calsets, jobs = queues
    monkeypatch.setattr(jobs, '_saved', [None])
    monkeypatch.setattr(calsets.REPORTS, 'max_jobs', 0)  # Queued, not started
    job = calsets.report_job(tmp_path, 'quicklook', [], tmp_path / 'reports' / 'quicklook')
    job.by = 'DP'
    calsets.REPORTS.add(job)
    saved = json.loads(jobs.interrupted_path().read_text())
    assert saved == [{'queue': 'reports', 'job': jobs.job_spec(job), 'running': False}]
    assert saved[0]['job']['by'] == 'DP'
    calsets.REPORTS.remove(job)
    assert not jobs.interrupted_path().exists()


def test_old_interrupted_file_moves_to_this_ui(queues, tmp_path):
    calsets, jobs = queues
    entry = {'queue': 'reports', 'job': {'dir': 'x'}, 'running': True}
    (tmp_path / jobs.INTERRUPTED_NAME).write_text(json.dumps([entry]))
    jobs.load_interrupted()
    assert jobs.INTERRUPTED == [entry]
    assert jobs.interrupted_path().exists() and not (tmp_path / jobs.INTERRUPTED_NAME).exists()


def _run_json(d: Path, **meta):
    d.mkdir(parents=True, exist_ok=True)
    (d / 'run.json').write_text(json.dumps({'script': 'quicklook_aa1', 'argv': [], 'started': 1.0, 'returncode': None} | meta))


def test_run_elsewhere(queues, tmp_path):
    """A run whose run.json has no return code is going elsewhere while its process lives (this machine) or its
    run.json is fresh (another machine); else it was interrupted."""
    import os
    import subprocess

    import psutil

    calsets, jobs = queues
    d = tmp_path / 'run'
    me = psutil.Process()
    _run_json(d, host=jobs.HOST, pid=me.pid, pid_started=me.create_time())
    assert jobs.Run.load(d).status == jobs.RUNNING_ELSEWHERE

    gone = subprocess.Popen(['true'])
    gone.wait()
    _run_json(d, host=jobs.HOST, pid=gone.pid, pid_started=me.create_time())
    assert jobs.Run.load(d).status == 'interrupted'
    _run_json(d, host=jobs.HOST, pid=me.pid, pid_started=me.create_time() - 100)  # A reused PID
    assert jobs.Run.load(d).status == 'interrupted'

    _run_json(d, host='other-machine', pid=1, pid_started=1.0)
    assert jobs.Run.load(d).status == jobs.RUNNING_ELSEWHERE
    old = d.stat().st_mtime - jobs.STALE - 1
    os.utime(d / 'run.json', (old, old))
    assert jobs.Run.load(d).status == 'interrupted'
    _run_json(d)  # From before run.json named its process
    assert jobs.Run.load(d).status == 'interrupted'


def test_run_elsewhere_blocks_its_folder(queues, tmp_path):
    import psutil

    calsets, jobs = queues
    (tmp_path / calsets.SET_YAML).write_text('{}')
    job = calsets.report_job(tmp_path, 'quicklook', [])
    assert calsets.run_now_blocked(job) == ''
    me = psutil.Process()
    _run_json(job.dir, host=jobs.HOST, pid=me.pid, pid_started=me.create_time())
    assert 'Another UI' in calsets.run_now_blocked(job)
    assert 'Another UI' in calsets.set_in_use(tmp_path)
    assert calsets.batch_state(tmp_path, 'quicklook', {}, [])[0] == 'It is already queued or running.'
