"""coverage.py: Which sweeps were taken, when (date, LST, day or night) and by which stations, for the report UI's
Coverage page.

From mccs-spider's `latest.parquet`, with the derived columns and set grouping of analyse.py, so the numbers match the
analysis workbook. Free of the UI, so notebooks can call it too.
"""

from pathlib import Path

import pandas as pd

from mccs_data_qa import analyse, obslog
from mccs_data_qa.calset import station_key


def read_log(path: str | Path) -> pd.DataFrame:
    """The observation log (obslog.latest()) with analyse.py's derived columns (QA Status, Day/Night, LST Hour Bin, ...)."""
    df = obslog.read(path, keep_default_na=False, na_values=[''], dtype={'Mode': str, 'Sub-mode': str})
    df['Mode'] = df['Mode'].fillna('')
    df['Sub-mode'] = df['Sub-mode'].fillna('')
    return analyse.add_derived(df)


def sweeps(df: pd.DataFrame, start=None, end=None, stations=()) -> pd.DataFrame:
    """The correlator sweeps, from the start to the end UTC date (both included, None for no limit), of the stations
    (all if none given)."""
    sw = df[(df['Mode'] == 'correlator') & (df['Sub-mode'] == 'sweep')]
    t = pd.to_datetime(sw['UTC Start'], errors='coerce')
    keep = t.notna()
    if start:
        keep &= t >= pd.Timestamp(start).normalize()
    if end:
        keep &= t < pd.Timestamp(end).normalize() + pd.Timedelta(days=1)
    if stations:
        keep &= sw['Station ID'].astype(str).str.lower().isin({s.lower() for s in stations})
    return sw[keep]


def stations(df: pd.DataFrame) -> list[str]:
    """Stations with sweeps, in natural order."""
    sw = sweeps(df)
    return sorted(sw['Station ID'].dropna().astype(str).unique(), key=lambda s: station_key(s.lower()))


def set_table(sw: pd.DataFrame, root: str | Path) -> pd.DataFrame:
    """analyse.calibration_sets() of the sweeps, with each set's 'folder' and whether it is 'converted' (holds a
    calibration_set.yaml). Single-observation sets are runs (run_<date>_<LST> folders)."""
    from mccs_data_qa.convert_set import set_folder

    if sw.empty:
        return pd.DataFrame(columns=['Set ID', 'Date (UTC)', 'LST (hr)', 'UTC Time', 'Day/Night (AWST)',
                                     'Observations', 'Stations', 'Failed', 'Status', 'folder', 'converted'])
    summary, _ = analyse.calibration_sets(sw.copy())
    summary['folder'] = [set_folder(root, s, d, n == 1) for s, d, n in
                         zip(summary['Set ID'], summary['Date (UTC)'], summary['Observations'], strict=True)]
    summary['converted'] = [(Path(f) / 'calibration_set.yaml').exists() for f in summary['folder']]
    return summary


def hour_hist(sw: pd.DataFrame, col: str = 'LST Hour Bin', name: str = 'LST hour') -> pd.DataFrame:
    """Successful sweeps per hour (0-23), by Day and Night (AWST); plus Failed."""
    hr = sw[col]
    ok = sw['QA Status'] == 'Success'
    out = pd.DataFrame({
        'Day': hr[ok & (sw['Day/Night (AWST)'] == 'Day')].value_counts(),
        'Night': hr[ok & (sw['Day/Night (AWST)'] == 'Night')].value_counts(),
        'Failed': hr[~ok].value_counts(),
    })
    return out.reindex(range(24), fill_value=0).fillna(0).astype(int).rename_axis(name)


def lst_hist(sw: pd.DataFrame) -> pd.DataFrame:
    """Successful sweeps per LST hour (0-23), by Day and Night (AWST); plus Failed."""
    return hour_hist(sw, 'LST Hour Bin', 'LST hour')


def utc_hist(sw: pd.DataFrame) -> pd.DataFrame:
    """Successful sweeps per UTC hour (0-23), by Day and Night (AWST); plus Failed."""
    return hour_hist(sw, 'UTC Hour Bin', 'UTC hour')


def monthly(sw: pd.DataFrame) -> pd.DataFrame:
    """Successful sweeps per month (rows, 'yyyy-mm') and station (columns, natural order), with a Total column."""
    ok = sw[sw['QA Status'] == 'Success']
    if ok.empty:
        return pd.DataFrame()
    p = pd.crosstab(pd.to_datetime(ok['UTC Start']).dt.strftime('%Y-%m'), ok['Station ID'].astype(str))
    p = p[sorted(p.columns, key=lambda s: station_key(s.lower()))]
    p['Total'] = p.sum(axis=1)
    return p.sort_index().rename_axis('Month')


def not_converted(sets: pd.DataFrame) -> pd.DataFrame:
    """Sets (more than one observation) still on the server but not converted here, oldest first: convert them
    before the server deletes them."""
    if sets.empty or 'On disk' not in sets:
        return sets.iloc[0:0]
    keep = (sets['Observations'] > 1) & ~sets['converted'] & (pd.to_numeric(sets['On disk'], errors='coerce') > 0)
    return sets[keep].sort_values('UTC Time', ignore_index=True)
