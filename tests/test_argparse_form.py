"""test_argparse_form: argparse parsers as form fields, for mccs_data_qa/reports/ui/calsets.py."""

import argparse
import importlib
import os
from pathlib import Path

import h5py
import numpy as np
import pytest
import yaml
from ska_ost_low_uv.postx.aeps.eep_models import EEP_DIR_ENV

from mccs_data_qa.reports.ui.argparse_form import (
    argv_error,
    build_argv,
    default_values,
    form_fields,
    hidden_dests,
    missing_required,
)

SCRIPT_NAMES = ('run_stefcal', 'quicklook_aa1', 'station_sensitivity', 'delay_fit_report', 'holo_suncal')


def _toy_parser():
    p = argparse.ArgumentParser()
    p.add_argument('cal_files', nargs='+', help='Cal files, default %(default)s')
    p.add_argument('--n', type=int, default=4)
    p.add_argument('--x', type=float, default=None)
    p.add_argument('--name', default='a')
    p.add_argument('--sky', choices=['gsm16', 'lfsm'], default='gsm16')
    p.add_argument('--steps', nargs='+', choices=['cal', 'plot'], default=['cal', 'plot'])
    p.add_argument('--uvx', nargs='*', default=[])
    p.add_argument('--no-sun', action='store_true')
    return p


def test_form_fields_kinds():
    """Each argparse argument type maps to its form field kind."""
    fields = {f.dest: f for f in form_fields(_toy_parser())}
    kinds = {k: f.kind for k, f in fields.items()}
    assert kinds == {
        'cal_files': 'list',
        'n': 'number',
        'x': 'number',
        'name': 'text',
        'sky': 'select',
        'steps': 'multiselect',
        'uvx': 'list',
        'no_sun': 'switch',
    }
    assert fields['cal_files'].flag is None and fields['cal_files'].required
    assert fields['n'].flag == '--n' and not fields['n'].required
    assert 'default None' in fields['cal_files'].help


def test_build_argv_defaults_and_changes():
    """Defaults add no options; changed values are emitted and parse back, with quoting."""
    p = _toy_parser()
    fields = form_fields(p)
    values = default_values(fields)
    assert missing_required(fields, values) == ['cal_files']

    values['cal_files'] = 'a.cal "b c.cal"'
    assert build_argv(fields, values) == ['a.cal', 'b c.cal']

    values |= {
        'n': 5.0,
        'x': -1.5,
        'name': '-odd',
        'sky': 'lfsm',
        'steps': ['cal'],
        'uvx': 'u1 u2',
        'no_sun': True,
    }
    argv = build_argv(fields, values)
    assert argv[:2] == ['a.cal', 'b c.cal']
    args = p.parse_args(argv)
    assert (args.n, args.x, args.name, args.sky) == (5, -1.5, '-odd', 'lfsm')
    assert (args.steps, args.uvx, args.no_sun) == (['cal'], ['u1', 'u2'], True)

    values |= {'uvx': ''}
    assert '--uvx' not in build_argv(fields, values)


def test_argv_error():
    """argv_error() returns argparse's message instead of exiting, and leaves the parser's own error() alone."""
    p = _toy_parser()
    assert argv_error(p, ['a.cal', '--n=4', '--sky=lfsm']) == ''
    assert 'invalid int value' in argv_error(p, ['a.cal', '--n=x'])
    assert 'invalid choice' in argv_error(p, ['a.cal', '--sky=nope'])
    assert 'required' in argv_error(p, [])
    assert 'unrecognized' in argv_error(p, ['a.cal', '--bogus'])
    with pytest.raises(SystemExit):
        p.parse_args(['a.cal', '--n=x'])


def test_report_ui_form_error(tmp_path):
    """The UI's pre-launch check passes default options and catches a bad one, with the set's arguments added."""
    from mccs_data_qa.reports.ui import calsets

    from mccs_data_qa.reports.ui.argparse_form import load_parser
    from mccs_data_qa.reports.ui.jobs import module_of

    load_parser(module_of(calsets.SCRIPTS['quicklook']))
    assert calsets.form_error(tmp_path, 'quicklook', [], []) == ''
    assert calsets.form_error(tmp_path, 'quicklook', ['--bogus'], []) != ''


@pytest.mark.parametrize('name', SCRIPT_NAMES)
def test_real_parsers_roundtrip(name):
    """Default values give the parser's own defaults, and each field set alone parses back to what was set."""
    parser = pytest.importorskip(f'mccs_data_qa.reports.{name}').build_parser()
    fields = form_fields(parser)
    base = default_values(fields)
    required = {f.dest: 'x.cal' for f in fields if f.required}
    base |= required
    expected = vars(parser.parse_args(build_argv(fields, base)))
    for f in fields:
        if f.dest not in required:
            assert expected[f.dest] == f.default, f.dest

    for f in fields:
        values = dict(base)
        if f.kind == 'switch':
            values[f.dest] = not f.default
            want = not f.default
        elif f.kind == 'select':
            want = next((c for c in f.choices if c != f.default), None)
            if want is None:  # One choice, e.g. --mccs-eep without $POSTX_EEP_DIR
                continue
            values[f.dest] = want
        elif f.kind == 'multiselect':
            want = f.choices[:1]
            values[f.dest] = want
        elif f.kind == 'number':
            want = 7 if f.type is int else 7.5
            values[f.dest] = want
        elif f.kind == 'list':
            want = ['p', 'q']
            values[f.dest] = 'p q'
        else:
            want = 'foo'
            values[f.dest] = want
        args = vars(parser.parse_args(build_argv(fields, values)))
        assert args[f.dest] == want, f.dest
        assert {k: v for k, v in args.items() if k != f.dest} == {
            k: v for k, v in expected.items() if k != f.dest
        }


def test_report_ui_set_argv(tmp_path):
    """Each report parses the set-derived arguments plus its default form, with outputs under reports/."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports import report
    from mccs_data_qa.reports.ui import calsets

    caldir = calsets.report_dir(tmp_path, 'calibration') / 'run1'
    caldir.mkdir(parents=True)
    (caldir / 's8-1.cal').touch()
    assert {calsets.report_dir(tmp_path, n).name for n in calsets.SCRIPTS} == set(report.REPORTS)
    for name, script in calsets.SCRIPTS.items():
        parser = pytest.importorskip(f'mccs_data_qa.reports.{script}').build_parser()
        fields = [f for f in form_fields(parser) if f.dest not in calsets.SET_ARGS]
        values = default_values(fields)
        assert not missing_required(fields, values), name
        d = calsets.run_dir(tmp_path, name, values)
        job = calsets.report_job(tmp_path, name, [], d, [caldir] if name in calsets.NEEDS_CAL else [])
        args = parser.parse_args(calsets.set_argv(job) + build_argv(fields, values))
        assert Path(args.outdir) == calsets.report_dir(tmp_path, name)
        # The run folders the calibration scripts write into
        if name == 'calibration':
            assert d == Path(args.outdir) / 'sun-gsm16_leakage_aep-harp'
        if name == 'holo_suncal':
            assert d == Path(args.outdir) / report.HOLO_RUN
        if name == 'delay_fit':
            assert args.caldir == [str(caldir)]
        if name == 'sensitivity':
            assert Path(args.caldir) == caldir
            # A delay fit run is read with the calibration run of the same name
            fits = calsets.report_dir(tmp_path, 'delay_fit') / 'run1'
            job = calsets.report_job(tmp_path, name, [], d, [fits])
            args = parser.parse_args(calsets.set_argv(job) + build_argv(fields, values))
            assert (Path(args.caldir), Path(args.delay_caldir)) == (caldir, fits)


def test_report_ui_queue(tmp_path, monkeypatch):
    """One run at a time; quicklooks jump the queue; reports that read calibration runs wait for them."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets

    started = []

    def fake_start(job):
        r = calsets.Run(job.dir, calsets.SCRIPTS[job.name], job.argv, 0, live=True)
        calsets.REPORTS.runs[r.dir] = r
        started.append((job.set.name, job.name))
        return r

    def finish():
        calsets.REPORTS.running().live = False
        calsets.REPORTS.start()

    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    monkeypatch.setattr(calsets.REPORTS, 'jobs', [])
    monkeypatch.setattr(calsets.REPORTS, '_start', fake_start)
    a, b = tmp_path / 'a', tmp_path / 'b'
    run1, run2 = (calsets.report_dir(a, 'calibration') / f'run{i}' for i in (1, 2))

    assert calsets.enqueue(a, 'calibration', [], run1) is not None
    assert calsets.enqueue(a, 'delay_fit', [], caldirs=[run1]) is None
    assert calsets.enqueue(b, 'calibration', []) is None
    assert calsets.enqueue(a, 'quicklook', []) is None
    assert calsets.enqueue(b, 'quicklook', []) is None
    order = [(j.set.name, j.name) for j in calsets.REPORTS.jobs]
    assert order == [('a', 'quicklook'), ('b', 'quicklook'), ('a', 'delay_fit'), ('b', 'calibration')]
    assert calsets.REPORTS.position(calsets.report_dir(a, 'delay_fit')) == 3

    finish()  # calibration run1 on a, without writing a cal
    finish()  # quicklook on a
    finish()  # quicklook on b; delay_fit on a still has no cal, so calibration on b goes first
    assert started[1:] == [('a', 'quicklook'), ('b', 'quicklook'), ('b', 'calibration')]

    run1.mkdir(parents=True)
    (run1 / 's8-1.cal').touch()
    calsets.REPORTS.move(calsets.REPORTS.jobs[0], 1)
    assert started[-1] == ('b', 'calibration')  # Still running, so nothing else starts
    finish()
    assert started[-1] == ('a', 'delay_fit')
    assert calsets.REPORTS.jobs == []

    # Each waits for the calibration runs it reads, including a Sun holography run
    finish()
    holo = calsets.run_dir(a, 'holo_suncal')
    assert calsets.enqueue(a, 'calibration', [], run2) is not None
    calsets.enqueue(a, 'sensitivity', [], caldirs=[holo])
    calsets.enqueue(a, 'delay_fit', [], caldirs=[run1, run2])
    calsets.enqueue(a, 'holo_suncal', [])
    assert calsets.cal_runs_coming(a) == [run2, holo]
    run2.mkdir()
    (run2 / 's8-1.cal').touch()
    finish()  # calibration run2
    assert started[-1] == ('a', 'delay_fit')
    finish()
    assert started[-1] == ('a', 'holo_suncal')
    holo.mkdir()
    (holo / 's8-1.cal').touch()
    finish()
    assert started[-1] == ('a', 'sensitivity')
    assert set(calsets.cal_runs(a)) == {run1, run2, holo}


def test_report_ui_delete_cal(tmp_path, monkeypatch):
    """A calibration run in use can't be deleted; deleting one removes its delay fits and rebuilds both pages."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets

    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    monkeypatch.setattr(calsets.REPORTS, 'jobs', [])
    cal, fits = calsets.report_dir(tmp_path, 'calibration'), calsets.report_dir(tmp_path, 'delay_fit')
    for run in ('run1', 'run2'):
        (cal / run).mkdir(parents=True)
        (cal / run / 's8-1.cal').touch()
        (fits / run).mkdir(parents=True)
        (fits / run / 's8-1_delay.cal').touch()
    sens = calsets.report_job(tmp_path, 'sensitivity', [], calsets.report_dir(tmp_path, 'sensitivity'), [cal / 'run2']
    )
    calsets.REPORTS.jobs.append(sens)
    assert calsets.cal_in_use(cal / 'run2')
    assert not calsets.cal_in_use(cal / 'run1')
    calsets.REPORTS.jobs.clear()
    fitting = calsets.Run(fits, 'delay_fit_report', ['--caldir', str(cal / 'run2')], 0, live=True)
    calsets.REPORTS.runs[fits] = fitting
    assert calsets.cal_in_use(cal / 'run2')
    fitting.live = False

    calsets.delete_cal_run(cal / 'run2')
    assert not (cal / 'run2').exists() and not (fits / 'run2').exists()
    assert 'url=run1/index.html' in (cal / 'index.html').read_text()
    assert 'url=run1/index.html' in (fits / 'index.html').read_text()
    calsets.delete_cal_run(cal / 'run1')
    assert not (cal / 'index.html').exists() and not (fits / 'index.html').exists()


def test_report_ui_unavailable(tmp_path, monkeypatch):
    """Sun holography needs daytime data; delay fit and sensitivity need a calibration run."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets

    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    monkeypatch.setattr(calsets.REPORTS, 'jobs', [])
    night, day, unknown = tmp_path / 'night', tmp_path / 'day', tmp_path / 'unknown'
    for d, dn in ((night, 'Night'), (day, 'Day'), (unknown, None)):
        d.mkdir()
        details = [{'Station ID': 'S8-1'} | ({'Day/Night (AWST)': dn} if dn else {})]
        (d / calsets.SET_YAML).write_text(yaml.safe_dump({'set_details': details}))

    assert calsets.unavailable(night, 'holo_suncal')
    assert not calsets.unavailable(day, 'holo_suncal')
    assert not calsets.unavailable(unknown, 'holo_suncal')
    assert calsets.unavailable(day, 'delay_fit')
    calsets.REPORTS.jobs.append(
        calsets.report_job(day, 'calibration', [], calsets.report_dir(day, 'calibration') / 'run1')
    )
    assert not calsets.unavailable(day, 'delay_fit')
    assert not calsets.unavailable(night, 'quicklook')

    stefcal = {'cal_model': 'sun+sky', 'leakage': 'solve', 'beam': 'aep-harp', 'sky_model': 'gsm16'}
    assert not calsets.unavailable(night, 'calibration', stefcal)
    assert calsets.unavailable(day, 'calibration', stefcal | {'leakage': 'none'})
    assert calsets.unavailable(night, 'calibration', stefcal | {'cal_model': 'sun'})
    assert not calsets.unavailable(day, 'calibration', stefcal | {'cal_model': 'sun', 'leakage': 'none'})
    assert calsets.unavailable(night, 'quicklook', stefcal | {'cal_model': 'sun'})
    assert 'Sun is up' in calsets.cal_warning(day, stefcal | {'cal_model': 'sky'})
    assert not calsets.cal_warning(night, stefcal | {'cal_model': 'sky'})
    assert not calsets.cal_warning(day, stefcal)

    import h5py

    for d, n_t in ((night, 1), (day, 2)):
        with h5py.File(d / 'x_sweep.uvx', 'w') as h:
            h['visibilities/coords/time/unix'] = range(n_t)
    assert 'integration' in calsets.unavailable(night, 'sensitivity')
    assert not calsets.unavailable(day, 'sensitivity')


def test_report_ui_qa(tmp_path, monkeypatch):
    """Station QA marks set the run's worst mark and go stale on a re-run; the set has its own mark."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets

    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    quick = calsets.report_dir(tmp_path, 'quicklook')
    cal = calsets.report_dir(tmp_path, 'calibration')
    assert calsets.qa_choices(quick) == calsets.STATION_QA
    assert calsets.qa_choices(cal / 'run1') == calsets.CAL_QA
    assert calsets.qa_choices(cal) == calsets.qa_choices(calsets.report_dir(tmp_path, 'delay_fit')) == ()

    quick.mkdir(parents=True)
    (quick / 'index.html').touch()
    calsets.Run(quick, 'x', [], 100.0, returncode=0).save()
    assert calsets.run_qa(quick) == 'unreviewed'
    calsets.save_station_qa(quick, 's8-1', 'healthy', '', 'ab')
    assert calsets.run_qa(quick) == 'healthy'
    calsets.save_station_qa(quick, 's8-2', 'fail', 'dead LNA', 'ab')
    calsets.save_station_qa(quick, 's8-3', 'degraded', '', 'ab')
    assert calsets.run_qa(quick) == 'fail'
    calsets.save_station_qa(quick, 's8-2', None, 'dead LNA', 'ab')  # Cleared
    assert calsets.run_qa(quick) == 'degraded'
    assert (
        calsets.station_marks(quick)['s8-3'] | {'status': 'degraded', 'by': 'ab'}
        == (calsets.station_marks(quick)['s8-3'])
    )

    calsets.Run(quick, 'x', [], 200.0, returncode=0).save()  # Re-run
    assert calsets.run_qa(quick) == 'stale'
    assert calsets.station_marks(quick)['s8-2'] == {'note': 'dead LNA'}
    calsets.save_station_qa(quick, 's8-1', 'healthy', '', 'ab')
    assert calsets.run_qa(quick) == 'healthy'  # Earlier marks dropped, notes kept
    assert calsets.station_marks(quick)['s8-3'] == {'note': ''}

    # Auto marks from flagged antennas, keeping marks made on this run
    assert [calsets.flag_qa(n) for n in (9, 10, 20, 21)] == [
        'healthy',
        'mostly_healthy',
        'mostly_healthy',
        'degraded',
    ]
    calsets.auto_station_qa(quick)  # No flags.json: unchanged
    assert calsets.run_qa(quick) == 'healthy'
    (quick / 'flags.json').write_text('{"s8-1": 30, "s8-2": 5, "s8-3": 15}')
    calsets.auto_station_qa(quick)
    marks = calsets.station_marks(quick)
    assert marks['s8-1']['by'] == 'ab' and marks['s8-1']['status'] == 'healthy'
    assert marks['s8-2'] | {'status': 'healthy', 'note': 'Flagged antennas: 5', 'by': 'auto'} == marks['s8-2']
    assert marks['s8-3']['status'] == 'mostly_healthy'
    assert calsets.run_qa(quick) == 'mostly_healthy'
    calsets.save_station_qa(quick, 's8-3', 'fail', 'override', 'ab')
    assert calsets.run_qa(quick) == 'fail'

    # A calibration run is degraded while over half its stations pass
    cal = calsets.report_dir(tmp_path, 'calibration') / 'run1'
    cal.mkdir(parents=True)
    calsets.Run(cal, 'x', [], 100.0, returncode=0).save()
    for st, status in (('s8-1', 'pass'), ('s8-2', 'pass'), ('s8-3', 'fail')):
        calsets.save_station_qa(cal, st, status, '', 'ab')
    assert calsets.run_qa(cal) == 'degraded'
    assert calsets.qa_label(cal, 'degraded') == 'QA degraded (1/3)'
    calsets.save_station_qa(cal, 's8-4', 'fail', '', 'ab')
    assert calsets.run_qa(cal) == 'fail'  # Half pass
    calsets.save_station_qa(cal, 's8-3', 'pass', '', 'ab')
    calsets.save_station_qa(cal, 's8-4', 'pass', '', 'ab')
    assert calsets.run_qa(cal) == 'pass'
    assert calsets.qa_label(quick, 'mostly_healthy') == 'QA mostly healthy'

    assert calsets.set_qa(tmp_path) == 'unreviewed'
    calsets.save_set_qa(tmp_path, 'mostly_healthy', 's8-2 down', 'ab')
    assert calsets.set_qa(tmp_path) == 'mostly_healthy'
    assert calsets.read_json(calsets.set_qa_path(tmp_path))['by'] == 'ab'

    stations = [f's8-{i}' for i in range(1, 11)]
    filelist = [{'station_id': st} for st in ['s10-1', *stations]]
    (tmp_path / calsets.SET_YAML).write_text(yaml.safe_dump({'filelist': filelist}))
    assert calsets.set_stations(tmp_path) == [*stations, 's10-1']  # s8 before s10


def test_report_ui_set_runs(tmp_path, monkeypatch):
    """The run picker lists the calibration comparison page and runs, then reports with a page or a log."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets

    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    stefcal = calsets.report_dir(tmp_path, 'calibration')
    (stefcal / 'run1').mkdir(parents=True)
    (stefcal / 'index.html').touch()
    (stefcal / 'run1' / 'index.html').touch()
    calsets.report_dir(tmp_path, 'quicklook').mkdir()
    (calsets.report_dir(tmp_path, 'quicklook') / 'run.json').touch()
    calsets.report_dir(tmp_path, 'delay_fit').mkdir()

    assert calsets.set_runs(tmp_path) == [
        stefcal,
        stefcal / 'run1',
        calsets.report_dir(tmp_path, 'quicklook'),
    ]
    assert calsets.set_of(stefcal / 'run1') == tmp_path
    assert calsets.run_label(stefcal / 'run1') == f'{tmp_path.name} / calibration/run1'


def test_report_beams(tmp_path, monkeypatch):
    """--beam offers each packaged AEP and each EEP file in $POSTX_EEP_DIR, named by model."""
    from mccs_data_qa.reports import report

    eep_dir = tmp_path / 'eeps'
    eep_dir.mkdir()
    for name in ('ska_low_feko', 'ska_low_harp'):
        (eep_dir / f'{name}.h5').touch()
    try:
        monkeypatch.setenv(EEP_DIR_ENV, str(eep_dir))
        importlib.reload(report)  # BEAMS is read from $POSTX_EEP_DIR on import
        assert list(report.BEAMS) == ['aep-feko', 'aep-harp', 'eep-feko', 'eep-harp']
        assert report.BEAMS['aep-harp'] == {'aep': 'ska_low_harp'}
        assert report.BEAMS['eep-feko'] == {'eep': 'ska_low_feko'}
        assert not report.cal_args_problem('sky', 'solve', 'aep-feko')
        assert not report.cal_args_problem('sky', 'solve', 'eep-feko')
        monkeypatch.setenv(EEP_DIR_ENV, str(tmp_path))
        assert 'ska_low_feko' in report.cal_args_problem('sky', 'solve', 'eep-feko')

        # A HEALPix EEP file in a second folder is an --beam choice, not an --mccs-eep one
        hpx_dir = tmp_path / 'hpx'
        hpx_dir.mkdir()
        with h5py.File(hpx_dir / 'ska_low_feko_hpx.h5', 'w') as h5:
            h5['hpx'] = np.zeros((1, 1, 1, 1), 'int32')
        monkeypatch.setenv(EEP_DIR_ENV, f'{eep_dir}{os.pathsep}{hpx_dir}')
        importlib.reload(report)
        assert list(report.BEAMS) == ['aep-feko', 'aep-harp', 'eep-feko', 'eep-feko_hpx', 'eep-harp']
        assert report.BEAMS['eep-feko_hpx'] == {'eep': 'ska_low_feko_hpx'}
        assert not report.cal_args_problem('sky', 'solve', 'eep-feko_hpx')

        monkeypatch.delenv(EEP_DIR_ENV)
        importlib.reload(report)
        assert list(report.BEAMS) == ['aep-feko', 'aep-harp']
    finally:
        monkeypatch.undo()
        importlib.reload(report)


def test_report_ui_queue_guards(tmp_path, monkeypatch):
    """Stale clicks on finished runs and departed jobs are no-ops; a bad run.json loads as no run."""
    pytest.importorskip('nicegui')
    import asyncio

    from mccs_data_qa.reports.ui import calsets
    from mccs_data_qa.reports.ui.jobs import cancel_run

    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    monkeypatch.setattr(calsets.REPORTS, 'jobs', [])
    done = calsets.Run(tmp_path, 'quicklook_aa1', [], 0, returncode=0)
    asyncio.run(cancel_run(done))
    assert done.status == 'done'

    job = calsets.report_job(tmp_path, 'quicklook', [], calsets.report_dir(tmp_path, 'quicklook'))
    calsets.REPORTS.move(job, 1)
    calsets.REPORTS.remove(job)

    (tmp_path / 'run.json').write_text('')
    assert calsets.Run.load(tmp_path) is None


def test_report_ui_cal_ready(tmp_path, monkeypatch):
    """Sensitivity on a delay fit run waits for a queued re-run of its calibration run or delay fit."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets

    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    monkeypatch.setattr(calsets.REPORTS, 'jobs', [])
    cal = calsets.report_dir(tmp_path, 'calibration') / 'run1'
    fits = calsets.report_dir(tmp_path, 'delay_fit') / 'run1'
    for d, fn in ((cal, 's8-1.cal'), (fits, 's8-1_delay.cal')):
        d.mkdir(parents=True)
        (d / fn).touch()
    sens = calsets.report_job(tmp_path, 'sensitivity', [], calsets.report_dir(tmp_path, 'sensitivity'), [fits])
    assert calsets.cal_ready(sens)
    calsets.REPORTS.jobs.append(calsets.report_job(tmp_path, 'calibration', [], cal))
    assert not calsets.cal_ready(sens)
    calsets.REPORTS.jobs[:] = [
        calsets.report_job(tmp_path, 'delay_fit', [], calsets.report_dir(tmp_path, 'delay_fit'), [cal])
    ]
    assert not calsets.cal_ready(sens)


def test_parse_stations():
    """--stations takes 'all', or station names separated by commas and/or spaces."""
    from mccs_data_qa.reports.report import parse_stations

    assert parse_stations('all') is None and parse_stations(' ') is None
    assert parse_stations('s8-1, s8-2') == {'s8-1', 's8-2'}
    assert parse_stations('s8-1 s9-2,s10-1') == {'s8-1', 's9-2', 's10-1'}


def test_report_ui_import_cal(tmp_path, monkeypatch):
    """Sets next to a set offer their calibration runs; an import copies the run and rebuilds the page."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets

    a, b, c = (tmp_path / n for n in ('set1', 'set2', 'set10'))
    for s in (a, b, c):
        s.mkdir()
        (s / calsets.SET_YAML).write_text('set_id: 1\n')
    src = calsets.report_dir(b, 'calibration') / 'run1'
    src.mkdir(parents=True)
    (src / 's8-1.cal').write_text('cal')
    assert calsets.importable_sets(a) == {str(b): ['run1']}

    dest = calsets.report_dir(a, 'calibration') / 'run1_from_set2'
    calsets.import_cal_run(src, dest)
    assert (dest / 's8-1.cal').read_text() == 'cal'
    assert calsets.cal_runs(a) == [dest]
    assert 'url=run1_from_set2/index.html' in (dest.parent / 'index.html').read_text()
    assert calsets.importable_sets(b) == {str(a): ['run1_from_set2']}


def test_report_ui_run_now(tmp_path, monkeypatch):
    """Run now starts a queued job alongside the running one, unless it waits for or clashes with it."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets

    def fake_start(job):
        r = calsets.Run(job.dir, calsets.SCRIPTS[job.name], job.argv, 0, live=True)
        calsets.REPORTS.runs[r.dir] = r
        return r

    monkeypatch.setattr(calsets.REPORTS, 'runs', {})
    monkeypatch.setattr(calsets.REPORTS, 'jobs', [])
    monkeypatch.setattr(calsets.REPORTS, '_start', fake_start)
    a = tmp_path / 'a'
    run1 = calsets.report_dir(a, 'calibration') / 'run1'
    calsets.enqueue(a, 'calibration', [], run1)
    calsets.enqueue(a, 'delay_fit', [], caldirs=[run1])
    calsets.enqueue(a, 'calibration', [], run1)  # Re-run of the running folder
    ql = calsets.report_job(a, 'quicklook', [], calsets.run_dir(a, 'quicklook'))
    calsets.REPORTS.jobs.append(ql)
    fit, rerun = calsets.REPORTS.jobs[:2]

    calsets.REPORTS.move(ql, -len(calsets.REPORTS.jobs))
    assert calsets.REPORTS.jobs[0] is ql
    assert calsets.run_now_blocked(fit) == 'Waits for calibration'
    assert calsets.run_now_blocked(rerun) == 'A running report uses its folders'
    calsets.REPORTS.run_now(fit)
    calsets.REPORTS.run_now(rerun)
    assert calsets.REPORTS.jobs == [ql, fit, rerun]
    calsets.REPORTS.run_now(ql)
    assert calsets.REPORTS.jobs == [fit, rerun]
    assert sum(r.live for r in calsets.REPORTS.runs.values()) == 2


def test_report_ui_run_tool_now(tmp_path, monkeypatch):
    """Run now starts a queued convert while another runs; the queue starts nothing until both finish."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets, jobs

    tools = calsets.TOOLS
    monkeypatch.setattr(tools, 'runs', {})
    monkeypatch.setattr(tools, 'jobs', [])
    monkeypatch.setattr(jobs.background_tasks, 'create', lambda coro: coro.close())
    a, b, c = (jobs.Job(tmp_path / n, 'x.y', []) for n in 'abc')
    for j in (a, b, c):
        tools.add(j)
    run = lambda j: tools.runs.get(j.dir)  # noqa: E731
    assert run(a).live and tools.jobs == [b, c]
    tools.run_now(c)
    assert run(c).live and tools.jobs == [b]
    run(a).live = False
    tools.start()
    assert run(b) is None  # c still runs
    run(c).live = False
    tools.start()
    assert run(b).live


def test_job_queue_max_jobs(tmp_path, monkeypatch):
    """max_jobs jobs run at once; a job blocked by a live run waits even with a slot free."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import jobs

    monkeypatch.setattr(jobs.background_tasks, 'create', lambda coro: coro.close())
    monkeypatch.setattr(jobs, 'QUEUES', [])
    clash = {tmp_path / 'b'}  # b can't run alongside a
    q = jobs.JobQueue('t', blocked=lambda j: 'clash' if j.dir in clash and q.runs.get(tmp_path / 'a') else '')
    q.max_jobs = 3
    a, b, c, d = (jobs.Job(tmp_path / n, 'x.y', []) for n in 'abcd')
    for j in (a, b, c, d):
        q.add(j)
    run = lambda j: q.runs.get(j.dir)  # noqa: E731
    assert run(a).live and run(c).live and run(d).live and q.jobs == [b]
    run(c).live = False
    q.start()
    assert q.jobs == [b]  # A free slot, but a still runs
    del q.runs[a.dir]
    q.start()
    assert run(b).live and q.jobs == []
    q.max_jobs = 1
    q.add(e := jobs.Job(tmp_path / 'e', 'x.y', []))
    assert q.jobs == [e] and not q.can_start(e)


def test_job_history(tmp_path, monkeypatch):
    """Finished runs are appended to the history, newest first; backfill adds runs on disk only once."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import jobs

    path = tmp_path / jobs.HISTORY_NAME
    old = jobs.Run(tmp_path / 's' / 'reports' / 'quicklook', 'quicklook', ['--x'], 1.0, returncode=0, finished=2.0)
    old.dir.mkdir(parents=True)
    old.save()
    assert jobs.backfill(tmp_path, path) == 1
    assert jobs.backfill(tmp_path, path) == 0
    new = jobs.Run(tmp_path / 'u', 'x.y', [], 5.0, returncode=1, finished=6.0)
    monkeypatch.setattr(jobs, 'HISTORY', path)
    jobs.record(new)
    with open(path, 'a') as f:
        f.write('not json\n')
    hist = jobs.read_history(path)
    assert [h['dir'] for h in hist] == [str(new.dir), str(old.dir)]
    assert jobs.history_run(hist[0]).status == 'failed (1)' and jobs.history_run(hist[1]).argv == ['--x']


def test_form_argv_drops_hidden_cal_options():
    """Options hidden for the --cal-model are not passed, so --beam and --mccs-eep never appear together."""
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import calsets
    from mccs_data_qa.reports.run_stefcal import build_parser

    fields = form_fields(build_parser())
    values = default_values(fields)
    beam = next(f for f in fields if f.dest == 'beam')
    other = next(c for c in beam.choices if c != beam.default)
    values |= {'beam': other, 'nside': 64, 'sigma_thr': 3.5}
    argv = calsets.form_argv(fields, values)
    assert f'--beam={other}' in argv and not any(a.startswith('--mccs-eep') for a in argv)
    argv = calsets.form_argv(fields, values | {'cal_model': 'mccs-sunfast'})
    assert not any(a.startswith(('--beam', '--nside', '--sigma-thr')) for a in argv)
    assert '--nside=64' in calsets.form_argv(fields, values | {'cal_model': 'mccs-gsm'})


def test_hidden_dests():
    """A field hidden for its controlling field's value is built at its default; nothing hides while that is empty."""
    p = argparse.ArgumentParser()
    p.add_argument('--model', default='a')
    p.add_argument('--fwhm', type=float, default=1.0)
    fields = form_fields(p)
    only_when = {'model': {'fwhm': ('a',)}}
    values = {'model': 'b', 'fwhm': 2.0}
    assert hidden_dests(values, only_when) == {'fwhm'}
    assert hidden_dests(values | {'model': ''}, only_when) == set()
    assert build_argv(fields, values, hidden_dests(values, only_when)) == ['--model=b']
    assert build_argv(fields, values | {'model': 'a'}) == ['--fwhm=2.0']


def test_optional_value_option():
    """An option with an optional value (nargs '?' and a const) is a switch and a value; off adds nothing."""
    p = argparse.ArgumentParser()
    p.add_argument('--lossy', dest='quantise', type=float, nargs='?', const=0.5, default=None)
    (f,) = form_fields(p)
    assert f.kind == 'optional' and f.flag == '--lossy'
    values = default_values([f])
    assert values == {'quantise': False, 'quantise_value': 0.5}
    assert build_argv([f], values | {'quantise_value': 0}) == []  # A stray value never turns it on
    assert build_argv([f], values | {'quantise': True}) == ['--lossy=0.5']
    assert p.parse_args(build_argv([f], {'quantise': True, 'quantise_value': 0.25})).quantise == 0.25
    assert p.parse_args(build_argv([f], {'quantise': True, 'quantise_value': None})).quantise == 0.5


def test_holo_runs(tmp_path):
    """EEP-corrected Sun holography runs count as holo_suncal runs, and stefcal runs don't."""
    from mccs_data_qa.reports.ui import calsets
    from mccs_data_qa.reports.ui.report_ui import task_of

    holo = calsets.run_dir(tmp_path, 'holo_suncal', {'eep': 'eep-feko'})
    stefcal = calsets.report_dir(tmp_path, 'calibration') / 'sun-ext_leakage_eep-feko'
    for d in (holo, stefcal):
        d.mkdir(parents=True)
    assert holo.name == 'sun-holography_eep-feko'
    assert [calsets.is_holo_run(d) for d in (holo, stefcal)] == [True, False]
    assert [task_of(d) for d in (holo, stefcal)] == ['holo_suncal', 'calibration']
    assert not calsets.report_ran(tmp_path, 'holo_suncal')
    (holo / 'index.html').touch()
    assert calsets.report_ran(tmp_path, 'holo_suncal')


def test_form_values_per_key():
    """Each browser keeps its own form values: one user's options don't change another's run."""
    from mccs_data_qa.reports.ui import argparse_form as af

    parser = argparse.ArgumentParser()
    parser.add_argument('--model', default='sky')
    af.PARSERS['test.per_key'] = parser
    _, a = af.form_state('test.per_key', (), 'browser-a')
    _, b = af.form_state('test.per_key', (), 'browser-b')
    a['model'] = 'sun'
    assert b['model'] == 'sky'
    assert af.form_state('test.per_key', (), 'browser-a')[1] is a
