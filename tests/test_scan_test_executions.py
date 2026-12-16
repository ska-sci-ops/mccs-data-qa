import json

import pandas as pd

from mccs_data_qa import obslog
from mccs_data_qa.scan_test_executions import OBSERVER, main


def touch(p, text=''):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_scan(tmp_path):
    root, dbdir = tmp_path / 'te', tmp_path / 'db'
    # 12:00 AWST = 04:00 UTC
    touch(root / '03.FrequencySweep/s8-1_2026-01-01_120000/results.json')
    touch(root / '06.Calibration/s8-1_2026-01-01_130000/quality.txt', 'Healthy\n')
    touch(root / '06.Calibration/s8-1_2026-01-01_130000/s8-1_eb-1j7kgttwxj15_2026-01-01T05_calib_gain.svg')
    touch(root / '09.DriftScan/s8-1_2026-01-03_120000/results.json',
          json.dumps({'outputs': {'daq_path': '/home/jovyan/daq-data/eb-t0001-20260103-00008/ska-low-mccs/44'}}))
    touch(root / 'FrequencySweepMultiple/multiple_2026-01-02_120000/s8-1/x.json')
    touch(root / 'FrequencySweepMultiple/multiple_2026-01-02_120000/s9-2/x.json')
    touch(root / 'Initialise/s8-1_2026-01-01_110000/Initialise.ipynb')  # makes no EB
    ids = ['a', 'b', 'c', 'd', 'e', 'eb-1j7kgttwxj15', 'eb-t0001-20260103-00008']
    db = pd.DataFrame({
        'Observation ID': ids,
        'Station ID': ['S8-1', 'S8-1', 'S8-1', 'S9-2', 'S8-1', 'S8-1', 'S8-1'],
        'Mode': ['correlator'] * 6 + ['beamformer'],
        'UTC Start': ['2026-01-01 04:02:00', '2026-01-01 06:00:00',  # a in window, b too late
                      '2026-01-02 04:05:00', '2026-01-02 04:05:00', '2026-01-01 03:00:00',  # c,d multi; e too early
                      '2026-01-01 08:03:00', '2026-01-03 04:30:00'],  # named by a file / by results.json
        'intent': [None, None, 'mine', None, None, None, None], 'notes': None, 'Observer': None, 'reference': None})
    dbdir.mkdir()
    obslog.write(db, dbdir / obslog.NAME)
    main([str(root), '--db', str(dbdir)])
    # a later scan corrects rows it filled itself, and leaves a human's rows alone
    log = obslog.read(dbdir / obslog.NAME)
    log.loc[log['Observation ID'] == 'a', ['intent', 'Observer']] = ['wrong', OBSERVER]
    log.loc[log['Observation ID'] == 'd', ['intent', 'Observer']] = ['human', 'Jo']
    obslog.write(log, dbdir / obslog.NAME)
    main([str(root), '--db', str(dbdir)])
    out = obslog.read(dbdir / obslog.NAME).set_index('Observation ID')
    assert out.loc['a', 'reference'] == '03.FrequencySweep/s8-1_2026-01-01_120000'
    assert out.loc['eb-1j7kgttwxj15', 'reference'].startswith('06.Calibration/')  # outside the window: the file names it
    assert out.loc['eb-1j7kgttwxj15', 'notes'] == 'Quality: Healthy'
    assert out.loc['eb-t0001-20260103-00008', 'intent'] == 'Station beam drift scan (SFT)'  # named by results.json
    assert out.loc['c', 'intent'] == 'mine' and pd.isna(out.loc['c', 'reference'])  # a person's intent: row left alone
    assert out.loc['d', 'intent'] == 'human' and out.loc['d', 'Observer'] == 'Jo'  # edited after the first scan
    assert out.loc['a', 'intent'] == 'Station frequency sweep (SFT)'
    assert out.loc[['b', 'e'], 'Observer'].isna().all()
    assert set(out.Observer.dropna()) == {OBSERVER, 'Jo'}
