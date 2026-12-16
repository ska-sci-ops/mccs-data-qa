import pandas as pd

from mccs_data_qa import analyse, cli
from mccs_data_qa.reports.ui import calsets


def test_on_disk(tmp_path):
    """ --no-spider re-checks and marks rows whose files are gone; the set counts them; Convert is off when none are left. """
    daq, db = tmp_path / 'daq', tmp_path / 'db'
    (daq / 'eb-a' / 'ska-low-mccs' / 'pb-1').mkdir(parents=True)  # eb-b has been deleted
    db.mkdir()
    rows = [
        {'Observation ID': eb, 'pb-id': 'pb-1', 'Station ID': st, 'Mode': 'correlator', 'Sub-mode': 'sweep',
         'UTC Start': '2026-11-17 03:00:00', 'LST start (hr)': 11.0, 'n_files': 385, 'size_mb': 1.0}
        for eb, st in (('eb-a', 's8-1'), ('eb-b', 's8-6'))
    ]
    pd.DataFrame(rows).to_csv(db / 'latest.csv', index=False)

    cli.run_spider(str(daq), outdir=str(db), spider=False, max_workers=2)
    df = pd.read_parquet(db / 'latest.parquet')
    assert dict(zip(df['Observation ID'], df['on_disk'])) == {'eb-a': True, 'eb-b': False}

    # --no-check-exists keeps each row's last check, even once its files are back
    (daq / 'eb-b' / 'ska-low-mccs' / 'pb-1').mkdir(parents=True)
    cli.run_spider(str(daq), outdir=str(db), spider=False, check_exists=False, max_workers=2)
    assert pd.read_parquet(db / 'latest.parquet')['on_disk'].tolist() == [True, False]

    summary, detail = analyse.calibration_sets(analyse.add_derived(df))
    assert summary['On disk'].tolist() == [1]
    assert detail['on_disk'].tolist() == [True, False]
    assert 'Timesteps' not in summary  # Older CSVs have no n_timesteps
    summary, detail = analyse.calibration_sets(analyse.add_derived(df.assign(n_timesteps=[1, 2])))
    assert summary['Timesteps'].tolist() == [2]
    assert detail['n_timesteps'].tolist() == [1, 2]

    row = {'folder': str(tmp_path / 'set')}
    assert calsets.set_row_state(row | {'on_disk': 0}, set())['action'] == 'missing'
    assert calsets.set_row_state(row | {'on_disk': 1}, set())['action'] == 'convert'
    assert calsets.set_row_state(row | {'on_disk': None}, set())['action'] == 'convert'


def test_spider_finds_new_pb_in_known_eb(tmp_path):
    """ A PB added to an EB after that EB was spidered is still picked up; known PBs are not re-read. """
    daq, db = tmp_path / 'daq', tmp_path / 'db'
    for pb in ('1792857000000', '1792857663616'):
        d = daq / 'eb-a' / 'ska-low-mccs' / pb / 'correlator_data'
        d.mkdir(parents=True)
        (d / 'correlation_burst_128_20261127_19808_0.hdf5').write_bytes(b'')  # unreadable: row kept with an error
    db.mkdir()
    pd.DataFrame([{'Observation ID': 'eb-a', 'pb-id': '1792857000000', 'Mode': 'correlator'}]).to_csv(
        db / 'latest.csv', index=False)

    cli.run_spider(str(daq), outdir=str(db), max_workers=2)
    df = pd.read_parquet(db / 'latest.parquet')
    assert df['pb-id'].tolist() == ['1792857000000', '1792857663616']
