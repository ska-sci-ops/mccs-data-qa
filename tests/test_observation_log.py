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
