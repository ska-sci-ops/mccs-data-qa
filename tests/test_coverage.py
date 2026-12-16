"""test_coverage: sweeps by date, LST and station, in mccs_data_qa/coverage.py."""

import pandas as pd

from mccs_data_qa import coverage


def write_log(path):
    rows = []
    # A set of two stations, LST 7.0, night in Perth (02:46 UTC is 10:46 AWST: day)
    for i, st in enumerate(('S8-1', 'S9-2')):
        rows.append({'Observation ID': f'eb-{i}', 'Station ID': st, 'Mode': 'correlator', 'Sub-mode': 'sweep',
                     'UTC Start': '2026-07-29 02:46:00', 'LST start (hr)': 7.0, 'n_files': 385, 'size_mb': 10.0,
                     'on_disk': True})
    # A lone night sweep, failed (wrong file count), and a beamformer observation
    rows.append({'Observation ID': 'eb-9', 'Station ID': 'S8-1', 'Mode': 'correlator', 'Sub-mode': 'sweep',
                 'UTC Start': '2026-08-02 14:00:00', 'LST start (hr)': 19.4, 'n_files': 100, 'size_mb': 2.0,
                 'on_disk': False})
    rows.append({'Observation ID': 'eb-7', 'Station ID': 'S8-1', 'Mode': 'beamformer', 'Sub-mode': 'power',
                 'UTC Start': '2026-08-03 14:00:00', 'LST start (hr)': 19.4, 'n_files': 1, 'size_mb': 1.0,
                 'on_disk': True})
    pd.DataFrame(rows).to_parquet(path, index=False)


def test_coverage(tmp_path):
    csv = tmp_path / 'latest.parquet'
    write_log(csv)
    df = coverage.read_log(csv)
    sw = coverage.sweeps(df)
    assert len(sw) == 3
    assert coverage.stations(df) == ['S8-1', 'S9-2']
    assert len(coverage.sweeps(df, '2026-08-01')) == 1
    assert len(coverage.sweeps(df, stations=['s9-2'])) == 1

    h = coverage.lst_hist(sw)
    assert len(h) == 24 and h.loc[7, 'Day'] == 2 and h.loc[19, 'Failed'] == 1 and h['Night'].sum() == 0
    uh = coverage.utc_hist(sw)
    assert len(uh) == 24 and uh.index.name == 'UTC hour'
    assert uh.loc[2, 'Day'] == 2 and uh.loc[14, 'Failed'] == 1 and uh['Night'].sum() == 0
    m = coverage.monthly(sw)
    assert m.loc['2026-07', 'Total'] == 2 and list(m.columns) == ['S8-1', 'S9-2', 'Total']

    sets = coverage.set_table(sw, tmp_path)
    by = sets.set_index('Set ID')
    assert by.loc[20260729070, 'folder'] == f'{tmp_path}/set_2026-07-29_070'
    assert by.loc[20260802194, 'folder'] == f'{tmp_path}/run_2026-08-02_194'
    assert not by['converted'].any()
    assert coverage.not_converted(sets)['Set ID'].tolist() == [20260729070]  # Runs are left out

    (tmp_path / 'set_2026-07-29_070').mkdir()
    (tmp_path / 'set_2026-07-29_070' / 'calibration_set.yaml').write_text('set_id: 20260729070\n')
    sets = coverage.set_table(sw, tmp_path)
    assert sets.set_index('Set ID').loc[20260729070, 'converted']
    assert coverage.not_converted(sets).empty


def test_coverage_chart_options(tmp_path):
    from mccs_data_qa.reports.ui import coverage_page

    csv = tmp_path / 'latest.parquet'
    write_log(csv)
    df = coverage.read_log(csv)
    sw = coverage.sweeps(df)
    sets = coverage.set_table(sw, tmp_path)
    colors = {'qa_pass': '#0a0', 'qa_fail': '#a00'}

    lst_map = coverage_page.set_map_options(sets, colors, 'LST')
    assert lst_map['yAxis']['name'] == 'LST (h)'
    not_conv_lst = next(s for s in lst_map['series'] if s['name'] == 'Not converted')['data']
    assert not_conv_lst[0]['value'][1] == 7.0

    utc_map = coverage_page.set_map_options(sets, colors, 'UTC')
    assert utc_map['yAxis']['name'] == 'UTC (h)'
    not_conv_utc = next(s for s in utc_map['series'] if s['name'] == 'Not converted')['data']
    assert not_conv_utc[0]['value'][1] == round(2 + 46 / 60, 2)

    lst_bar = coverage_page.hist_options(coverage.lst_hist(sw), colors, 'LST')
    assert lst_bar['xAxis']['name'] == 'LST hour'
    utc_bar = coverage_page.hist_options(coverage.utc_hist(sw), colors, 'UTC')
    assert utc_bar['xAxis']['name'] == 'UTC hour'
