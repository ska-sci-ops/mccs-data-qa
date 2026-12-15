"""test_trends: delay fits across sets, in mccs_data_qa/trends.py."""

import numpy as np
import pandas as pd
import pytest

from mccs_data_qa import trends

SETS = {'set_2026-11-01_100': '2026-11-01 10:00:00', 'set_2026-11-02_100': '2026-11-02 10:00:00',
        'set_2026-11-03_100': '2026-11-03 10:00:00'}
# X delay (ns) of each antenna in each set; the reference antenna a0 differs in set 2, shifting every delay by 5
DELAYS = {
    'set_2026-11-01_100': {'a0': 0.0, 'a1': 1.0, 'a2': 2.0, 'a10': 3.0},
    'set_2026-11-02_100': {'a0': 5.0, 'a1': 6.0, 'a2': 7.0, 'a10': 8.0},
    'set_2026-11-03_100': {'a0': 0.0, 'a1': 1.0, 'a2': 12.0, 'a10': 3.0},  # a2 jumps by 10 ns
}


@pytest.fixture
def files(tmp_path, monkeypatch):
    """Delay fit files of station s8-1 in three sets, read through a fake read_delay_cal."""
    for s, t in SETS.items():
        d = tmp_path / s / 'reports' / 'delay_fit' / 'runA'
        d.mkdir(parents=True)
        (d / 's8-1_delay.cal').write_text('')
        (tmp_path / s / 'calibration_set.yaml').write_text(
            f"set_details:\n- Station ID: S8-1\n  UTC Start: '{t}'\n")

    def fake(path, mtime):
        s = path.split('/')[-5]
        names = list(DELAYS[s])
        out = []
        for pol in 'XY':
            out.append(pd.DataFrame({'antenna': names, 'pol': pol, 'delay_ns': [DELAYS[s][a] for a in names],
                                     'delay_err_ns': 0.01, 'coherence': 0.9, 'resid_deg': 3.0,
                                     # Near ±180, so taking off the set's mean must wrap
                                     'phase_deg': [170.0, -170.0, 175.0, 180.0],
                                     'flagged': [False, False, False, s.endswith('01_100')]}))
        df = pd.concat(out, ignore_index=True)
        df['ref_ant'] = 'a0'
        return df

    monkeypatch.setattr(trends, 'read_delay_cal', fake)
    return trends.delay_files(tmp_path)


def test_index(files):
    assert len(files) == 3 and trends.stations(files) == ['s8-1']
    assert trends.runs(files, 's8-1') == [('runA', 3)]


def test_station_delays(files):
    df = trends.station_delays(files, 's8-1')
    assert list(df['set'].unique()) == list(SETS)  # In time order
    x = df[df['pol'] == 'X'].set_index(['set', 'antenna'])
    # Each set's median is taken off, so the change of reference antenna in set 2 cancels out
    assert x.loc[('set_2026-11-01_100', 'a1'), 'delay_rel'] == pytest.approx(0.0)  # Median of 0, 1, 2 (a10 flagged)
    assert x.loc[('set_2026-11-02_100', 'a1'), 'delay_rel'] == pytest.approx(-0.5)  # Median of 5, 6, 7, 8 is 6.5
    assert np.isnan(x.loc[('set_2026-11-01_100', 'a10'), 'delay_rel'])  # Flagged
    stats = trends.antenna_stats(df, 'X').set_index('antenna')
    # One jump in three sets barely moves a robust spread, but stands out as the largest change
    assert stats['max_dev_ns'].idxmax() == 'a2' and stats.loc['a2', 'max_dev_set'] == 'set_2026-11-03_100'
    assert stats.loc['a10', 'n_flagged'] == 1 and stats.loc['a10', 'n_sets'] == 3
    sets, ants, z = trends.matrix(df, 'X', 'dev')
    assert ants == ['a0', 'a1', 'a2', 'a10'] and sets == list(SETS)
    assert np.isnan(z[3, 0]) and z.shape == (4, 3)
    assert trends.history(df, 'a2', 'Y')['set'].tolist() == list(SETS)


def test_date_range(files):
    df = trends.station_delays(files, 's8-1', start='2026-11-02', end='2026-11-02')
    assert df['set'].unique().tolist() == ['set_2026-11-02_100']
    assert trends.station_delays(files, 's8-1', run='other').empty


def test_antenna_flagged_in_every_set(files):
    """An antenna with no unflagged fit is listed with no spread or change, rather than failing the table."""
    df = trends.station_delays(files, 's8-1')
    gone = df['antenna'] == 'a1'
    df.loc[gone, 'flagged'] = True
    df.loc[gone, ['delay_rel', 'dev']] = np.nan
    stats = trends.antenna_stats(df, 'X').set_index('antenna')
    assert np.isnan(stats.loc['a1', 'spread_ns']) and np.isnan(stats.loc['a1', 'max_dev_ns'])
    assert pd.isna(stats.loc['a1', 'max_dev_set']) and stats.loc['a1', 'n_flagged'] == 3
    assert stats.index[-1] == 'a1'  # Last: nothing to rank it by


def test_phase_offset(files):
    """Phases are taken relative to each set's circular mean over unflagged antennas, wrapped to ±180."""
    df = trends.station_delays(files, 's8-1')
    x = df[(df['pol'] == 'X') & (df['set'] == 'set_2026-11-02_100')].set_index('antenna')['phase_rel']
    # Mean of 170, -170, 175, 180 is about 178.75: each less that, wrapped, not about ±350
    assert x.abs().max() < 15
    assert x['a0'] == pytest.approx(-8.75, abs=0.1) and x['a1'] == pytest.approx(11.25, abs=0.1)
    assert np.isnan(df[(df['set'] == 'set_2026-11-01_100') & (df['antenna'] == 'a10')]['phase_rel']).all()


def test_colour_scale():
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui.trends_page import color_range, precision

    z = np.array([[0.80, 0.95, 0.999, 1.0]])
    lo, hi, _ = color_range(z, 'coherence')
    assert hi <= 1.0 and lo < 0.85
    assert precision(lo, hi) == 2  # 0.80 to 1.00, not 1 to 1
    assert precision(-30, 30) == 0 and precision(0, 0.002) == 4
    lo, hi, _ = color_range(np.array([[-179.0, 0.0, 179.0]]), 'phase_rel')
    assert (lo, hi) == (-hi, hi) and hi <= 180
