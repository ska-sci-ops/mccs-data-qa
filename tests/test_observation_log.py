import pandas as pd

from mccs_data_qa.reports.ui.observation_log import spider_grid


def test_spider_grid(tmp_path):
    """ Blanks become null, numeric columns get the number filter and UTC Start the date filter. """
    csv = tmp_path / 'latest.csv'
    csv.write_text(
        'Observation ID,Mode,UTC Start,Duration (s)\n'
        'eb-1,correlator,2024-08-05 12:53:19.000,1525.71\n'
        'eb-2,antenna-bandpass,2024-08-01 08:40:11.818,\n'
    )
    cols, rows = spider_grid(csv)
    by = {c['field']: c for c in cols}
    assert by['Duration (s)']['filter'] == 'agNumberColumnFilter'
    assert by['UTC Start']['filter'] == 'agDateColumnFilter'
    assert 'filter' not in by['Mode']  # The grid's default text filter
    assert by['Observation ID']['pinned'] == 'left'
    assert rows[1]['Duration (s)'] is None
    assert [r['_id'] for r in rows] == [0, 1]


def test_set_column(tmp_path):
    """The Set column names an observation's set, by observation and station, else by observation alone."""
    from mccs_data_qa.reports.ui.observation_log import add_sets, obs_sets

    csv = tmp_path / 'latest.csv'
    csv.write_text(
        'Observation ID,Station ID,Mode\n'
        'eb-1,S8-1,correlator\n'
        'eb-1,S9-1,correlator\n'
        'eb-2,S8-1,correlator\n'
        'eb-3,,correlator\n'
        'eb-4,S8-1,station-beam\n'
    )
    details = {
        20261211164: [{'Observation ID': 'eb-1', 'Station ID': 'S8-1'}, {'Observation ID': 'eb-1', 'Station ID': 'S9-1'}],
        20261211176: [{'Observation ID': 'eb-2', 'Station ID': 'S8-1'}, {'Observation ID': 'eb-3', 'Station ID': None}],
        20261211186: [{'Observation ID': 'eb-2', 'Station ID': 'S9-1'}],  # eb-2 alone names two sets
    }
    cols, rows = spider_grid(csv, set_col=True)
    assert cols[0]['field'] == '_set' and cols[0]['pinned'] == 'left'
    assert {r['_set'] for r in rows} == {None}  # Until the workbook is read
    add_sets(rows, obs_sets(details))
    assert [r['_set'] for r in rows] == [20261211164, 20261211164, 20261211176, 20261211176, None]
    assert all('_set' not in r for r in spider_grid(csv)[1])  # Without the workbook, no Set column


def test_local_time_columns(tmp_path):
    """mccs-analyse writes Perth time and Day/Night after UTC Start, leaving every other column as it was; the
    Observation log shows them first, working them out for a CSV written before."""
    from mccs_data_qa.analyse import LOCAL_COLS, write_local_time

    csv = tmp_path / 'latest.csv'
    text = (
        'Observation ID,pb-id,Mode,UTC Start,LST start (hr),Station ID\n'
        'eb-1,1792051273856,correlator,2026-11-27 02:00:07.442,14.2,S8-1\n'  # 10:00 AWST
        'eb-2,,beamformer,2026-11-27 13:30:00.000,1.7,S9-1\n'  # 21:30 AWST
        'eb-3,,beamformer,,,\n'
    )
    csv.write_text(text)
    cols, rows = spider_grid(csv)  # Before: worked out
    assert [c['field'] for c in cols][:6] == ['Observation ID', 'Station ID', 'UTC Start', *LOCAL_COLS,
                                              'LST start (hr)']
    assert [r[LOCAL_COLS[1]] for r in rows] == ['Day', 'Night', None]

    write_local_time(str(csv))
    after = pd.read_csv(csv, dtype=str, keep_default_na=False)
    assert list(after.columns) == ['Observation ID', 'pb-id', 'Mode', 'UTC Start', *LOCAL_COLS, 'LST start (hr)',
                                   'Station ID']
    assert after['pb-id'][0] == '1792051273856'  # Not turned into a float
    assert list(after[LOCAL_COLS[0]]) == ['2026-11-27 10:00:07', '2026-11-27 21:30:00', '']
    assert list(after[LOCAL_COLS[1]]) == ['Day', 'Night', '']
    once = csv.read_text()
    write_local_time(str(csv))
    assert csv.read_text() == once  # Running mccs-analyse again changes nothing
    _, rows2 = spider_grid(csv)
    assert [r[LOCAL_COLS[1]] for r in rows2] == ['Day', 'Night', None]


def test_sweeps_convert_as_runs(tmp_path):
    """Each correlator sweep in a set gets a Convert button and the run folder it converts to."""
    from mccs_data_qa.reports.ui.calsets import SET_YAML
    from mccs_data_qa.reports.ui.observation_log import add_sets, obs_sets, run_state

    csv = tmp_path / 'latest.csv'
    csv.write_text(
        'Observation ID,Station ID,Mode,Sub-mode,on_disk\n'
        'eb-1,S8-1,correlator,sweep,True\n'
        'eb-1,S9-1,correlator,sweep,False\n'
        'eb-2,S8-1,correlator,sweep,True\n'
        'eb-4,S8-1,beamformer,power,True\n'
    )
    details = {
        20261127142: [{'Observation ID': 'eb-1', 'Station ID': 'S8-1'}, {'Observation ID': 'eb-1', 'Station ID': 'S9-1'}],
        20261127177: [{'Observation ID': 'eb-2', 'Station ID': 'S8-1'}],
    }
    info = {20261127142: ('2026-11-27T00:00:00.000', 2), 20261127177: ('2026-11-27T00:00:00.000', 1)}
    cols, rows = spider_grid(csv, set_col=True)
    assert [c['field'] for c in cols][:3] == ['_set', '_action', '_run']
    add_sets(rows, obs_sets(details), info, tmp_path)
    assert [r['_folder'] for r in rows] == [f'{tmp_path}/run_2026-11-27_142_s8-1', f'{tmp_path}/run_2026-11-27_142_s9-1',
                                           f'{tmp_path}/run_2026-11-27_177', None]
    states = [run_state(r, frozenset()) for r in rows]
    assert [s['_action'] for s in states] == ['convert', 'missing', 'convert', None]

    run = tmp_path / 'run_2026-11-27_177'
    run.mkdir()
    (run / SET_YAML).write_text('set_id: 20261127177\n')
    assert run_state(rows[2], frozenset({run.name})) == {'_action': 'reconvert', '_run': run.name}


def test_header_menus():
    """Every page in a header menu is a page, and each page shows once."""
    from mccs_data_qa.reports.ui.report_ui import MENUS, PAGES, QUEUE_AFTER

    in_menus = [p for m in MENUS for p in m[3]]
    assert set(in_menus) <= set(PAGES) and len(in_menus) == len(set(in_menus))
    assert in_menus == ['sets/', 'observations/', 'health/', 'trends/', 'coverage/', 'matrix/', 'events/']
    assert QUEUE_AFTER in PAGES
