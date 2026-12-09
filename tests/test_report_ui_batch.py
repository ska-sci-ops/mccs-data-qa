"""test_report_ui_batch: which sets a batch of one report can be queued on, in mccs_data_qa/reports/ui/calsets.py."""

import pytest
import yaml


@pytest.fixture
def ui(monkeypatch):
    pytest.importorskip('nicegui')
    pytest.importorskip('mccs_data_qa.reports.report')
    from mccs_data_qa.reports.ui import calsets

    monkeypatch.setattr(calsets.REPORTS, 'jobs', [])
    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    return calsets


def make_set(ui, root, name, cal_runs=(), day='Day'):
    s = root / name
    s.mkdir()
    (s / ui.SET_YAML).write_text(yaml.safe_dump({'set_details': [{'Day/Night (AWST)': day}]}))
    for run in cal_runs:
        d = ui.report_dir(s, 'calibration') / run
        d.mkdir(parents=True)
        (d / 's8-1.cal').touch()
    return s


def test_cal_paths(ui, tmp_path):
    assert ui.cal_paths(tmp_path, ['run1', 'delay_fit/run1']) == [
        tmp_path / 'reports' / 'calibration' / 'run1',
        tmp_path / 'reports' / 'delay_fit' / 'run1',
    ]


def test_batch_state(ui, tmp_path):
    a = make_set(ui, tmp_path, 'a', ['run1'])
    b = make_set(ui, tmp_path, 'b', ['run2'])
    c = make_set(ui, tmp_path, 'c')
    night = make_set(ui, tmp_path, 'night', day='Night')

    assert ui.batch_state(a, 'delay_fit', {}, ['run1']) == ('', False, '')
    assert ui.batch_state(a, 'delay_fit', {}, []) == ('No calibration run picked.', False, '')
    assert ui.batch_state(b, 'delay_fit', {}, ['run1']) == ('No calibration run run1.', False, '')
    assert ui.batch_state(c, 'delay_fit', {}, ['run1'])[0].startswith('Needs a calibration run')
    assert ui.batch_state(night, 'holo_suncal', {}, [])[0].startswith('Night-time data')

    # An existing report is overwritten
    (ui.report_dir(a, 'delay_fit') / 'index.html').parent.mkdir(parents=True)
    (ui.report_dir(a, 'delay_fit') / 'index.html').touch()
    assert ui.batch_state(a, 'delay_fit', {}, ['run1']) == ('', True, '')

    # A calibration run queued earlier in a batch counts; the run itself can't be queued twice
    job = ui.report_job(b, 'calibration', [], ui.report_dir(b, 'calibration') / 'run1')
    ui.REPORTS.jobs.append(job)
    assert ui.batch_state(b, 'delay_fit', {}, ['run1']) == ('', False, '')
    ui.REPORTS.jobs.append(ui.report_job(a, 'delay_fit', [], ui.run_dir(a, 'delay_fit')))
    assert ui.batch_state(a, 'delay_fit', {}, ['run1']) == ('Already queued or running.', True, '')


def test_fit_picks(ui, tmp_path):
    """Refit all reads every calibration run, Fit new those without a delay fit; a comparison waits for fits."""
    a = make_set(ui, tmp_path, 'a', ['run1', 'run2'])
    cal = ui.report_dir(a, 'calibration')
    assert set(ui.cal_paths(a, [ui.FIT_ALL])) == {cal / 'run1', cal / 'run2'}
    assert ui.unavailable(a, 'delay_compare') == 'Needs delay fits: run Delay fit first.'

    fit = ui.report_dir(a, 'delay_fit') / 'run1'
    fit.mkdir(parents=True)
    (fit / 's8-1_delay.cal').touch()
    assert ui.cal_paths(a, [ui.FIT_NEW]) == [cal / 'run2']
    assert not ui.unavailable(a, 'delay_compare')

    (ui.report_dir(a, 'delay_fit') / 'run2').mkdir()
    (ui.report_dir(a, 'delay_fit') / 'run2' / 's8-1_delay.cal').touch()
    assert ui.cal_paths(a, [ui.FIT_NEW]) == []
    assert ui.form_error(a, 'delay_fit', [], []) == 'no calibration run to fit'

    # A comparison waits for a queued delay fit of its set
    compare = ui.report_job(a, 'delay_compare', [])
    assert ui.cal_ready(compare)
    ui.REPORTS.jobs.append(ui.report_job(a, 'delay_fit', [], caldirs=[cal / 'run1']))
    assert not ui.cal_ready(compare)


def test_fit_skips_failed_cal(ui, tmp_path):
    """Delay fit won't read a calibration run marked QA fail, unless it is being run again."""
    import json

    a = make_set(ui, tmp_path, 'a', ['good', 'bad'])
    cal = ui.report_dir(a, 'calibration')
    (cal / 'bad' / 'run.json').write_text(json.dumps({'started': 1.0}))
    (cal / 'bad' / 'qa.json').write_text(json.dumps({'status': 'fail', 'run_started': 1.0}))

    assert ui.cal_paths(a, [ui.FIT_ALL]) == [cal / 'good']
    assert ui.cal_paths(a, [ui.FIT_NEW]) == [cal / 'good']
    assert ui.form_error(a, 'delay_fit', [], [cal / 'bad']) == 'calibration run bad failed QA'
    assert ui.batch_state(a, 'delay_fit', {}, ['bad']) == ('Calibration run bad failed QA.', False, '')
    assert ui.batch_state(a, 'delay_fit', {}, ['good']) == ('', False, '')

    # Queued again, it will be fittable
    ui.REPORTS.jobs.append(ui.report_job(a, 'calibration', [], cal / 'bad'))
    assert set(ui.cal_paths(a, [ui.FIT_ALL])) == {cal / 'good', cal / 'bad'}


def test_batch_redoes_unfinished(ui, tmp_path):
    """A run killed part-way (e.g. before resume was saved) is redone by a batch, and not read by one."""
    import json

    a = make_set(ui, tmp_path, 'a', ['good', 'cut'])
    cal = ui.report_dir(a, 'calibration')
    (cal / 'good' / 'run.json').write_text(json.dumps({'script': 'run_stefcal', 'argv': [], 'started': 1.0, 'returncode': 0}))
    # Killed before the old run's report was replaced: its index.html is still there
    (cal / 'cut' / 'index.html').touch()
    (cal / 'cut' / 'run.json').write_text(json.dumps({'script': 'run_stefcal', 'argv': [], 'started': 1.0, 'returncode': -9}))
    assert ui.unfinished(cal / 'good') == ''
    assert ui.unfinished(cal / 'cut') == 'failed (-9)'
    assert ui.fit_runs(a) == [cal / 'good']

    fit = ui.run_dir(a, 'delay_fit')
    fit.mkdir(parents=True)
    (fit / 'run.json').write_text(json.dumps({'script': 'delay_fit_report', 'argv': [], 'started': 1.0, 'returncode': None}))
    assert ui.batch_state(a, 'delay_fit', {}, ['good']) == ('', False, 'interrupted')
    assert ui.batch_state(a, 'delay_fit', {}, ['cut']) == ('Calibration run cut (failed (-9)) did not finish.', False, 'interrupted')

    # Queued again, it will be readable
    ui.REPORTS.jobs.append(ui.report_job(a, 'calibration', [], cal / 'cut'))
    assert ui.batch_state(a, 'delay_fit', {}, ['cut']) == ('', False, 'interrupted')


def write_run(d, started, report=True):
    """A run folder as the UI leaves it: run.json, and index.html if it finished."""
    import json

    d.mkdir(parents=True)
    (d / 'run.json').write_text(json.dumps({'script': 'holo_suncal', 'argv': [], 'started': started, 'returncode': 0}))
    if report:
        (d / 'index.html').touch()


def test_holo_runs(ui, tmp_path):
    s = make_set(ui, tmp_path, 's', ['sky_leakage'])  # A calibration run, not a holography one
    assert ui.holo_runs(s) == []
    cal = ui.report_dir(s, 'holo_suncal')
    write_run(cal / 'sun-holography', 1.0)
    write_run(cal / 'sun-holography_eep-feko', 2.0)
    assert [d.name for d in ui.holo_runs(s)] == ['sun-holography_eep-feko', 'sun-holography']


def test_shown_dir_falls_back_to_another_holo_run(ui, tmp_path):
    """A set run only with --eep eep-feko: the Report button and folder icon open that run, not 'not run yet'."""
    from types import SimpleNamespace

    from mccs_data_qa.reports.ui.report_page import ReportPage

    s = make_set(ui, tmp_path, 's')
    feko = ui.report_dir(s, 'holo_suncal') / 'sun-holography_eep-feko'
    write_run(feko, 1.0)
    holo, delay = SimpleNamespace(name='holo_suncal'), SimpleNamespace(name='delay_fit')
    page = SimpleNamespace(
        queue=ui.REPORTS,
        has_report=ui.has_report,
        task_runs=lambda item, task: ui.holo_runs(item) if task.name == 'holo_suncal' else [],
    )
    base = ui.run_dir(s, 'holo_suncal')  # The default --eep none folder, never run
    assert ReportPage.shown_dir(page, s, holo, base) == feko
    assert ui.run_for(feko, 'holo_suncal').status == 'done'
    # The options' own run wins once it exists
    write_run(base, 2.0)
    assert ReportPage.shown_dir(page, s, holo, base) == base
    # A task with one folder keeps it, run or not
    fit = ui.run_dir(s, 'delay_fit')
    assert ReportPage.shown_dir(page, s, delay, fit) == fit
