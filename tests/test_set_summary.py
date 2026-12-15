"""test_set_summary: one row per station of a set from its reports' results, in mccs_data_qa/set_summary.py."""

import json

import numpy as np
import pandas as pd

from mccs_data_qa import set_summary
from mccs_data_qa.reports.ui.summary_view import column_defs, report_of


def test_delay_stats():
    """Spread and coherence leave out flagged antennas and the reference antenna (zero residual)."""
    delay = np.array([[0.0, 0.0], [1.0, 2.0], [2.0, 2.0], [3.0, 2.0], [50.0, 50.0]])
    fit = {
        'delay_ns': delay,
        'flags': np.array([[False, False]] * 4 + [[True, False]]),
        'resid_rms': np.array([[0.0, 0.0]] + [[0.1, 0.1]] * 4),
        'coherence': np.array([[1.0, 1.0], [0.9, 0.9], [0.8, 0.8], [0.7, 0.7], [0.1, 0.6]]),
        'ref_ant': 'a0',
    }
    s = set_summary.delay_stats(fit)
    assert (s['dly_ref'], s['dly_flag_x'], s['dly_flag_y']) == ('a0', 1, 0)
    assert s['dly_spread_x'] == round(1.4826 * 1.0, 3)  # 1, 2, 3 ns: MAD 1
    assert s['dly_spread_y'] == 0.0  # 2, 2, 2 and the outlier 50: MAD 0
    assert s['dly_coherence'] == 0.8  # Median of 0.9, 0.8, 0.7 (X) and 0.9, 0.8, 0.7, 0.6 (Y)


def test_diagnose_counts():
    df = pd.DataFrame({
        'station': ['s8-1'] * 4 + ['S9-1'],
        'grade_a': pd.array([2, 1, 0, pd.NA, 1], dtype='Int8'),
        'grade_b': pd.array([1, 0, pd.NA, pd.NA, 2], dtype='Int8'),
        'flagged': [False, False, False, True, False],
    })
    assert set_summary.diagnose_counts(df) == {
        's8-1': {'dg_fail': 1, 'dg_warn': 1, 'dg_flagged': 1},
        's9-1': {'dg_fail': 1, 'dg_warn': 0, 'dg_flagged': 0},
    }


def test_summary(tmp_path):
    """Rows for every station a report covers or the set lists, in natural order, with the reports that ran."""
    rep = tmp_path / 'reports'
    (rep / 'quicklook').mkdir(parents=True)
    (rep / 'quicklook' / 'flags.json').write_text(json.dumps({'s10-1': 3, 's8-1': 2}))
    (rep / 'quicklook' / 'qa.json').write_text(json.dumps({'stations': {'s8-1': {'status': 'degraded'}}}))
    (rep / 'sensitivity').mkdir()
    pd.DataFrame({'a_over_t_i_st': [np.nan, 1.0, 2.0, 3.0], 'sefd_i_st': [1000.0, 2000.0, np.nan, 3000.0]}).to_csv(
        rep / 'sensitivity' / 's8-1_sensitivity_i.csv')
    (rep / 'diagnose').mkdir()
    (rep / 'diagnose' / 'antennas.parquet').write_bytes(b'not parquet')  # Unreadable: reported, the rest shown

    out = set_summary.summary(tmp_path, stations=['S9-2'])
    assert [r['station'] for r in out['rows']] == ['s8-1', 's9-2', 's10-1']
    s8 = out['rows'][0]
    assert (s8['ql_flagged'], s8['ql_qa'], s8['sens_a_over_t'], s8['sens_sefd']) == (2, 'degraded', 2.0, 2000.0)
    assert out['rows'][1] == {'station': 's9-2'}
    assert out['sources'] == {'quicklook': 'quicklook', 'sensitivity': 'sensitivity'}
    assert set(out['errors']) == {'diagnose'}
    assert out['cal_run'] is None and out['delay_run'] is None
    sig = set_summary.signature(tmp_path)
    assert {name for name, _ in sig} == {'flags.json', 'qa.json', 'antennas.parquet', 's8-1_sensitivity_i.csv'}


def test_columns():
    """Every summary column belongs to a report, and the grid shows only the reports that ran."""
    assert all(report_of(k) for k in set_summary.COLUMNS if k != 'station')
    cols = column_defs({'quicklook', 'diagnose'})
    assert [c.get('groupId') for c in cols] == [None, 'quicklook', 'diagnose']
    assert cols[0]['field'] == 'station'
