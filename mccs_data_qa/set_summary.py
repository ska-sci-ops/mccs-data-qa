"""set_summary.py: One row per station of a calibration set, from the results its reports wrote.

Behind the Summary tab of the report UI's Reports page. Each report adds columns where it has run:
- Quicklook (`reports/quicklook/`): flagged antennas (`flags.json`) and each station's QA mark (`qa.json`).
- Calibration (one run of `reports/calibration/<run>/`): flagged antennas and channels of each `{station}.cal`, and
  the run's station QA marks.
- Delay fit (one run of `reports/delay_fit/<run>/`): reference antenna, antennas flagged per pol, the spread of the
  delays and their median coherence, from each `{station}_delay.cal`.
- Sensitivity (`reports/sensitivity/`): median over channels of the station A/T and SEFD in Stokes I.
- Diagnose (`reports/diagnose/antennas.parquet`): antenna-pols failing and warning, and flagged.

Free of the UI, so notebooks can call summary() too.
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from mccs_data_qa.calset import station_key

MAD_TO_STD = 1.4826  # Robust standard deviation = 1.4826 * median absolute deviation, for normal data
# The columns, in order, with their header, group and tooltip. The UI builds its grid from this.
COLUMNS = {
    'station': ('Station', '', ''),
    'ql_flagged': ('Flagged', 'Quicklook', 'Counts the antennas flagged by the quicklook'),
    'ql_qa': ('QA', 'Quicklook', "Shows the quicklook's QA mark of the station"),
    'cal_flagged': ('Flagged', 'Calibration', 'Counts the antennas flagged in the cal file'),
    'cal_chan_pct': ('Chans %', 'Calibration', 'Gives the channels flagged in the cal file, as % of all'),
    'cal_qa': ('QA', 'Calibration', "Shows the calibration run's QA mark of the station"),
    'dly_ref': ('Ref', 'Delay fit', 'Names the reference antenna, which the delays are relative to'),
    'dly_flag_x': ('Flag X', 'Delay fit', 'Counts the antennas whose X delay fit is flagged'),
    'dly_flag_y': ('Flag Y', 'Delay fit', 'Counts the antennas whose Y delay fit is flagged'),
    'dly_spread_x': ('Spread X', 'Delay fit',
                     'Gives the robust standard deviation (1.4826 MAD) of the unflagged X delays, in ns'),
    'dly_spread_y': ('Spread Y', 'Delay fit', 'Gives the same for Y, in ns'),
    'dly_coherence': ('Coher.', 'Delay fit', 'Gives the median fit coherence of the unflagged antenna-pols (1 is perfect)'),
    'sens_a_over_t': ('A/T', 'Sensitivity', 'Gives the station A/T in Stokes I at zenith, median over channels, in m²/K'),
    'sens_sefd': ('SEFD', 'Sensitivity', 'Gives the station SEFD in Stokes I at zenith, median over channels, in Jy'),
    'dg_fail': ('Fail', 'Diagnose', 'Counts the antenna-pols that fail any check'),
    'dg_warn': ('Warn', 'Diagnose', 'Counts the antenna-pols that warn on a check and fail none'),
    'dg_flagged': ('Flagged', 'Diagnose', 'Counts the antenna-pols that Diagnose skipped as flagged'),
}


def read_json(path: Path) -> dict:
    """A JSON file, or {} if it is missing or unreadable."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def run_dirs(setdir: Path, report: str, pattern: str) -> list[Path]:
    """Run folders of a report on a set holding files matching `pattern`, newest first."""
    runs = [d for d in (Path(setdir) / 'reports' / report).glob('*/') if any(d.glob(pattern))]
    return sorted(runs, key=lambda d: d.stat().st_mtime, reverse=True)


def cal_runs(setdir: Path) -> list[str]:
    """Names of the set's calibration runs, newest first."""
    return [d.name for d in run_dirs(setdir, 'calibration', '*.cal')]


def delay_runs(setdir: Path) -> list[str]:
    """Names of the set's delay fit runs (named after the calibration run they fit), newest first."""
    return [d.name for d in run_dirs(setdir, 'delay_fit', '*_delay.cal')]


def signature(setdir: Path, cal_run: str | None = None, delay_run: str | None = None) -> tuple:
    """(file, mtime) of every file summary() reads, to tell when to read them again."""
    rep = Path(setdir) / 'reports'
    files = [rep / 'quicklook' / 'flags.json', rep / 'quicklook' / 'qa.json', rep / 'diagnose' / 'antennas.parquet']
    files += sorted((rep / 'sensitivity').glob('*_sensitivity_i.csv'))
    if cal_run:
        files += [*sorted((rep / 'calibration' / cal_run).glob('*.cal')), rep / 'calibration' / cal_run / 'qa.json']
    if delay_run:
        files += sorted((rep / 'delay_fit' / delay_run).glob('*_delay.cal'))
    return tuple((f.name, f.stat().st_mtime) for f in files if f.exists())


def _quicklook(rep: Path) -> dict[str, dict]:
    out = {}
    for st, n in read_json(rep / 'quicklook' / 'flags.json').items():
        out.setdefault(st.lower(), {})['ql_flagged'] = int(n)
    for st, m in (read_json(rep / 'quicklook' / 'qa.json').get('stations') or {}).items():
        out.setdefault(st.lower(), {})['ql_qa'] = m.get('status')
    return out


def _calibration(rundir: Path) -> dict[str, dict]:
    from ska_ost_low_uv.io.cal import read_cal

    out = {}
    for f in sorted(rundir.glob('*.cal')):
        cal = read_cal(str(f))
        ch = np.asarray(cal.flags.channel.values, dtype=bool)
        out[f.stem.lower()] = {
            'cal_flagged': int(np.asarray(cal.flags.antenna.values, dtype=bool).sum()),
            'cal_chan_pct': round(100 * float(ch.mean()), 1) if ch.size else None,
        }
    for st, m in (read_json(rundir / 'qa.json').get('stations') or {}).items():
        out.setdefault(st.lower(), {})['cal_qa'] = m.get('status')
    return out


def delay_stats(fit: dict) -> dict:
    """Summary of one station's delay fit (as load_delay_fits() gives it): reference antenna, flagged antennas per
    pol, robust spread of the unflagged delays (ns) and their median coherence. The reference antenna, zero delay
    and unit coherence by construction, is left out of the spread and coherence."""
    flags = np.asarray(fit['flags'], dtype=bool)
    ref = fit.get('ref_ant')
    # The reference antenna fits its own phase exactly: zero residual
    good = ~flags & (np.asarray(fit['resid_rms']) != 0)
    out = {'dly_ref': ref, 'dly_flag_x': int(flags[:, 0].sum()), 'dly_flag_y': int(flags[:, 1].sum())}
    for i, p in enumerate('xy'):
        d = np.asarray(fit['delay_ns'])[good[:, i], i]
        out[f'dly_spread_{p}'] = round(float(MAD_TO_STD * np.median(np.abs(d - np.median(d)))), 3) if d.size else None
    coh = np.asarray(fit['coherence'])[good]
    out['dly_coherence'] = round(float(np.median(coh)), 3) if coh.size else None
    return out


def _delay_fit(rundir: Path) -> dict[str, dict]:
    from mccs_data_qa.reports.delay_fit_report import load_delay_fits

    return {st.lower(): delay_stats(r['fit']) for st, r in load_delay_fits(rundir).items()}


def _sensitivity(rep: Path) -> dict[str, dict]:
    out = {}
    for f in sorted((rep / 'sensitivity').glob('*_sensitivity_i.csv')):
        d = pd.read_csv(f, index_col=0)
        row = {}
        for col, key in (('a_over_t_i_st', 'sens_a_over_t'), ('sefd_i_st', 'sens_sefd')):
            v = pd.to_numeric(d[col], errors='coerce').median() if col in d else np.nan
            row[key] = None if pd.isna(v) else float(f'{v:.4g}')
        out[f.name.removesuffix('_sensitivity_i.csv').lower()] = row
    return out


def diagnose_counts(df: pd.DataFrame) -> dict[str, dict]:
    """Per station, the antenna-pols of a Diagnose antennas table failing, warning (and not failing) and flagged."""
    grades = [c for c in df.columns if c.startswith('grade_')]
    worst = df[grades].astype('Float64').max(axis=1) if grades else pd.Series(np.nan, index=df.index)
    flagged = df['flagged'].fillna(False).astype(bool) if 'flagged' in df else pd.Series(False, index=df.index)
    t = pd.DataFrame({'station': df['station'].astype(str).str.lower(), 'fail': (worst == 2).fillna(False),
                      'warn': (worst == 1).fillna(False), 'flagged': flagged})
    g = t.groupby('station')[['fail', 'warn', 'flagged']].sum()
    return {st: {'dg_fail': int(r.fail), 'dg_warn': int(r.warn), 'dg_flagged': int(r.flagged)}
            for st, r in g.iterrows()}


def _diagnose(rep: Path) -> dict[str, dict]:
    f = rep / 'diagnose' / 'antennas.parquet'
    return diagnose_counts(pd.read_parquet(f)) if f.exists() else {}


def summary(setdir: Path, stations=(), cal_run: str | None = None, delay_run: str | None = None) -> dict:
    """One row per station of a set's report results.

    Args:
        setdir (Path): Set folder.
        stations: Stations to list even where no report has run (e.g. the set's observations).
        cal_run, delay_run: Calibration and delay fit run to read. (default: the newest of each)

    Returns:
        dict: 'rows' (a dict per station, in natural order, with the COLUMNS keys that have values), 'sources'
        ({report: the folder read, relative to `reports/`, for the reports that ran}), 'errors' ({report: message}
        for reports whose files could not be read), and the 'cal_run' and 'delay_run' read.
    """
    rep = Path(setdir) / 'reports'
    cal_run = cal_run or next(iter(cal_runs(setdir)), None)
    delay_run = delay_run or next(iter(delay_runs(setdir)), None)
    parts = {
        'quicklook': ('quicklook', lambda: _quicklook(rep)),
        'calibration': (cal_run and f'calibration/{cal_run}', lambda: _calibration(rep / 'calibration' / cal_run)),
        'delay_fit': (delay_run and f'delay_fit/{delay_run}', lambda: _delay_fit(rep / 'delay_fit' / delay_run)),
        'sensitivity': ('sensitivity', lambda: _sensitivity(rep)),
        'diagnose': ('diagnose', lambda: _diagnose(rep)),
    }
    rows = {str(s).lower(): {} for s in stations}
    sources, errors = {}, {}
    for name, (folder, read) in parts.items():
        if not folder:
            continue
        try:
            found = read()
        except Exception as e:  # noqa: BLE001  One bad report file shouldn't hide the others
            errors[name] = f'{type(e).__name__}: {e}'
            continue
        if found:
            sources[name] = folder
        for st, v in found.items():
            rows.setdefault(st, {}).update(v)
    out = [{'station': st, **rows[st]} for st in sorted(rows, key=station_key)]
    return {'rows': out, 'sources': sources, 'errors': errors, 'cal_run': cal_run, 'delay_run': delay_run}
