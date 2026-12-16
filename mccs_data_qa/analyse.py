""" spider/analyse.py -- build the observation-log analysis workbook from db/latest.parquet.

Run after the spider:  mccs-analyse [latest.parquet] [out.xlsx] [calibration.xlsx]
Needs: pandas, xlsxwriter.
"""

import os
import sys
from pathlib import Path

import pandas as pd

from mccs_data_qa import obslog

HOURS = range(24)
# Valid sweep file counts: 64-448 (385, night); daytime starts at 128 to avoid the sun,
# and ends at 425 since 425-448 is RFI-dominated: 128-448 (321), 128-425 (298), 64-425 (362).
VALID_SWEEP_FILES = {385, 321, 298, 362}


def add_derived(df: pd.DataFrame) -> pd.DataFrame:
    """ Derived columns, same logic as the formula columns in the hand-made workbook. """
    t = pd.to_datetime(df['UTC Start'], errors='coerce')
    sweep = (df['Mode'] == 'correlator') & (df['Sub-mode'] == 'sweep')
    failed = sweep & ~df['n_files'].isin(VALID_SWEEP_FILES)

    df['QA'] = failed.map({True: 'Failed', False: ''})
    df['Month Bin'] = t.dt.to_period('M').dt.to_timestamp()
    df['QA Status'] = ''
    df.loc[sweep, 'QA Status'] = failed[sweep].map({True: 'Failed', False: 'Success'})
    df['Successful Sweep Flag'] = (df['QA Status'] == 'Success').astype(int)
    local = t + pd.Timedelta(hours=8)
    df['Perth Local Time (AWST)'] = local
    df['Day/Night (AWST)'] = ((local.dt.hour >= 6) & (local.dt.hour < 18)).map({True: 'Day', False: 'Night'})
    df.loc[local.isna(), 'Day/Night (AWST)'] = ''
    df['LST Hour Bin'] = (pd.to_numeric(df['LST start (hr)'], errors='coerce') % 24).floordiv(1)
    df['UTC Hour Bin'] = t.dt.hour
    return df


LOCAL_COLS = ('Perth Local Time (AWST)', 'Day/Night (AWST)')  # Written into the log by write_local_time()


def write_local_time(path: str) -> Path:
    """ Add (or refresh) the Perth local time and Day/Night columns of the log, after UTC Start, so the Observation
    log shows them beside UTC Start and LST start (hr). Returns the Parquet file written: beside `path`, so an old
    latest.csv becomes latest.parquet.
    """
    out = Path(path).with_suffix('.parquet')
    df = obslog.read(path)
    if 'UTC Start' not in df:
        return out
    local = pd.to_datetime(df['UTC Start'], errors='coerce') + pd.Timedelta(hours=8)
    awst = local.dt.strftime('%Y-%m-%d %H:%M:%S')
    day = ((local.dt.hour >= 6) & (local.dt.hour < 18)).map({True: 'Day', False: 'Night'}).where(local.notna())
    df = df.drop(columns=[c for c in LOCAL_COLS if c in df])
    at = df.columns.get_loc('UTC Start') + 1
    df.insert(at, LOCAL_COLS[0], awst)
    df.insert(at + 1, LOCAL_COLS[1], day)
    obslog.write(df, out)
    return out


def volume_summary(df: pd.DataFrame) -> pd.DataFrame:
    g = df.groupby(['Mode', 'Sub-mode'], sort=False)
    s = pd.DataFrame({
        'Total Size (MB)': g['size_mb'].sum(),
        'Observation Count': g.size(),
        'QA Failed Count': g['QA'].apply(lambda q: (q == 'Failed').sum()),
    }).reset_index()
    s['Share of Total'] = s['Total Size (MB)'] / s['Total Size (MB)'].sum()
    s['Chart Label'] = s['Mode'] + ' (' + s['Sub-mode'] + ')'
    s['QA Fail Rate'] = s['QA Failed Count'] / s['Observation Count']
    s = s.sort_values('Total Size (MB)', ascending=False, ignore_index=True)
    total = {'Mode': 'Total', 'Total Size (MB)': s['Total Size (MB)'].sum(),
             'Observation Count': s['Observation Count'].sum(), 'Share of Total': s['Share of Total'].sum()}
    return pd.concat([s, pd.DataFrame([total])], ignore_index=True)


def monthly_pivot(df: pd.DataFrame) -> pd.DataFrame:
    d = df.assign(**{'Station ID': df['Station ID'].fillna('(blank)')})
    p = d.pivot_table(index='Month Bin', columns='Station ID', values='Successful Sweep Flag',
                      aggfunc='sum', margins=True, margins_name='Grand Total')
    p.index = [i.strftime('%Y-%m') if isinstance(i, pd.Timestamp) else i for i in p.index]
    return p.rename_axis('Month')


def hour_hist(df: pd.DataFrame, col: str) -> pd.DataFrame:
    sw = df[(df['Mode'] == 'correlator') & (df['Sub-mode'] == 'sweep')]
    sw = sw.assign(**{'Station ID': sw['Station ID'].fillna('(blank)')})
    h = pd.crosstab(sw[col], sw['Station ID']).reindex(HOURS, fill_value=0)
    h['Total'] = h.sum(axis=1)
    return h.rename_axis(col.replace(' Bin', ''))


def set_id(date, lst) -> int:
    """ Stable Set ID from a set's grouping key: yyyymmdd * 1000 + LST in 0.1 hr (2026-09-15, 14.4 -> 20260915144).

    Derived from the set itself, not its position, so adding or deleting other data never renumbers a set.
    """
    return int(pd.Timestamp(date).strftime('%Y%m%d')) * 1000 + round(float(lst) * 10)


def calibration_sets(df: pd.DataFrame):
    """ Group correlator sweeps taken on the same UTC day at the same LST (0.1 hr, as in the CSV).

    A set is usually several stations sweeping simultaneously (a calibration run); a group of one observation
    is a single-station run (Observations == 1), hidden by default in the report UI.
    An observation is failed if QA == 'Failed' or spider recorded an error.
    Returns (summary, detail) DataFrames.
    """
    sw = df[(df['Mode'] == 'correlator') & (df['Sub-mode'] == 'sweep')].copy()
    sw['Date (UTC)'] = pd.to_datetime(sw['UTC Start'], errors='coerce').dt.date
    sw['UTC Time'] = pd.to_datetime(sw['UTC Start'], errors='coerce')
    sw['LST (hr)'] = pd.to_numeric(sw['LST start (hr)'], errors='coerce').round(1)
    sw['Station ID'] = sw['Station ID'].fillna('(blank)')
    err = sw['error'].fillna('') if 'error' in sw else ''
    sw['Failed'] = (sw['QA'] == 'Failed') | (err != '')
    sw = sw.dropna(subset=['Date (UTC)', 'LST (hr)'])

    keys = ['Date (UTC)', 'LST (hr)']
    sw = sw.sort_values(keys + ['Station ID'])
    sw['Set ID'] = [set_id(d, l) for d, l in zip(sw['Date (UTC)'], sw['LST (hr)'])]
    sw['Status'] = sw['Failed'].map({True: 'FAILED', False: 'OK'})

    sw['failed_station'] = sw['Station ID'].where(sw['Failed'], '').replace('', pd.NA)
    sw['failed_station'] = sw['failed_station'].fillna('')
    g = sw.groupby('Set ID', sort=False)
    summary = pd.DataFrame({
        'Date (UTC)': g['Date (UTC)'].first(), 'LST (hr)': g['LST (hr)'].first(),
        'UTC Time': g['UTC Time'].min(), 'Perth Local Time (AWST)': g['Perth Local Time (AWST)'].min(),
        'Day/Night (AWST)': g['Day/Night (AWST)'].first(),
        'Observations': g.size(), 'Stations': g['Station ID'].apply(lambda s: ', '.join(sorted(set(s)))),
        'Failed': g['Failed'].sum(),
        'Failed stations': g['failed_station'].agg(lambda x: ', '.join(v for v in x if v)),
    }).reset_index()
    summary['Status'] = summary['Failed'].map(lambda n: 'FAILED' if n else 'OK')
    if 'on_disk' in sw:  # Written by mccs-spider; absent from older CSVs
        sw['on_disk'] = sw['on_disk'].astype(str).str.lower() == 'true'
        # Observations of the set still on the server
        summary['On disk'] = summary['Set ID'].map(sw.groupby('Set ID')['on_disk'].sum())
    if 'n_timesteps' in sw:  # Most timesteps of the set's observations; absent from older CSVs
        summary['Timesteps'] = summary['Set ID'].map(pd.to_numeric(sw['n_timesteps'], errors='coerce').groupby(sw['Set ID']).max())
    cols = ['Set ID', 'Date (UTC)', 'LST (hr)', 'Station ID', 'Observation ID', 'pb-id', 'UTC Start',
            'Perth Local Time (AWST)', 'Day/Night (AWST)',
            'n_channel', 'n_timesteps', 'n_files', 'Duration (s)', 'Status', 'error', 'on_disk']
    detail = sw[[c for c in cols if c in sw.columns]]
    return summary, detail


SETS, DETAILS = 'calibration_sets.parquet', 'calibration_set_details.parquet'


def set_files(db: str | Path) -> tuple[Path, Path]:
    """The Parquet files of the calibration sets in a database folder: (the sets, their observations)."""
    return Path(db) / SETS, Path(db) / DETAILS


def write_calibration_report(df: pd.DataFrame, out: str):
    """Write the calibration sets to the workbook `out` and, beside it, the two Parquet files the report UI reads."""
    summary, detail = calibration_sets(df)
    sets, details = set_files(Path(out).parent)
    obslog.write(detail, details)  # The sets last: the page reloads when they change
    obslog.write(summary, sets)
    # Write beside it, then swap in, so the report UI (which polls the file) never reads it half-written
    tmp = f'{out}.tmp.xlsx'  # pandas checks the extension
    with pd.ExcelWriter(tmp, engine='xlsxwriter', datetime_format='yyyy-mm-dd hh:mm:ss') as xw:
        red = xw.book.add_format({'bg_color': '#F4B6B6'})
        for name, t in (('Calibration Sets', summary), ('Set Details', detail)):
            t.to_excel(xw, sheet_name=name, index=False)
            ws = xw.sheets[name]
            ws.autofilter(0, 0, len(t), len(t.columns) - 1)
            ws.freeze_panes(1, 0)
            col = t.columns.get_loc('Status')
            ws.conditional_format(1, 0, len(t), len(t.columns) - 1,
                                  {'type': 'formula', 'criteria': f'=${chr(65 + col)}2="FAILED"', 'format': red})
    os.replace(tmp, out)
    multi = summary['Observations'] > 1
    print(f"Wrote {out}: {int(multi.sum())} sets, {int((summary['Status'][multi] == 'FAILED').sum())} with failures; "
          f"{int((~multi).sum())} single-station runs")


def main(log='db/latest.parquet', out='db/observation_log_analysis.xlsx', cal_out='db/calibration_sets.xlsx'):
    log = write_local_time(log)
    print(f"Wrote {', '.join(LOCAL_COLS)} into {log}")
    df = obslog.read(log)
    df['Mode'] = df['Mode'].fillna('')
    df['Sub-mode'] = df['Sub-mode'].fillna('')   # antenna-bandpass sub-mode is ' ' -- preserved
    df = add_derived(df)
    write_calibration_report(df, cal_out)

    vol, monthly = volume_summary(df), monthly_pivot(df)
    lst, utc = hour_hist(df, 'LST Hour Bin'), hour_hist(df, 'UTC Hour Bin')

    with pd.ExcelWriter(out, engine='xlsxwriter', datetime_format='yyyy-mm-dd hh:mm:ss') as xw:
        wb = xw.book
        df.to_excel(xw, sheet_name='observation_log_cleaned', index=False)
        vol.to_excel(xw, sheet_name='Data Volume Summary', index=False, startrow=2)
        monthly.to_excel(xw, sheet_name='Correlator Sweep Monthly', startrow=2)
        lst.to_excel(xw, sheet_name='Sweep Coverage Histograms', startrow=3)
        utc.to_excel(xw, sheet_name='Sweep Coverage Histograms', startrow=32)

        ws = xw.sheets['Data Volume Summary']
        n = len(vol) - 1  # exclude Total row
        pie = wb.add_chart({'type': 'pie'})
        pie.add_series({'categories': ['Data Volume Summary', 3, 6, 2 + n, 6],
                        'values': ['Data Volume Summary', 3, 2, 2 + n, 2],
                        'data_labels': {'percentage': True}})
        pie.set_title({'name': 'Data Volume by Mode / Sub-mode (MB)'})
        ws.insert_chart('J3', pie)

        wh = xw.sheets['Sweep Coverage Histograms']
        for first, title, cell in ((4, 'Correlator Sweeps by LST Hour', 'V4'),
                                   (33, 'Correlator Sweeps by UTC Hour', 'V33')):
            ncol = lst.shape[1]   # Total is the last column
            ch = wb.add_chart({'type': 'column'})
            ch.add_series({'categories': ['Sweep Coverage Histograms', first, 0, first + 23, 0],
                           'values': ['Sweep Coverage Histograms', first, ncol, first + 23, ncol]})
            ch.set_title({'name': title})
            ch.set_legend({'none': True})
            wh.insert_chart(cell, ch)
    print(f"Wrote {out}")


def cli():
    main(*sys.argv[1:4])


if __name__ == "__main__":
    cli()
