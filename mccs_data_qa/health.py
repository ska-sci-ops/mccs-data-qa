"""health: antenna health across calibration sets, from Diagnose's per-set tables in the database folder.

Diagnose (reports/diagnose.py) keeps one row per station, antenna and pol of every set it checks in
`<db>/diagnose/antennas/<set>.parquet`, with each check's grade (0 pass, 1 warn, 2 fail, empty when not run or
flagged) and the values it measured. This module turns those tables into what the report UI's Station health page
(reports/ui/health.py) shows: a grade matrix of antennas against sets, the antenna-pols failing in each station's
newest set (and since when), and one antenna's history. Read-only; it loads without nicegui.

    from mccs_data_qa.health import failures, grade_matrix, load

    df = load('db')
    failures(df)                                  # failing in each station's newest set, and since when
    sets, antennas, z = grade_matrix(df, 's8-1', 'X')
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from mccs_data_qa.calset import diagnose_trends, station_key

FAIL, WARN, PASS = 2, 1, 0
NOT_GRADED = -1  # In grade_matrix(): no check graded the antenna-pol (not run, flagged, or not in that set)
# Columns that describe a row rather than measure the antenna
META = ('set', 'station', 'antenna', 'pol', 'obs_utc_start', 'lst_start_hr', 'freq_mhz', 'flagged', 'diagnosed_utc',
        'cal_run', 'sigma_thr', 'version', 'worst')


def tables_dir(db: str | Path) -> Path:
    """Folder of Diagnose's per-set antenna tables in a database folder."""
    return Path(db) / 'diagnose' / 'antennas'


def signature(db: str | Path) -> tuple:
    """(file name, mtime) of every per-set table, to tell when a Diagnose run adds or replaces one."""
    d = tables_dir(db)
    return tuple(sorted((f.name, f.stat().st_mtime) for f in d.glob('*.parquet'))) if d.is_dir() else ()


def checks(df: pd.DataFrame) -> list[str]:
    """Names of the checks graded in the table, e.g. ['holography', 'uvdist', 'bandpass', 'time', 'cal']."""
    return [c.removeprefix('grade_') for c in df.columns if c.startswith('grade_')]


def measured(df: pd.DataFrame) -> list[str]:
    """Numeric columns holding a measured value (bp_level_dex, corr, ...), not a grade or a description."""
    return [
        c for c in df.columns
        if c not in META and not c.startswith('grade_') and pd.api.types.is_numeric_dtype(df[c])
        and not pd.api.types.is_bool_dtype(df[c])
    ]


def load(db: str | Path) -> pd.DataFrame:
    """Every set's antenna table (see calset.diagnose_trends()), with 'worst', the antenna-pol's worst grade over the
    checks (NA if none graded it), ordered by observation time. Empty if Diagnose kept no tables yet."""
    try:
        df = diagnose_trends(db)
    except FileNotFoundError:
        return pd.DataFrame(columns=['set', 'station', 'antenna', 'pol', 'obs_utc_start', 'worst'])
    grades = [f'grade_{c}' for c in checks(df)]
    df['worst'] = df[grades].max(axis=1, skipna=True).astype('Int8') if grades else pd.NA
    return df.sort_values(['obs_utc_start', 'set', 'station', 'antenna', 'pol'], kind='stable', ignore_index=True)


def stations(df: pd.DataFrame) -> list[str]:
    """The stations in the table, in natural order (s8-1 before s10-1)."""
    return sorted(df['station'].dropna().unique(), key=station_key)


def station_sets(df: pd.DataFrame, station: str) -> pd.DataFrame:
    """One row per set Diagnose checked the station in, oldest first: set, obs_utc_start, lst_start_hr."""
    sel = df[df['station'] == station]
    cols = [c for c in ('set', 'obs_utc_start', 'lst_start_hr') if c in sel]
    return sel[cols].drop_duplicates('set').sort_values(['obs_utc_start', 'set'], ignore_index=True)


def grade_matrix(df: pd.DataFrame, station: str, pol: str) -> tuple[list[str], list[str], np.ndarray]:
    """(sets oldest first, antennas in natural order, worst grade per (antenna, set)) of one station and pol.

    Grades are 0 pass, 1 warn, 2 fail, or NOT_GRADED where no check graded the antenna-pol in that set.
    """
    sel = df[(df['station'] == station) & (df['pol'] == pol)]
    sets = station_sets(df, station)['set'].tolist()
    antennas = sorted(sel['antenna'].unique(), key=station_key)
    worst = sel.pivot_table('worst', 'antenna', 'set', aggfunc='max')
    worst = worst.reindex(index=antennas, columns=sets)
    z = worst.astype('float').fillna(NOT_GRADED).to_numpy().astype(int) if len(antennas) else np.zeros((0, len(sets)), int)
    return sets, antennas, z


def between(df: pd.DataFrame, start=None, end=None, col: str = 'obs_utc_start') -> pd.DataFrame:
    """Rows observed from the start date to the end date, both included (UTC; None for no limit).

    Args:
        df (pd.DataFrame): With a datetime column `col`.
        start, end: Dates, as 'yyyy-mm-dd' strings, dates or Timestamps. An end date takes in its whole day.
    """
    t = pd.to_datetime(df[col])
    keep = pd.Series(True, index=df.index)
    if start:
        keep &= t >= pd.Timestamp(start).normalize()
    if end:
        keep &= t < pd.Timestamp(end).normalize() + pd.Timedelta(days=1)
    return df[keep]


def failing_checks(row: pd.Series, grade: int = FAIL) -> list[str]:
    """The checks that gave this row (one antenna-pol in one set) the grade."""
    return [c.removeprefix('grade_') for c, v in row.items() if c.startswith('grade_') and not pd.isna(v) and v == grade]


def failures(df: pd.DataFrame) -> pd.DataFrame:
    """The antenna-pols failing in each station's newest set, and those that failed in the set before but no longer.

    One row each: station, antenna, pol, status, since, n_sets, checks, set, obs_utc_start, previous.
    - status: 'new' (fails now, passed or warned in the station's previous set that graded it), 'persistent'
      (failed there too), 'first' (fails now, and no earlier set graded it, so it may be new or old) or 'recovered'
      (failed there, passes or warns now).
    - since: obs_utc_start of the first set of the current run of failing sets; n_sets: how many sets that run has.
      Sets that did not grade the antenna-pol (flagged, check not run) neither break nor extend the run.
    - checks: the failing checks in the newest set ('recovered': in the set before); previous: that set's name.
    """
    cols = ['station', 'antenna', 'pol', 'status', 'since', 'n_sets', 'checks', 'set', 'obs_utc_start', 'previous']
    if df.empty:
        return pd.DataFrame(columns=cols)
    keys = ['station', 'antenna', 'pol']
    # Each station's sets in time order; rows no check graded say nothing about the antenna
    order = {
        (st, s): i for st in df['station'].unique() for i, s in enumerate(station_sets(df, st)['set'])
    }
    newest = {st: max((k for k in order if k[0] == st), key=order.get)[1] for st in df['station'].unique()}
    g = df[df['worst'].notna()].copy()
    g['_order'] = [order[k] for k in zip(g['station'], g['set'])]
    g = g.sort_values([*keys, '_order'], ignore_index=True)
    by = g.groupby(keys, sort=False)
    fail = g['worst'].eq(FAIL).fillna(False).to_numpy(dtype=bool)
    pos = by.cumcount().to_numpy()
    size = by['set'].transform('size').to_numpy()
    # Position of each group's last row that is not a failure (-1 if all fail): the failing run starts after it
    last_ok = pd.Series(np.where(fail, -1, pos)).groupby([g[k] for k in keys], sort=False).transform('max').to_numpy()
    prev_fail = by['worst'].shift(1).eq(FAIL).fillna(False).to_numpy(dtype=bool)
    prev_set = by['set'].shift(1)
    last = pos == size - 1
    in_newest = g['set'].to_numpy() == g['station'].map(newest).to_numpy()
    pick = last & in_newest & (fail | prev_fail)
    first_row = np.flatnonzero(pick) - (pos[pick] - (last_ok[pick] + 1))  # Row where the failing run starts
    now = g[pick]
    grades = [c for c in g.columns if c.startswith('grade_')]
    # 'recovered' lists what failed in the set before; the others what fails now
    src = np.where(fail[pick], np.flatnonzero(pick), np.flatnonzero(pick) - 1)
    which = [', '.join(c.removeprefix('grade_') for c in grades if row[c] == FAIL) for _, row in
             g.iloc[src][grades].fillna(-1).iterrows()]
    has_prev = (pos[pick] > 0)
    status = np.select(
        [~fail[pick], ~has_prev, prev_fail[pick]], ['recovered', 'first', 'persistent'], default='new'
    )
    res = pd.DataFrame({
        'station': now['station'].to_numpy(), 'antenna': now['antenna'].to_numpy(), 'pol': now['pol'].to_numpy(),
        'status': status,
        'since': pd.Series(g['obs_utc_start'].to_numpy()[first_row]).where(fail[pick]).to_numpy(),
        'n_sets': np.where(fail[pick], pos[pick] - last_ok[pick], 0),
        'checks': which, 'set': now['set'].to_numpy(), 'obs_utc_start': now['obs_utc_start'].to_numpy(),
        'previous': prev_set[pick].to_numpy(),
    }, columns=cols)
    rank = {'new': 0, 'persistent': 1, 'first': 2, 'recovered': 3}
    key = res['station'].map(station_key).map(tuple)
    return (
        res.assign(_r=res['status'].map(rank), _s=key, _a=res['antenna'].map(station_key).map(tuple))
        .sort_values(['_r', '_s', '_a', 'pol'])
        .drop(columns=['_r', '_s', '_a'])
        .reset_index(drop=True)
    )


def history(df: pd.DataFrame, station: str, antenna: str, pol: str) -> pd.DataFrame:
    """One antenna-pol in every set that checked its station, oldest first: the set, its time and LST, each check's
    grade, 'worst', 'flagged' and the measured values."""
    sel = df[(df['station'] == station) & (df['antenna'] == antenna) & (df['pol'] == pol)]
    grades = [f'grade_{c}' for c in checks(df)]
    keep = ['set', 'obs_utc_start', 'lst_start_hr', 'flagged', 'worst', *grades, *measured(df)]
    return sel[[c for c in keep if c in sel]].sort_values(['obs_utc_start', 'set'], ignore_index=True)
