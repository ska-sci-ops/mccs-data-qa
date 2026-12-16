"""test_convert_set: calibration_sets.parquet, as written by mccs-analyse, read by the report UI's sets page."""

import pandas as pd
import pytest

from mccs_data_qa.analyse import add_derived, write_calibration_report
from mccs_data_qa.convert_set import build_parser, set_folder
from mccs_data_qa.reports.ui.argparse_form import build_argv, default_values, form_fields
from mccs_data_qa.reports.ui.calsets import CONVERT_SET_ARGS, SET_YAML, load_sets, sets_file
from mccs_data_qa.reports.ui.report_ui import set_columns


def _sweeps() -> pd.DataFrame:
    """Two stations sweeping at the same time: one calibration set."""
    rows = [
        {'Observation ID': f'eb-{i}', 'Station ID': st, 'Mode': 'correlator', 'Sub-mode': 'sweep',
         'UTC Start': '2026-07-29 02:46:00', 'LST start (hr)': 7.0, 'n_files': 385, 'size_mb': 1.0,
         'pb-id': 'pb-1', 'n_channel': 1, 'n_timesteps': 1, 'Duration (s)': 760.0, 'error': '', 'on_disk': True}
        for i, st in enumerate(('s8-1', 's9-2'))
    ]
    return add_derived(pd.DataFrame(rows))


def test_sets_page_reads_analyse_parquet(tmp_path):
    xlsx = tmp_path / 'calibration_sets.xlsx'
    write_calibration_report(_sweeps(), str(xlsx))  # Writes the workbook and, beside it, the Parquet the page reads
    assert sets_file(tmp_path).name == 'calibration_sets.parquet'
    rows, details = load_sets(sets_file(tmp_path), tmp_path)
    assert (rows, details) == load_sets(xlsx, tmp_path)  # The workbook of an older database reads the same

    assert len(rows) == 1
    row = rows[0]
    # Every grid column is filled from the workbook or the row state
    assert {c['field'] for c in set_columns()} <= set(row)
    assert row['folder'] == set_folder(tmp_path, 20260729070, '2026-07-29') == f'{tmp_path}/set_2026-07-29_070'
    assert (row['action'], row['qa'], row['status'], row['on_disk']) == ('convert', '', 'OK', 2)
    assert row['n_timesteps'] == 1
    assert [o['Station ID'] for o in details[20260729070]] == ['s8-1', 's9-2']

    # Once converted, the row offers a re-convert and shows the set as unreviewed
    (tmp_path / 'set_2026-07-29_070').mkdir()
    (tmp_path / 'set_2026-07-29_070' / SET_YAML).write_text('set_id: 20260729070\n')
    row = load_sets(sets_file(tmp_path), tmp_path)[0][0]
    from mccs_data_qa.reports.ui.calsets import set_row_state

    assert set_row_state(row, {'set_2026-07-29_070'})['action'] == 'reconvert'
    assert set_row_state(row, {'set_2026-07-29_070'})['qa'] == 'unreviewed'


def test_convert_form_is_lossless_unless_switched():
    fields = [f for f in form_fields(build_parser()) if f.dest not in CONVERT_SET_ARGS]
    assert {f.dest for f in fields} == {'n_expected', 'include_failed', 'quantise'}
    values = default_values(fields) | {'quantise_value': 0}
    assert build_argv(fields, values) == []  # A stray step never turns on lossy
    assert build_argv(fields, values | {'quantise': True}) == ['--quantise=0.5']  # The longest option string, as for every field
    argv = build_argv(fields, values | {'quantise': True, 'quantise_value': 0.25})
    assert build_parser().parse_args(['1', *argv]).quantise == 0.25


def test_n_expected_accepts_comma_separated_list():
    from mccs_data_qa.convert_set import parse_n_expected

    assert parse_n_expected('321,385') == [321, 385]
    assert parse_n_expected(385) == [385]
    assert parse_n_expected(None) == parse_n_expected('') == []
    assert build_parser().parse_args(['1']).n_expected == '321,385'


def test_missing_eb_names_the_path(tmp_path):
    import pytest

    from mccs_data_qa.convert_set import get_eb

    with pytest.raises(FileNotFoundError, match='EB not found: .*eb-missing/ska-low-mccs'):
        get_eb(str(tmp_path), 'eb-missing', None)


def test_single_station_run(tmp_path):
    """A sweep no other station took at the same time is a run: kept in the workbook, converted to run_<date>_<LST>."""
    xlsx = tmp_path / 'calibration_sets.xlsx'
    lone = _sweeps().iloc[:1].assign(**{'UTC Start': '2026-11-27 05:30:08', 'LST start (hr)': 17.7})
    write_calibration_report(pd.concat([_sweeps(), lone], ignore_index=True), str(xlsx))
    rows = {r['set_id']: r for r in load_sets(xlsx, tmp_path)[0]}

    assert rows[20260729070]['n_obs'] == 2 and rows[20260729070]['folder'] == f'{tmp_path}/set_2026-07-29_070'
    assert rows[20261127177]['n_obs'] == 1 and rows[20261127177]['folder'] == f'{tmp_path}/run_2026-11-27_177'


def test_organize_sweeps_single_station_run(tmp_path, monkeypatch, capsys):
    """ A sweep no other station took moves to run_<date>_<LST>/, as convert_set and the report UI expect. """
    from mccs_data_qa import organize_sweeps

    det = pd.DataFrame({'Set ID': [20260729070, 20260729070, 20261127177],
                        'Observation ID': ['eb-a', 'eb-b', 'eb-c'],
                        'Date (UTC)': ['2026-07-29', '2026-07-29', '2026-11-27']})
    xlsx = tmp_path / 'sets.xlsx'
    det.to_excel(xlsx, sheet_name='Set Details', index=False)
    sweeps = tmp_path / 'sweeps'
    sweeps.mkdir()
    for eb in ('eb-a', 'eb-c'):
        (sweeps / f'{eb}_s8-1.uvx').write_bytes(b'')
    monkeypatch.setattr('sys.argv', ['x', f'--sweeps-dir={sweeps}', f'--xlsx={xlsx}', '--dry-run'])
    organize_sweeps.main()
    out = capsys.readouterr().out
    assert 'eb-a_s8-1.uvx -> set_2026-07-29_070/' in out and 'eb-c_s8-1.uvx -> run_2026-11-27_177/' in out


def test_convert_obs_as_run(tmp_path, monkeypatch):
    """--obs converts one observation of a set on its own: into run_<date>_<LST>_<station> when the set has other
    observations, with only that observation in its calibration_set.yaml."""
    import sys

    import yaml

    from mccs_data_qa import convert_set
    from mccs_data_qa.convert_set import obs_folder, run_folder

    xlsx = tmp_path / 'calibration_sets.xlsx'
    write_calibration_report(_sweeps(), str(xlsx))
    done = []

    def fake_convert(daq_dir, eb_id, out_dir, n_expected, quantise=None):
        done.append((eb_id, out_dir))
        return 's9-2', f'{out_dir}/{eb_id}_s9-2_sweep.uvx'

    monkeypatch.setattr(convert_set, 'convert', fake_convert)
    monkeypatch.setattr(sys, 'argv', ['mccs-convert-set', '20260729070', f'--xlsx={xlsx}', f'--out-dir={tmp_path}',
                                      '--obs=eb-1', '--station=S9-2'])
    with pytest.raises(SystemExit) as e:
        convert_set.main()
    assert e.value.code is False  # Every observation converted
    out = f'{tmp_path}/run_2026-07-29_070_s9-2'
    assert done == [('eb-1', out)]
    meta = yaml.safe_load((tmp_path / 'run_2026-07-29_070_s9-2' / SET_YAML).read_text())
    assert [d['Observation ID'] for d in meta['set_details']] == ['eb-1']
    assert out == obs_folder(tmp_path, 20260729070, '2026-07-29', 'S9-2', 2)
    # A set of one observation keeps the run folder Browse sets always gave it
    assert obs_folder(tmp_path, 20260729070, '2026-07-29', 'S9-2', 1) == run_folder(tmp_path, 20260729070, '2026-07-29')
    assert run_folder(tmp_path, 20260729070, '2026-07-29') == set_folder(tmp_path, 20260729070, '2026-07-29', True)

    monkeypatch.setattr(sys, 'argv', ['mccs-convert-set', '20260729070', f'--xlsx={xlsx}', '--obs=eb-9'])
    with pytest.raises(SystemExit, match='matches 0 observations'):
        convert_set.main()
