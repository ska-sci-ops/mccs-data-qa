"""test_report_state: where each report of a set stands (stale, failed...) and the jobs that rerun the stale ones."""

import json
import os
from pathlib import Path

import pytest

pytest.importorskip('nicegui')

from mccs_data_qa.reports.ui import calsets
from mccs_data_qa.reports.ui import report_state as rs

T0 = 1_790_000_000.0  # Conversion; reports ran an hour later


def write_run(d: Path, name: str, setdir: Path, started: float, argv=(), caldirs=(), rc=0, job=True):
    d.mkdir(parents=True, exist_ok=True)
    (d / 'index.html').write_text('<html></html>')
    rec = {'script': calsets.SCRIPTS[name], 'argv': ['--datadir', str(setdir), *argv], 'started': started,
           'finished': started + 60, 'returncode': rc, 'cancelled': False}
    if job:
        rec['job'] = {'name': name, 'set': str(setdir), 'argv': list(argv), 'caldirs': [str(c) for c in caldirs]}
    (d / 'run.json').write_text(json.dumps(rec))


@pytest.fixture
def setdir(tmp_path):
    s = tmp_path / 'set_2026-01-01_100'
    s.mkdir()
    (s / calsets.SET_YAML).write_text('set_id: 20260101100\n')
    uvx = s / 'eb-1_s8-1_sweep.uvx'
    uvx.write_text('')
    os.utime(uvx, (T0, T0))
    rep = s / 'reports'
    cal = rep / 'calibration' / 'runA'
    write_run(rep / 'quicklook', 'quicklook', s, T0 + 3600)
    write_run(cal, 'calibration', s, T0 + 3600, argv=['--cal-model=sun', '--reuse-cal'])
    (cal / 's8-1.cal').write_text('')
    os.utime(cal / 's8-1.cal', (T0 + 3660, T0 + 3660))
    write_run(rep / 'delay_fit', 'delay_fit', s, T0 + 7200, caldirs=[cal])
    (rep / 'delay_fit' / 'runA').mkdir()
    (rep / 'delay_fit' / 'runA' / 's8-1_delay.cal').write_text('')
    os.utime(rep / 'delay_fit' / 'runA' / 's8-1_delay.cal', (T0 + 7260, T0 + 7260))
    write_run(rep / 'diagnose', 'diagnose', s, T0 + 7200, caldirs=[cal])
    # Sensitivity, recorded before the UI kept the job: its calibration run is in its command line
    write_run(rep / 'sensitivity', 'sensitivity', s, T0 + 7200, argv=['--caldir', str(cal), '--nside=32'], job=False)
    return s


def state(s, name):
    return rs.disk_cell(s, name)['state']


def test_command_lines():
    argv = ['--datadir=/a/s', '--eb', '*', '--caldir', '/a/x', '/a/y', '--nside=32', '--outdir', '/o', '--fast']
    assert rs.strip_set_args(argv) == ['--nside=32', '--fast']
    assert rs.option_values(argv, '--caldir') == ['/a/x', '/a/y']
    assert rs.option_values(['--caldir=/a/x'], '--caldir') == ['/a/x']


def test_fresh_set_is_done(setdir):
    for name in ('quicklook', 'calibration', 'delay_fit', 'diagnose', 'sensitivity'):
        assert state(setdir, name) == 'done', name
    assert state(setdir, 'delay_compare') == 'n/a'  # One calibration run: nothing to compare
    rec = rs.recorded(setdir, setdir / 'reports' / 'sensitivity')
    assert rec == (['--nside=32'], [setdir / 'reports' / 'calibration' / 'runA'])
    # --reuse-cal would keep the old solutions: a rerun leaves it out
    assert rs.recorded(setdir, setdir / 'reports' / 'calibration' / 'runA')[0] == ['--cal-model=sun']


def test_converted_again(setdir):
    uvx = next(setdir.glob('*.uvx'))
    os.utime(uvx, (T0 + 9000, T0 + 9000))
    cell = rs.disk_cell(setdir, 'quicklook')
    assert cell['state'] == 'stale' and 'converted again' in cell['runs'][0][2]
    assert state(setdir, 'calibration') == 'stale'
    # Renaming a set's ID rewrites its yaml, but not its data: no effect
    os.utime(uvx, (T0, T0))
    os.utime(setdir / calsets.SET_YAML, (T0 + 9000, T0 + 9000))
    assert state(setdir, 'quicklook') == 'done'


def test_calibration_ran_again(setdir):
    cal = setdir / 'reports' / 'calibration' / 'runA'
    write_run(cal, 'calibration', setdir, T0 + 9000)
    assert state(setdir, 'calibration') == 'done'
    for name in ('delay_fit', 'diagnose', 'sensitivity'):
        assert state(setdir, name) == 'stale', name
    assert 'runA ran again since its fit' in rs.disk_cell(setdir, 'delay_fit')['runs'][0][2]
    plan = rs.rerun_plan([setdir], list(calsets.SCRIPTS))
    assert {p['name'] for p in plan} == {'delay_fit', 'diagnose', 'sensitivity'}
    assert next(p for p in plan if p['name'] == 'delay_fit')['cals'] == [cal]  # Refits only the stale run


def test_rerun_plan_takes_dependents(setdir):
    """A failed calibration run, rerun, brings the reports that read it along, after it."""
    cal = setdir / 'reports' / 'calibration' / 'runA'
    write_run(cal, 'calibration', setdir, T0 + 3600, rc=1)
    (cal / 's8-1.cal').write_text('')
    assert state(setdir, 'calibration') == 'failed'
    assert rs.rerun_plan([setdir], list(calsets.SCRIPTS)) == []  # Failed runs only when asked
    plan = rs.rerun_plan([setdir], list(calsets.SCRIPTS), failed=True)
    assert plan[0]['name'] == 'calibration'
    assert {p['name'] for p in plan} == {'calibration', 'delay_fit', 'diagnose', 'sensitivity'}
    assert rs.rerun_plan([setdir], list(calsets.SCRIPTS), failed=True, downstream=False)[0]['name'] == 'calibration'


def test_imported_run_is_never_stale(setdir):
    cal = setdir / 'reports' / 'calibration' / 'runB_from_set_x'
    write_run(cal, 'calibration', setdir.parent / 'set_2025-01-01_010', T0 - 99999)
    cell = rs.disk_cell(setdir, 'calibration')
    assert cell['n'] == 2 and [r[1] for r in cell['runs']] == ['done', 'done']
    assert 'Imported' in cell['runs'][1][2]
    assert rs.rerun_job(setdir, 'calibration', cal).startswith('imported')


def test_rerun_job(setdir):
    from mccs_data_qa.reports.ui.argparse_form import load_parser
    from mccs_data_qa.reports.ui.jobs import module_of

    load_parser(module_of(calsets.SCRIPTS['delay_fit']))
    fits, cal = setdir / 'reports' / 'delay_fit', setdir / 'reports' / 'calibration' / 'runA'
    job = rs.rerun_job(setdir, 'delay_fit', fits, by='DP')
    assert isinstance(job, calsets.ReportJob), job
    assert (job.dir, job.caldirs, job.argv, job.by) == (fits, [cal], [], 'DP')
    assert rs.rerun_job(setdir, 'delay_fit', fits, cals=[setdir / 'reports' / 'calibration' / 'gone']).endswith(
        'no longer exists')


def test_versions(setdir, tmp_path, monkeypatch):
    """A run records its mccs-data-qa version; one recorded before that is dated by the changelog's releases."""
    log = tmp_path / 'CHANGELOG.md'
    log.write_text('## [Unreleased]\n\n## [0.9.0] - 2026-12-13\n\n## [0.8.0] - 2025-12-30\n\n## [0.1.0] - 2025-01-01\n')
    read = rs.releases.__wrapped__  # Uncached
    monkeypatch.setattr(rs, 'releases', lambda: read(log))
    assert rs.version_key('0.9.0.dev3') == (0, 9, 0) and rs.version_key('1.2') == (1, 2, 0)
    ql = setdir / 'reports' / 'quicklook'
    assert rs.run_version(ql) == ('0.8.0', True)  # Started 2026-09: after 0.8.0's day, before 0.9.0's
    assert rs.version_old(ql, installed='0.9.0') and not rs.version_old(ql, installed='0.8.0')
    rec = json.loads((ql / 'run.json').read_text())
    (ql / 'run.json').write_text(json.dumps(rec | {'version': '0.9.0'}))
    assert rs.run_version(ql) == ('0.9.0', False) and not rs.version_old(ql, installed='0.9.0')
    cell = rs.disk_cell(setdir, 'quicklook')
    assert cell['t'] == rec['finished'] and cell['runs'][0][4:6] == ['0.9.0', False]
    # Old versions are rerun only when asked; a delay fit then refits every run it has a fit for
    monkeypatch.setattr(rs, 'VERSION', '9.9.9')
    assert rs.rerun_plan([setdir], ['quicklook', 'delay_fit']) == []
    plan = {p['name']: p for p in rs.rerun_plan([setdir], ['quicklook', 'delay_fit'], old=True)}
    assert set(plan) == {'quicklook', 'delay_fit'} and 'older than 9.9.9' in plan['quicklook']['why']
    assert plan['delay_fit']['cals'] == [setdir / 'reports' / 'calibration' / 'runA']


def test_version_threshold(setdir, monkeypatch):
    """The Report matrix compares runs against a version picked from the releases: older ones are marked and can be
    rerun."""
    from mccs_data_qa.reports.ui import matrix_page

    monkeypatch.setattr(rs, 'releases', lambda: [(0.0, '0.8.0'), (1.0, '0.9.0'), (2.0, '0.10.0')])
    monkeypatch.setattr(rs, 'VERSION', '0.10.0')
    assert rs.versions() == ['0.10.0', '0.9.0', '0.8.0']  # Numerically: 0.10 after 0.9
    assert rs.older_than('0.9.0', '0.10.0') and not rs.older_than('0.9.0', '0.9.0') and not rs.older_than('', '1.0')
    ql = setdir / 'reports' / 'quicklook'
    rec = json.loads((ql / 'run.json').read_text())
    (ql / 'run.json').write_text(json.dumps(rec | {'version': '0.9.0'}))
    cell = rs.disk_cell(setdir, 'quicklook')
    assert matrix_page.against(cell, '0.10.0')['old'] and not matrix_page.against(cell, '0.9.0')['old']
    assert matrix_page.against(cell, '0.10.0')['runs'][0][6] is True
    assert not rs.rerun_plan([setdir], ['quicklook'], old=True, threshold='0.9.0')
    (p,) = rs.rerun_plan([setdir], ['quicklook'], old=True, threshold='0.10.0')
    assert 'older than 0.10.0' in p['why']
