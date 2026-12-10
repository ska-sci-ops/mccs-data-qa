"""test_calset: finding a set's stations, report runs and their files, in mccs_data_qa/calset.py."""

import json
import os
from pathlib import Path

import pytest
import yaml
from mccs_data_qa.calset import CalSet, diagnose_trends, open_set, open_sets

FIXTURE = Path(os.environ.get('MCCS_SWEEP_FIXTURE', Path(__file__).parent / 'data' / 'sweep.uvx'))


def make_set(root: Path, name='set_2025-01-23_053', stations=('s8-1', 's10-3'), day='Night') -> Path:
    s = root / name
    s.mkdir()
    files = [
        # The yaml keeps the converting machine's paths; only the file name is looked up here
        {'station_id': st, 'file': f'/elsewhere/{name}/eb-x_{st}_sweep.uvx', 'status': 'ok'}
        for st in stations
    ]
    meta = {'set_id': 20250123053, 'set_details': [{'Day/Night (AWST)': day}], 'filelist': files}
    (s / 'calibration_set.yaml').write_text(yaml.safe_dump(meta))
    for st in stations:
        (s / f'eb-x_{st}_sweep.uvx').touch()
    return s


def make_run(d: Path, started: float, returncode=0, files=('index.html',)) -> Path:
    d.mkdir(parents=True)
    (d / 'run.json').write_text(json.dumps({'started': started, 'returncode': returncode}))
    for f in files:
        (d / f).touch()
    return d


def test_stations_and_files(tmp_path):
    s = open_set(make_set(tmp_path, stations=('s10-3', 's8-1', 's9-2')))
    assert s.stations == ['s8-1', 's9-2', 's10-3']
    assert s.uvx('s9-2') == s.path / 'eb-x_s9-2_sweep.uvx'
    assert s.day is False and s.set_id == '20250123053'
    # A UVX file the list doesn't name is found by its name
    (s.path / 'eb-y_s11-1_sweep.uvx').touch()
    assert open_set(s.path).stations[-1] == 's11-1'
    with pytest.raises(KeyError):
        s.uvx('s99-1')
    with pytest.raises(FileNotFoundError):
        CalSet(tmp_path)


def test_runs(tmp_path):
    s = open_set(make_set(tmp_path))
    rep = s.reports
    make_run(rep / 'quicklook', 1)
    old = make_run(rep / 'calibration' / 'old', 2, files=('s8-1.cal', 'index.html'))
    new = make_run(rep / 'calibration' / 'new', 3, files=('s8-1.cal', 'index.html'))
    make_run(rep / 'calibration' / 'broken', 4, returncode=1)
    make_run(rep / 'delay_fit' / 'new', 5, files=('s8-1_delay.cal', 'index.html'))
    make_run(rep / 'diagnose', 6, returncode=None)  # Still running
    (rep / 'calibration' / 'index.html').touch()  # The run comparison: not a run
    make_run(rep / 'convert', 7)  # Not a report

    assert [r.name for r in s.runs()] == [
        'diagnose', 'delay_fit/new', 'calibration/broken', 'calibration/new', 'calibration/old', 'quicklook'
    ]
    assert [r.task for r in s.runs('calibration')] == ['calibration'] * 3
    assert [r.ok for r in s.runs()] == [None, True, False, True, True, True]

    # The newest calibration run that didn't fail; by name; with cal files
    assert s.run().dir == new
    assert s.run('old').dir == old and s.run('calibration/old').dir == old
    assert s.run('diagnose').task == 'diagnose'
    assert s.run('new', task='delay_fit').name == 'delay_fit/new'
    assert [r.name for r in s.cal_runs] == ['calibration/new', 'calibration/old']
    assert [r.name for r in s.delay_fit_runs] == ['delay_fit/new']
    assert s.cal_path('s8-1') == new / 's8-1.cal'
    assert s.cal_path('s8-1', 'old') == old / 's8-1.cal'
    with pytest.raises(FileNotFoundError):
        s.cal_path('s10-3')
    with pytest.raises(LookupError):
        s.run('nope')
    with pytest.raises(LookupError):
        s.run(task='sensitivity')


def test_open_sets_by_tag(tmp_path):
    a, b = make_set(tmp_path, 'set_2025-01-01_010'), make_set(tmp_path, 'set_2025-01-02_020')
    (tmp_path / 'not_a_set').mkdir()
    db = tmp_path / 'db'
    db.mkdir()
    (db / 'set_tags.json').write_text(json.dumps({a.name: ['dcp-night', 'aa1'], b.name: ['aa1']}))
    assert [s.name for s in open_sets(tmp_path)] == [a.name, b.name]
    assert [s.name for s in open_sets(tmp_path, tags='aa1', db=db)] == [a.name, b.name]
    assert [s.name for s in open_sets(tmp_path, tags=['aa1', 'dcp-night'], db=db)] == [a.name]
    assert open_set(a).tags(db) == ['dcp-night', 'aa1']
    with pytest.raises(ValueError):
        open_sets(tmp_path, tags='aa1')


def test_diagnose_tables(tmp_path):
    pd = pytest.importorskip('pandas')
    pytest.importorskip('pyarrow')
    s = open_set(make_set(tmp_path))
    d = make_run(s.reports / 'diagnose', 1)
    pd.DataFrame({'station': ['s8-1'], 'antenna': [0]}).to_parquet(d / 'antennas.parquet')
    (d / 'issues.csv').write_text('station,antenna\ns8-1,0\n')
    assert s.diagnose().station.tolist() == ['s8-1']
    assert len(s.diagnose('issues')) == 1

    db = tmp_path / 'db' / 'diagnose' / 'antennas'
    db.mkdir(parents=True)
    for name in ('set_a', 'set_b'):
        pd.DataFrame({'antenna': [1, 2]}).to_parquet(db / f'{name}.parquet')
    df = diagnose_trends(tmp_path / 'db')
    assert df.set.tolist() == ['set_a', 'set_a', 'set_b', 'set_b']
    assert len(diagnose_trends(tmp_path / 'db', sets=['set_b'])) == 2


@pytest.mark.skipif(not FIXTURE.exists(), reason=f'No {FIXTURE}')
def test_station_data(tmp_path):
    pytest.importorskip('ska_ost_low_uv')
    s = tmp_path / 'set_x'
    s.mkdir()
    (s / 'calibration_set.yaml').write_text(yaml.safe_dump({'filelist': []}))
    (s / 'eb-x_s8-1_sweep.uvx').symlink_to(FIXTURE)
    uvx = open_set(s).station_data('s8-1')
    assert uvx.data.frequency.size > 0
