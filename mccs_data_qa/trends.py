"""trends.py: Report results across calibration sets, for the report UI's Trends page. Delay fits for now.

Every `<set>/reports/delay_fit/<run>/{station}_delay.cal` under the sets root, one row per antenna and pol. Delays
are relative to each fit's reference antenna, which can differ between sets, so each set's median delay (over its
unflagged antennas, per pol) is taken off before comparing sets ('delay_rel'). 'dev' is then how far a set's delay
is from the antenna's median over the sets shown: a jump in cabling or electronics shows as a step.

Files are read one station at a time and kept in memory (keyed by mtime), so nothing is written next to the data.
Free of the UI, so notebooks can call it too.
"""

import functools
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from mccs_data_qa.calset import station_key

LIGHT_SPEED = 299_792_458.0  # m/s
NEWEST = ''  # The run choice meaning each set's newest delay fit
DELAY_VALUES = {
    'dev': ('Delay change (ns)', "Each cell is the delay less the set's median and less the antenna's median "
                                 "over the sets shown"),
    'delay_rel': ('Delay (ns)', "Each cell is the delay less the set's median over unflagged antennas"),
    'coherence': ('Coherence', 'Each cell is the fit coherence, where 1 is a perfect fit'),
    'resid_deg': ('Residual rms (deg)', 'Each cell is the phase residual of the fit'),
    'phase_rel': ('Phase offset (deg)', ("Each cell is the fit's phase at zero frequency, less the set's circular "
                                         'mean over unflagged antennas, wrapped to ±180')),
}


def delay_files(root: str | Path) -> pd.DataFrame:
    """Every delay fit under the sets root: set, run, station, path and mtime, one row per `_delay.cal`."""
    rows = []
    for f in Path(root).glob('*/reports/delay_fit/*/*_delay.cal'):
        rows.append({'set': f.parents[3].name, 'run': f.parent.name, 'station': f.name.removesuffix('_delay.cal'),
                     'path': str(f), 'mtime': f.stat().st_mtime})
    return pd.DataFrame(rows, columns=['set', 'run', 'station', 'path', 'mtime'])


def stations(files: pd.DataFrame) -> list[str]:
    return sorted(files['station'].unique(), key=station_key)


def runs(files: pd.DataFrame, station: str) -> list[tuple[str, int]]:
    """(run name, number of sets) of a station's delay fits, the most sets first."""
    n = files[files['station'] == station].groupby('run')['set'].nunique().sort_values(ascending=False)
    return list(n.items())


@functools.lru_cache(maxsize=256)
def _set_times(set_yaml: str, mtime: float) -> dict[str, pd.Timestamp]:
    """{station (lower case): UTC start} from a set's calibration_set.yaml."""
    meta = yaml.safe_load(Path(set_yaml).read_text()) or {}
    out = {}
    for d in meta.get('set_details') or []:
        t = pd.to_datetime(d.get('UTC Start'), errors='coerce')
        if d.get('Station ID') and not pd.isna(t):
            out[str(d['Station ID']).lower()] = t
    return out


def obs_time(setdir: Path, station: str) -> pd.Timestamp:
    """UTC start of a station's observation in a set, from calibration_set.yaml; else the set folder's date."""
    f = setdir / 'calibration_set.yaml'
    if f.exists():
        t = _set_times(str(f), f.stat().st_mtime).get(station.lower())
        if t is not None:
            return t
    parts = setdir.name.split('_')  # set_<yyyy-mm-dd>_<LST>
    return pd.to_datetime(parts[1], errors='coerce') if len(parts) > 1 else pd.NaT


@functools.lru_cache(maxsize=4096)
def read_delay_cal(path: str, mtime: float) -> pd.DataFrame:
    """One `_delay.cal` as rows of antenna, pol, delay_ns, delay_err_ns, coherence, resid_deg, flagged, ref_ant.
    Cached per file version: don't change the frame."""
    from ska_ost_low_uv.io.cal import read_cal

    dcal = read_cal(path)
    fit = dict(dcal.provenance['delay_fit'])
    names = [str(a) for a in dcal.gains.antenna.values]
    flags = np.asarray(fit['flags'], dtype=bool) if 'flags' in fit else np.repeat(
        np.asarray(dcal.flags.antenna.values, dtype=bool)[:, None], 2, axis=1)
    resid = np.asarray(fit['resid_rms'], dtype=float)
    out = []
    for i, pol in enumerate('XY'):
        out.append(pd.DataFrame({
            'antenna': names,
            'pol': pol,
            'delay_ns': np.asarray(fit['delay_ns'], dtype=float)[:, i],
            'delay_err_ns': np.asarray(fit['delay_err'], dtype=float)[:, i] / LIGHT_SPEED * 1e9,
            'coherence': np.asarray(fit['coherence'], dtype=float)[:, i],
            'resid_deg': np.rad2deg(resid[:, i]),
            'phase_deg': np.rad2deg(np.asarray(fit['phase0'], dtype=float)[:, i]) if 'phase0' in fit else np.nan,
            # The reference antenna fits its own phase exactly: leave it out with the flagged ones
            'flagged': flags[:, i] | (resid[:, i] == 0),
        }))
    df = pd.concat(out, ignore_index=True)
    df['ref_ant'] = fit.get('ref_ant') or None
    return df


def station_delays(files: pd.DataFrame, station: str, run: str = NEWEST, start=None, end=None) -> pd.DataFrame:
    """A station's delay fits across sets, one row per set, antenna and pol.

    Args:
        files (pd.DataFrame): delay_files().
        run (str): The delay fit run (named after its calibration run) to read in each set, or NEWEST for each
            set's newest.
        start, end: UTC dates to keep sets from and to, both included (None for no limit).

    Returns:
        pd.DataFrame: set, run, obs_utc_start, antenna, pol, delay_ns, delay_err_ns, coherence, resid_deg, flagged,
        ref_ant, delay_rel (delay less the set's median over unflagged antennas, per pol) and dev (delay_rel less
        the antenna-pol's median over these sets), sorted by time. Flagged rows have NaN delay_rel and dev.
    """
    f = files[files['station'] == station]
    if run != NEWEST:
        f = f[f['run'] == run]
    f = f.sort_values('mtime').groupby('set').tail(1)  # One fit per set: the newest
    parts = []
    for r in f.itertuples(index=False):
        t = obs_time(Path(r.path).parents[3], station)
        if start and t < pd.Timestamp(start).normalize():
            continue
        if end and t >= pd.Timestamp(end).normalize() + pd.Timedelta(days=1):
            continue
        d = read_delay_cal(r.path, r.mtime).copy()
        d.insert(0, 'obs_utc_start', t)
        d.insert(0, 'run', r.run)
        d.insert(0, 'set', r.set)
        parts.append(d)
    cols = ['set', 'run', 'obs_utc_start', 'antenna', 'pol', 'delay_ns', 'delay_err_ns', 'coherence', 'resid_deg',
            'phase_deg', 'flagged', 'ref_ant', 'delay_rel', 'dev', 'phase_rel']
    if not parts:
        return pd.DataFrame(columns=cols)
    df = pd.concat(parts, ignore_index=True)
    good = df['delay_ns'].where(~df['flagged'])
    df['delay_rel'] = good - good.groupby([df['set'], df['pol']]).transform('median')
    df['dev'] = df['delay_rel'] - df.groupby(['antenna', 'pol'])['delay_rel'].transform('median')
    # Phases are relative to each set's reference antenna too: take off the set's circular mean, then wrap
    unit = np.exp(1j * np.deg2rad(df['phase_deg'].where(~df['flagged'])))
    mean = unit.groupby([df['set'], df['pol']]).transform(lambda u: np.nanmean(u) if u.notna().any() else np.nan)
    df['phase_rel'] = np.rad2deg(np.angle(unit / np.exp(1j * np.angle(mean.astype(complex)))))
    return df.sort_values(['obs_utc_start', 'set'], kind='stable', ignore_index=True)[cols]


def antenna_stats(df: pd.DataFrame, pol: str) -> pd.DataFrame:
    """Per antenna of one pol: sets fitted and flagged, median delay, its robust spread over sets (1.4826 MAD, ns),
    the largest |dev| and the set it was in. Sorted by spread, largest first."""
    d = df[df['pol'] == pol]
    if d.empty:
        return pd.DataFrame(columns=['antenna', 'n_sets', 'n_flagged', 'median_ns', 'spread_ns', 'max_dev_ns',
                                     'max_dev_set'])
    g = d.groupby('antenna')
    mad = g['delay_rel'].agg(lambda v: 1.4826 * np.nanmedian(np.abs(v - np.nanmedian(v))) if v.notna().any()
                             else np.nan)
    absdev = d['dev'].abs()
    max_dev = absdev.groupby(d['antenna']).max()
    # An antenna flagged in every set has no change: idxmax() refuses an all-NaN group, so fill and drop it after
    idx = absdev.fillna(-1).groupby(d['antenna']).idxmax()[max_dev.notna()]
    out = pd.DataFrame({
        'n_sets': g['set'].nunique(),
        'n_flagged': g['flagged'].sum().astype(int),
        'median_ns': g['delay_rel'].median(),
        'spread_ns': mad,
        'max_dev_ns': max_dev,
    })
    out['max_dev_set'] = pd.Series(d.loc[idx, 'set'].to_numpy(), index=idx.index)
    out = out.reindex(sorted(out.index, key=station_key)).rename_axis('antenna').reset_index()
    # Stable, so antennas of equal spread stay in natural order
    return out.sort_values('spread_ns', ascending=False, na_position='last', kind='stable', ignore_index=True)


def matrix(df: pd.DataFrame, pol: str, value: str) -> tuple[list[str], list[str], np.ndarray]:
    """(sets oldest first, antennas in natural order, value per (antenna, set), NaN where flagged or not fitted)."""
    d = df[df['pol'] == pol]
    sets = list(dict.fromkeys(d['set']))  # df is in time order
    antennas = sorted(d['antenna'].unique(), key=station_key)
    if d.empty:
        return sets, antennas, np.zeros((0, 0))
    v = d[value].where(~d['flagged'])
    z = v.groupby([d['antenna'], d['set']]).first().unstack().reindex(index=antennas, columns=sets)
    return sets, antennas, z.to_numpy(dtype=float)


def history(df: pd.DataFrame, antenna: str, pol: str) -> pd.DataFrame:
    """One antenna-pol's rows, in time order."""
    return df[(df['antenna'] == antenna) & (df['pol'] == pol)].reset_index(drop=True)
