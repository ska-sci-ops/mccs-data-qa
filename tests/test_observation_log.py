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
