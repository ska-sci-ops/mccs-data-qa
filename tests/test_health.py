"""test_health: antenna health across sets from Diagnose's per-set tables, in mccs_data_qa/health.py."""

import pandas as pd
import pytest
from mccs_data_qa import health

# Worst grade of (antenna, pol) per set of station s8-1, oldest set first; None: no check graded it
S8 = {
    ('a1', 'X'): [0, 2, 2],  # Failing since set 2: persistent
    ('a2', 'X'): [0, 0, 2],  # new
    ('a3', 'X'): [2, 2, 0],  # recovered
    ('a4', 'X'): [2, None, 2],  # An ungraded set neither breaks nor extends the run: persistent, 2 sets
    ('a5', 'X'): [2, 0, 1],  # Healthy now, and not failing in the set before: not listed
    ('a6', 'X'): [2, 2, None],  # Not graded in the newest set: not listed
    ('a10', 'X'): [0, 1, 2],  # new; natural sort puts it after a2
}
SETS = ['set_2026-12-01_100', 'set_2026-12-02_100', 'set_2026-12-03_100']


def write_tables(db, rows_by_set):
    d = health.tables_dir(db)
    d.mkdir(parents=True)
    for s, rows in rows_by_set.items():
        pd.DataFrame(rows).to_parquet(d / f'{s}.parquet')


def rows(station, grades_by_ant, sets):
    """Diagnose-like rows: the worst grade goes in grade_uvdist, with bandpass passing unless the row is ungraded."""
    out = {s: [] for s in sets}
    for (ant, pol), grades in grades_by_ant.items():
        for i, (s, g) in enumerate(zip(sets, grades)):
            out[s].append({
                'set': s, 'station': station, 'antenna': ant, 'pol': pol,
                'obs_utc_start': pd.Timestamp('2026-12-01') + pd.Timedelta(days=i),
                'lst_start_hr': 10.0, 'flagged': g is None,
                'grade_uvdist': pd.NA if g is None else g, 'grade_bandpass': pd.NA if g is None else 0,
                'corr': 1.0 + i,
            })
    types = {'grade_uvdist': 'Int8', 'grade_bandpass': 'Int8'}
    return {s: pd.DataFrame(r).astype(types) for s, r in out.items()}


@pytest.fixture
def db(tmp_path):
    tables = rows('s8-1', S8, SETS)
    # s10-3 is only in the newest set: its failures can't be called new
    one = rows('s10-3', {('b1', 'Y'): [2]}, SETS[-1:])
    tables[SETS[-1]] = pd.concat([tables[SETS[-1]], one[SETS[-1]]], ignore_index=True)
    write_tables(tmp_path, {s: t for s, t in tables.items()})
    return tmp_path


def test_load_and_matrix(db):
    df = health.load(db)
    assert health.stations(df) == ['s8-1', 's10-3']
    assert health.checks(df) == ['uvdist', 'bandpass']
    assert health.measured(df) == ['corr']
    sets, ants, z = health.grade_matrix(df, 's8-1', 'X')
    assert sets == SETS
    assert ants == ['a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a10']
    assert z[ants.index('a4')].tolist() == [2, health.NOT_GRADED, 2]
    assert z[ants.index('a10')].tolist() == [0, 1, 2]
    # A pol the station has no rows for
    assert health.grade_matrix(df, 's8-1', 'Y')[2].shape == (0, 3)


def test_failures(db):
    f = health.failures(health.load(db))
    got = {(r.station, r.antenna): (r.status, r.n_sets) for r in f.itertuples()}
    assert got == {
        ('s8-1', 'a1'): ('persistent', 2),
        ('s8-1', 'a2'): ('new', 1),
        ('s8-1', 'a10'): ('new', 1),
        ('s8-1', 'a3'): ('recovered', 0),
        ('s8-1', 'a4'): ('persistent', 2),
        ('s10-3', 'b1'): ('first', 1),
    }
    # New first, then persistent, first look and recovered; stations and antennas in natural order
    assert list(zip(f.status, f.antenna)) == [
        ('new', 'a2'), ('new', 'a10'), ('persistent', 'a1'), ('persistent', 'a4'), ('first', 'b1'),
        ('recovered', 'a3'),
    ]
    a1 = f[f.antenna == 'a1'].iloc[0]
    assert a1.since == pd.Timestamp('2026-12-02') and a1.set == SETS[-1] and a1.previous == SETS[1]
    assert a1.checks == 'uvdist'
    a4 = f[f.antenna == 'a4'].iloc[0]
    assert a4.since == pd.Timestamp('2026-12-01') and a4.previous == SETS[0]  # The ungraded set is skipped
    rec = f[f.antenna == 'a3'].iloc[0]
    assert pd.isna(rec.since) and rec.checks == 'uvdist'  # What failed in the set before
    assert pd.isna(f[f.antenna == 'b1'].iloc[0].previous)


def test_history(db):
    h = health.history(health.load(db), 's8-1', 'a4', 'X')
    assert h['set'].tolist() == SETS
    assert h['worst'].isna().tolist() == [False, True, False]
    assert h['corr'].tolist() == [1.0, 2.0, 3.0]
    assert {'grade_uvdist', 'grade_bandpass', 'lst_start_hr', 'flagged'} <= set(h.columns)


def test_no_tables(tmp_path):
    df = health.load(tmp_path)
    assert df.empty and health.failures(df).empty
    assert health.signature(tmp_path) == ()


def test_between_dates(db):
    """The heatmap's date range: both ends included, the end date taking in its whole day."""
    df = health.load(db)
    df = df[df['station'] == 's8-1']  # s10-3's one row is dated with the first set
    assert set(health.between(df, '2026-12-02', '2026-12-03')['set']) == set(SETS[1:])
    assert set(health.between(df, None, '2026-12-01')['set']) == {SETS[0]}
    assert len(health.between(df)) == len(df)
    sets, _, _ = health.grade_matrix(health.between(df, '2026-12-02'), 's8-1', 'X')
    assert sets == SETS[1:]
