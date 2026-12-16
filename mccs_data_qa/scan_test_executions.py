"""mccs-scan-test-executions: fill the blank intent / notes / Observer / reference of the observation log from the
test-execution notebook runs, so each observation says which notebook run made it.

Run it on the MCCS server after mccs-spider, pointing it at the test_executions folder:

    mccs-scan-test-executions [/home/jovyan/shared/test_executions] [--db db]

The folder holds runs `<notebook>/<station>_<yyyy-mm-dd>_<HHMMSS>/` (Perth local time) or
`<notebook>/multiple_<ts>/<station>/`. An observation belongs to a run when the run's results.json or file names give
its EB id; otherwise to the latest run on its station that started before it, within a window set by the notebook.
A row where someone already wrote an intent, notes, Observer or reference is left alone; the rows it fills (Observer
mccs-test-execution) are rewritten on each run, so it can be rerun after any respider and corrects its earlier matches. It writes db/latest.parquet.
"""
import argparse
import json
import os
import re
from pathlib import Path

import pandas as pd

from . import obslog

ROOT = '/home/jovyan/shared/test_executions'
OBSERVER = 'mccs-test-execution'
AWST = pd.Timedelta(hours=8)  # run folders are named in Perth local time, no DST
EB = re.compile(r'eb-(?:t0001-\d{8}-\d{5}|[0-9a-z]{12})')

SWEEP, BEAM = 'sweep', 'beam'
# notebook -> (intent, kind). kind picks which EBs the run can own; notebooks not listed make no EB
NOTEBOOKS = {
    '03.FrequencySweep': ('Station frequency sweep (SFT)', SWEEP),
    'FrequencySweepMultiple': ('Scheduled frequency sweep, several stations', SWEEP),
    'RunCalibrationSFTMultiple': ('Scheduled frequency sweep and calibration, several stations', SWEEP),
    '06.Calibration': ('Station calibration (SFT)', SWEEP),
    '04.ClosurePhase': ('Closure phase test (SFT)', SWEEP),
    '05.ClosureAmplitude': ('Closure amplitude test (SFT)', SWEEP),
    '07.Sensitivity': ('Sensitivity test (SFT)', SWEEP),
    '07.Sensitivity-all-channels': ('Sensitivity test, all channels (SFT)', SWEEP),
    '08.Stability.1.AcquireData': ('Stability test: acquire data (SFT)', SWEEP),
    '08.Stability.1a.AcquireDataMultiStation': ('Stability test: acquire data, several stations (SFT)', SWEEP),
    'AcquireBeamformed': ('Beamformed data acquisition', BEAM),
    '09.DriftScan': ('Station beam drift scan (SFT)', BEAM),
    '09.PointAtSun': ('Station beam pointed at the Sun (SFT)', BEAM),
    '10.PointAndTrack.1.AcquireOnOffSources': ('Point and track: on/off source acquisition (SFT)', BEAM),
    '10.PointAndTrack.2.ObserveSources': ('Point and track: observe sources (SFT)', BEAM),
    '11.1.MultiDriftScan': ('Multi-beam drift scan (SFT)', BEAM),
    '11.2.StaggeredDriftScan': ('Staggered drift scan (SFT)', BEAM),
}
# kind -> (EB mode, how long after the run starts an EB can still belong to it)
WINDOW = {SWEEP: ('correlator', pd.Timedelta(minutes=20)), BEAM: ('beamformer', pd.Timedelta(hours=26))}
# AcquireBeamformed calibrates with a correlator sweep first
EXTRA = {'AcquireBeamformed': ('correlator', pd.Timedelta(minutes=20))}


def _inspect(d: Path) -> tuple:
    """(EB ids, quality mark) of one run folder: EB ids from results.json's daq_path and from file names."""
    names = os.listdir(d)
    ebs = set(EB.findall(' '.join(names)))
    if 'results.json' in names:
        try:
            ebs |= set(EB.findall(str(json.loads((d / 'results.json').read_text()).get('outputs', {}))))
        except (OSError, ValueError, AttributeError):
            pass  # unreadable or not the usual results.json: the time window still applies
    q = (d / 'quality.txt').read_text().strip() if 'quality.txt' in names else ''
    return tuple(sorted(ebs)), q


def scan(root: str) -> pd.DataFrame:
    """One row per (notebook, run, station): start time in UTC, the EB ids the run names, and its notes."""
    rows = []
    for nb in NOTEBOOKS:
        for run in sorted(os.listdir(Path(root) / nb)) if (Path(root) / nb).is_dir() else []:
            m = re.search(r'(\d{4}-\d{2}-\d{2})_(\d{2}):?(\d{2}):?(\d{2})', run)
            d = Path(root) / nb / run
            if not m or not d.is_dir():
                continue
            st = re.match(r's\d+-\d+', run) or re.search(r's\d+-\d+$', run)
            units = [(st.group(0), d)] if st else [(s, d / s) for s in sorted(os.listdir(d))
                                                   if re.fullmatch(r's\d+-\d+', s) and (d / s).is_dir()]
            start = pd.Timestamp(f'{m[1]} {m[2]}:{m[3]}:{m[4]}') - AWST
            for s, sd in units:
                ebs, quality = _inspect(sd)
                note = [f'Run {run} on ' + ', '.join(u[0] for u in units)] if not st else []
                rows.append((nb, run, s, start, ebs, '; '.join(note + ([f'Quality: {quality}'] if quality else []))))
    return pd.DataFrame(rows, columns=['nb', 'run', 'station', 'start', 'ebs', 'notes'])


def context(db: pd.DataFrame, runs: pd.DataFrame) -> pd.DataFrame:
    """intent / notes / Observer / reference for each EB of db that a run owns, indexed like db."""
    db = db.assign(_t=pd.to_datetime(db['UTC Start']), _st=db['Station ID'].str.lower())
    runs = runs.assign(
        intent=runs.nb.map(lambda n: NOTEBOOKS[n][0]), Observer=OBSERVER,
        reference=runs.nb + '/' + runs.run + ('/' + runs.station).where(runs.run.str.startswith('multiple'), ''))
    keep = ['index', 'start', 'exact', 'intent', 'notes', 'Observer', 'reference']
    out = []
    # 1. runs that name their EBs
    x = runs.explode('ebs').dropna(subset=['ebs']).merge(db.reset_index()[['index', 'Observation ID']],
                                                         left_on='ebs', right_on='Observation ID')
    out.append(x.assign(exact=True)[keep])
    # 2. otherwise the latest run on the station before the EB, within the window
    for nb, (_, kind) in NOTEBOOKS.items():
        for mode, window in [WINDOW[kind]] + ([EXTRA[nb]] if nb in EXTRA else []):
            r = runs[runs.nb == nb].sort_values('start')
            eb = db.loc[(db.Mode == mode) & db._t.notna() & db._st.notna(), ['_t', '_st']].sort_values('_t').reset_index()
            if r.empty or eb.empty:
                continue
            # ponytail: latest run of this notebook wins; a run of another notebook in between is ignored
            m = pd.merge_asof(eb, r, left_on='_t', right_on='start', left_by='_st', right_by='station')
            m = m[(m._t - m.start) <= window]
            out.append(m.assign(exact=False)[keep])
    # an EB claimed twice goes to the run that names it, else to the run that started last
    return (pd.concat(out).sort_values(['exact', 'start']).drop_duplicates('index', keep='last')
            .set_index('index').drop(columns=['start', 'exact']))


def fill(db: pd.DataFrame, ctx: pd.DataFrame) -> int:
    """Write ctx into db, over whatever an earlier scan wrote (Observer is OBSERVER) and into blank rows. A row where
    someone already wrote an intent, notes, Observer or reference is left alone. Returns the rows changed."""
    cols = list(ctx.columns)
    ctx = ctx[ctx.index.isin(db.index[db[cols].isna().all(axis=1) | db.Observer.eq(OBSERVER)])]
    for col in cols:
        db[col] = db[col].astype(object)
        db.loc[ctx.index, col] = ctx[col].replace('', pd.NA)
    return len(ctx)


def run(root: str, db: str = 'db') -> str:
    """Scan root and fill the observation log in db; returns a summary line."""
    if not Path(root).is_dir():
        raise FileNotFoundError(f'{root} is not a folder')
    log = obslog.latest(db)
    if not log.exists():
        raise FileNotFoundError(f'no observation log in {db}: run mccs-spider first')
    df = obslog.read(log)
    runs = scan(root)
    ctx = context(df, runs)
    n = fill(df, ctx)
    obslog.write(df, Path(db) / obslog.NAME)
    return (f'{len(runs)} runs scanned; {len(ctx)} observations matched a run; {n} rows written to '
            f'{Path(db) / obslog.NAME}')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('root', nargs='?', default=ROOT, help=f'the test_executions folder (default: {ROOT})')
    ap.add_argument('--db', default='db', help='database folder holding latest.parquet (default: db)')
    a = ap.parse_args(argv)
    try:
        print(run(a.root, a.db))
    except FileNotFoundError as err:
        ap.error(str(err))


if __name__ == '__main__':
    main()
