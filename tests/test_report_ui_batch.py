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
    assert ui.batch_state(a, 'delay_fit', {}, []) == ('No calibration run is picked.', False, '')
    assert ui.batch_state(b, 'delay_fit', {}, ['run1']) == ('The set has no calibration run run1.', False, '')
    assert ui.batch_state(c, 'delay_fit', {}, ['run1'])[0].startswith('This needs a calibration run')
    assert ui.batch_state(night, 'holo_suncal', {}, [])[0].startswith('The data were taken at night')

    # An existing report is overwritten
    (ui.report_dir(a, 'delay_fit') / 'index.html').parent.mkdir(parents=True)
    (ui.report_dir(a, 'delay_fit') / 'index.html').touch()
    assert ui.batch_state(a, 'delay_fit', {}, ['run1']) == ('', True, '')

    # A calibration run queued earlier in a batch counts; the run itself can't be queued twice
    job = ui.report_job(b, 'calibration', [], ui.report_dir(b, 'calibration') / 'run1')
    ui.REPORTS.jobs.append(job)
    assert ui.batch_state(b, 'delay_fit', {}, ['run1']) == ('', False, '')
    ui.REPORTS.jobs.append(ui.report_job(a, 'delay_fit', [], ui.run_dir(a, 'delay_fit')))
    assert ui.batch_state(a, 'delay_fit', {}, ['run1']) == ('It is already queued or running.', True, '')


def test_fit_picks(ui, tmp_path):
    """Refit all reads every calibration run, Fit new those without a delay fit."""
    a = make_set(ui, tmp_path, 'a', ['run1', 'run2'])
    cal = ui.report_dir(a, 'calibration')
    assert set(ui.cal_paths(a, [ui.FIT_ALL])) == {cal / 'run1', cal / 'run2'}

    fit = ui.report_dir(a, 'delay_fit') / 'run1'
    fit.mkdir(parents=True)
    (fit / 's8-1_delay.cal').touch()
    assert ui.cal_paths(a, [ui.FIT_NEW]) == [cal / 'run2']

    (ui.report_dir(a, 'delay_fit') / 'run2').mkdir()
    (ui.report_dir(a, 'delay_fit') / 'run2' / 's8-1_delay.cal').touch()
    assert ui.cal_paths(a, [ui.FIT_NEW]) == []
    assert ui.form_error(a, 'delay_fit', [], []) == 'there is no calibration run to fit'


def test_compare_picks(ui, tmp_path):
    """A comparison reads two or more picked calibration runs, whether or not they have a delay fit yet."""
    one = make_set(ui, tmp_path, 'one', ['run1'])
    assert ui.unavailable(one, 'delay_compare') == 'This needs two or more calibration runs to compare.'

    a = make_set(ui, tmp_path, 'a', ['run1', 'run2'])
    cal, fits = ui.report_dir(a, 'calibration'), ui.report_dir(a, 'delay_fit')
    assert not ui.unavailable(a, 'delay_compare')  # Neither run has a delay fit: the comparison fits them
    assert ui.form_error(a, 'delay_compare', [], [cal / 'run1']) == 'pick two or more calibration runs to compare'
    assert ui.batch_state(a, 'delay_compare', {}, ['run1'])[0] == 'Pick two or more calibration runs.'
    assert ui.batch_state(a, 'delay_compare', {}, ['run1', 'run2'])[0] == ''

    # The script gets the picked calibration runs, and where their delay fits are (or go)
    compare = ui.report_job(a, 'delay_compare', [], caldirs=[cal / 'run1', cal / 'run2'])
    argv = compare.command_argv()
    assert f'--fitdir={fits}' in argv
    assert argv[argv.index('--caldir') + 1 :] == [str(cal / 'run1'), str(cal / 'run2')]
    from mccs_data_qa.reports.ui.argparse_form import load_parser
    from mccs_data_qa.reports.ui.jobs import module_of

    load_parser(module_of(ui.SCRIPTS['delay_compare']))  # The script parses this argv: no error
    assert ui.form_error(a, 'delay_compare', [], compare.caldirs) == ''

    # It waits for a queued delay fit or calibration of a picked run, but not of another run, nor for itself
    ui.REPORTS.jobs.append(compare)
    assert ui.cal_ready(compare)
    other = ui.report_job(a, 'delay_fit', [], caldirs=[cal / 'run3'])
    ui.REPORTS.jobs.append(other)
    assert ui.cal_ready(compare)
    ui.REPORTS.jobs.append(ui.report_job(a, 'delay_fit', [], caldirs=[cal / 'run1']))
    assert not ui.cal_ready(compare)
    ui.REPORTS.jobs[-1:] = [ui.report_job(a, 'calibration', [], cal / 'run2')]
    assert not ui.cal_ready(compare)


def test_compare_blocks_delay_fit_of_its_runs(ui, tmp_path):
    """A delay fit can't start while a comparison that may write the same fits is running, and vice versa."""
    from mccs_data_qa.reports.ui import jobs

    a = make_set(ui, tmp_path, 'a', ['run1', 'run2', 'run3'])
    cal = ui.report_dir(a, 'calibration')
    compare = ui.report_job(a, 'delay_compare', [], caldirs=[cal / 'run1', cal / 'run2'])
    live = jobs.Run(compare.dir, compare.script, [], 0.0, live=True, job=jobs.job_spec(compare))
    ui.REPORTS.runs[compare.dir] = live
    assert ui.run_now_blocked(ui.report_job(a, 'delay_fit', [], caldirs=[cal / 'run1'])) == (
        'A running report uses its folders'
    )
    assert ui.run_now_blocked(ui.report_job(a, 'delay_fit', [], caldirs=[cal / 'run3'])) == ''

    live.live = False
    fit = ui.report_job(a, 'delay_fit', [], caldirs=[cal / 'run3'])
    ui.REPORTS.runs[fit.dir] = jobs.Run(fit.dir, fit.script, [], 0.0, live=True, job=jobs.job_spec(fit))
    assert ui.run_now_blocked(compare) == 'A running report uses its folders'  # A live delay fit holds delay_fit/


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


def test_batch_compare_all(ui, tmp_path):
    """A batch of Compare all reads each set's own calibration runs, and ticks only sets whose comparison lacks some."""
    import json
    import os

    a = make_set(ui, tmp_path, 'a', ['run1', 'run2'])
    b = make_set(ui, tmp_path, 'b', ['x', 'y', 'z'])
    one = make_set(ui, tmp_path, 'one', ['run1'])
    cal = ui.report_dir(a, 'calibration')
    # Never compared: ticked, nothing to overwrite
    assert ui.batch_state(a, 'delay_compare', {}, [ui.FIT_ALL]) == ('', False, '')
    assert ui.batch_state(b, 'delay_compare', {}, [ui.FIT_ALL]) == ('', False, '')
    assert ui.batch_state(one, 'delay_compare', {}, [ui.FIT_ALL])[0] == 'This needs two or more calibration runs to compare.'
    assert set(ui.cal_paths(b, [ui.FIT_ALL])) == {ui.report_dir(b, 'calibration') / n for n in 'xyz'}

    # Compared both runs since they were calibrated: up to date, so unticked
    d = ui.run_dir(a, 'delay_compare')
    d.mkdir(parents=True)
    (d / 'index.html').touch()
    (d / 'compared.json').write_text(json.dumps({'runs': ['run1', 'run2']}))
    old = (d / 'index.html').stat().st_mtime - 100
    for run in ('run1', 'run2'):
        os.utime(cal / run / 's8-1.cal', (old, old))
    ui.disk_changed()
    assert ui.batch_state(a, 'delay_compare', {}, [ui.FIT_ALL]) == ('', True, '')

    # A new calibration run, and run1 calibrated again since: needs redoing
    (cal / 'run3').mkdir()
    (cal / 'run3' / 's8-1.cal').touch()
    os.utime(cal / 'run1' / 's8-1.cal', None)
    os.utime(d / 'index.html', (old + 50, old + 50))
    ui.disk_changed()
    assert ui.batch_state(a, 'delay_compare', {}, [ui.FIT_ALL]) == ('', True, 'new run3; changed run1')

    # A refitted delay fit counts too, and a run deleted since is listed as gone
    os.utime(cal / 'run1' / 's8-1.cal', (old, old))
    (d / 'compared.json').write_text(json.dumps({'runs': ['run1', 'run2', 'run3', 'old']}))
    fit = ui.report_dir(a, 'delay_fit') / 'run2'
    fit.mkdir(parents=True)
    (fit / 's8-1_delay.cal').touch()
    ui.disk_changed()
    assert ui.compare_stale(a, ui.cal_paths(a, [ui.FIT_ALL])) == 'changed run2, run3; gone old'

    # A comparison from before compared.json: the runs its UI run was queued with
    (d / 'compared.json').unlink()
    (d / 'run.json').write_text(json.dumps({
        'script': 'delay_compare', 'argv': [], 'started': 1.0, 'returncode': 0,
        'job': {'caldirs': [str(cal / 'run1'), str(cal / 'run2')]},
    }))
    ui.disk_changed()
    assert ui.compared_runs(d) == ['run1', 'run2']
    (d / 'run.json').unlink()
    ui.disk_changed()
    assert ui.compare_stale(a, ui.cal_paths(a, [ui.FIT_ALL])) == 'runs compared unknown'


def test_batch_fit_new(ui, tmp_path):
    """A batch of Fit new reads each set's runs without a delay fit, and skips sets that have none."""
    a = make_set(ui, tmp_path, 'a', ['run1', 'run2'])
    fit = ui.report_dir(a, 'delay_fit') / 'run1'
    fit.mkdir(parents=True)
    (fit / 's8-1_delay.cal').touch()
    (fit.parent / 'index.html').touch()
    # Adds run2's fit to the delay fit page, which isn't an overwrite
    assert ui.batch_state(a, 'delay_fit', {}, [ui.FIT_NEW]) == ('', False, '')
    assert ui.batch_state(a, 'delay_fit', {}, [ui.FIT_ALL]) == ('', True, '')

    (fit.parent / 'run2').mkdir()
    (fit.parent / 'run2' / 's8-1_delay.cal').touch()
    ui.disk_changed()
    assert ui.batch_state(a, 'delay_fit', {}, [ui.FIT_NEW])[0] == 'Every calibration run has a delay fit.'
