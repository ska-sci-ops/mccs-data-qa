"""calset: one calibration set and the reports run on it, for analysis in a notebook or script.

`open_set(path)` gives a `CalSet`: its stations and UVX files, the run folders of its reports, and loaders for
what those runs wrote (calibration solutions, delay fits, diagnose tables, sensitivity). `open_sets()` gives
many sets, picked by folder pattern or tag, and `diagnose_trends()` reads the per-set diagnose tables kept in the
database folder. None of this writes anything.

    from mccs_data_qa.calset import open_set

    s = open_set('sweeps/set_2025-01-23_053')
    s.runs()                       # every report run, newest first
    cal = s.cal('s8-1')            # UVXAntennaCal of the newest calibration run
    aa = s.aa('s8-1', cal=True)    # ApertureArray with that cal applied

The folder layout is the report UI's (see mccs_data_qa/reports/ui/calsets.py): reports go to
`<set>/reports/<task>/`, except calibration runs, in `reports/calibration/<run>/` with `{station}.cal` files, and
delay fits, in `reports/delay_fit/<run>/` with `{station}_delay.cal` files. This module does not import the UI, so it
loads without nicegui. The report scripts, and jax with them, are imported only when a loader needs them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import yaml

SET_YAML = 'calibration_set.yaml'
# Report folders holding one folder per run, rather than being one run themselves
NESTED = ('calibration', 'delay_fit')
# Report folders that are not reports
NOT_RUNS = ('convert',)


def station_key(name: str) -> list:
    """Natural sort key, so s8-1 < s9-1 < s10-1 (as report.station_key, without importing the report scripts)."""
    return [int(t) if t.isdigit() else t for t in re.split(r'(\d+)', name)]


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


@dataclass(frozen=True)
class Run:
    """One run folder of a report on a set: `reports/<task>` or `reports/<task>/<run>`."""

    dir: Path

    @property
    def name(self) -> str:
        """'<task>' or '<task>/<run>', e.g. 'calibration/sun-gsm16_leakage_eep-feko'."""
        nested = self.dir.parent.name in NESTED and self.dir.parent.parent.name == 'reports'
        return f'{self.dir.parent.name}/{self.dir.name}' if nested else self.dir.name

    @property
    def task(self) -> str:
        """Report name, e.g. 'calibration', 'delay_fit', 'diagnose', or a custom task's name."""
        return self.name.split('/')[0]

    @property
    def meta(self) -> dict:
        """The UI's run.json (script, argv, started, finished, returncode, ...), or {} for a run made outside it."""
        return _read_json(self.dir / 'run.json')

    @property
    def ok(self) -> bool | None:
        """True if the run finished cleanly, False if it failed or was cancelled, None if unknown (no run.json and
        no report page) or still running."""
        meta = self.meta
        if meta.get('returncode') is not None:
            return meta['returncode'] == 0 and not meta.get('cancelled')
        return True if not meta and (self.dir / 'index.html').exists() else None

    @property
    def qa(self) -> dict:
        """The run's QA marks (qa.json), or {}."""
        return _read_json(self.dir / 'qa.json')

    @property
    def report(self) -> Path | None:
        """The run's report page, if written."""
        p = self.dir / 'index.html'
        return p if p.exists() else None

    @property
    def started(self) -> float:
        """Start time (Unix s) from run.json, or the folder's modification time."""
        return self.meta.get('started') or self.dir.stat().st_mtime

    def files(self, pattern: str = '*') -> list[Path]:
        """Files in the run folder matching a glob pattern, sorted."""
        return sorted(p for p in self.dir.glob(pattern) if p.is_file())

    def __str__(self) -> str:
        return self.name


class CalSet:
    """A calibration set folder: `calibration_set.yaml`, one UVX sweep per station, and `reports/`."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        if not (self.path / SET_YAML).exists():
            raise FileNotFoundError(f'{self.path} has no {SET_YAML}, so it is not a calibration set')

    def __repr__(self) -> str:
        runs = ', '.join(r.name for r in self.runs()) or 'none'
        return f'CalSet({self.name}: {len(self.stations)} stations; runs: {runs})'

    # --- The set ---

    @property
    def name(self) -> str:
        """Folder name, e.g. 'set_2025-01-23_053'."""
        return self.path.name

    @property
    def reports(self) -> Path:
        return self.path / 'reports'

    @cached_property
    def meta(self) -> dict:
        """The set's calibration_set.yaml."""
        return yaml.safe_load((self.path / SET_YAML).read_text()) or {}

    @property
    def set_id(self) -> str:
        return str(self.meta.get('set_id', ''))

    def details(self):
        """The observations of the set (set_details), one row per station, as a DataFrame."""
        import pandas as pd

        return pd.DataFrame(self.meta.get('set_details') or [])

    @property
    def day(self) -> bool | None:
        """Whether the set was observed in daytime (Perth), or None if the yaml doesn't say."""
        days = {d.get('Day/Night (AWST)') for d in self.meta.get('set_details') or []} - {None}
        return None if not days else days == {'Day'}

    @cached_property
    def uvx_files(self) -> dict[str, Path]:
        """{station: UVX file} in station order.

        From the yaml's file list, looked up in this folder by file name: the yaml keeps the paths of the machine
        the set was converted on. Falls back to `*_<station>_sweep.uvx` for files the list doesn't name.
        """
        files = {}
        for f in self.meta.get('filelist') or []:
            station, name = str(f.get('station_id', '')), Path(str(f.get('file', ''))).name
            if station and name and (self.path / name).exists():
                files[station] = self.path / name
        for p in self.path.glob('*_sweep.uvx'):
            station = p.stem.removesuffix('_sweep').rsplit('_', 1)[-1]
            files.setdefault(station, p)
        return dict(sorted(files.items(), key=lambda kv: station_key(kv[0])))

    @property
    def stations(self) -> list[str]:
        """Stations with a UVX file in the set, s8 before s9 before s10."""
        return list(self.uvx_files)

    def uvx(self, station: str) -> Path:
        """The UVX file of a station."""
        try:
            return self.uvx_files[station]
        except KeyError:
            raise KeyError(f'{self.name} has no UVX file for {station}; its stations are {self.stations}') from None

    @property
    def qa(self) -> dict:
        """The set's QA mark (reports/set_qa.json): {status, note, by, updated}, or {}."""
        return _read_json(self.reports / 'set_qa.json')

    def tags(self, db: str | Path) -> list[str]:
        """The set's tags, from `<db>/set_tags.json`."""
        return _read_json(Path(db) / 'set_tags.json').get(self.name, [])

    # --- Report runs ---

    def runs(self, task: str | None = None) -> list[Run]:
        """Report runs of the set (a run.json, a report page or cal files), newest first; only `task`'s if given.

        Calibration and delay fit runs are one per folder under their report's folder; the run comparison and delay
        fit summary pages above them are not runs.
        """
        if not self.reports.is_dir():
            return []
        dirs = []
        for d in self.reports.iterdir():
            if not d.is_dir() or d.name in NOT_RUNS or (task and d.name != task):
                continue
            dirs += [c for c in d.iterdir() if c.is_dir() and c.name != 'plots'] if d.name in NESTED else [d]
        ran = [d for d in dirs if (d / 'run.json').exists() or (d / 'index.html').exists() or any(d.glob('*.cal'))]
        runs = [Run(d) for d in ran]
        return sorted(runs, key=lambda r: r.started, reverse=True)

    def run(self, name: str | Run | None = None, task: str = 'calibration') -> Run:
        """One run: by its name ('calibration/<run>', 'diagnose'), by a run name of `task` ('<run>', calibration by
        default), or with None the newest run of `task` that didn't fail."""
        if isinstance(name, Run):
            return name
        if name is None:
            runs = self.runs(task)
            if not runs:
                raise LookupError(f'No {task} run in {self.name}')
            return next((r for r in runs if r.ok is not False), runs[0])
        for r in self.runs():
            if r.name in (name, f'{task}/{name}'):
                return r
        raise LookupError(f'{self.name} has no run {name!r}; its runs are {[r.name for r in self.runs()]}')

    @property
    def cal_runs(self) -> list[Run]:
        """Calibration runs (stefcal or Sun holography) holding cal files, newest first."""
        return [r for r in self.runs('calibration') if r.files('*.cal')]

    @property
    def delay_fit_runs(self) -> list[Run]:
        """Delay fit runs holding delay cal files, newest first."""
        return [r for r in self.runs('delay_fit') if r.files('*_delay.cal')]

    # --- Loaders ---

    def cal_path(self, station: str, run: str | Run | None = None) -> Path:
        """The `{station}.cal` file of a calibration run (the newest by default)."""
        r = self.run(run) if run is not None else (self.cal_runs or [self.run()])[0]
        p = r.dir / f'{station}.cal'
        if not p.exists():
            raise FileNotFoundError(f'No {p.name} in {p.parent}')
        return p

    def cal(self, station: str, run: str | Run | None = None):
        """A station's calibration solution (UVXAntennaCal) from a calibration run, the newest by default."""
        from ska_ost_low_uv.io import read_cal

        return read_cal(str(self.cal_path(station, run)))

    def cals(self, run: str | Run | None = None) -> dict:
        """{station: UVXAntennaCal} of every station in a calibration run, the newest by default."""
        from ska_ost_low_uv.io import read_cal

        r = self.run(run) if run is not None else (self.cal_runs or [self.run()])[0]
        return {p.stem: read_cal(str(p)) for p in sorted(r.files('*.cal'), key=lambda p: station_key(p.stem))}

    def delay_fits(self, run: str | Run | None = None) -> dict:
        """{station: {'method', 'fit'}} of a delay fit run (the newest by default), as delay_fit_report reads it.

        A delay fit run has its calibration run's name: `delay_fits('sun-gsm16_leakage_eep-feko')`.
        """
        from mccs_data_qa.reports.delay_fit_report import load_delay_fits

        return load_delay_fits(self.run(run, task='delay_fit').dir)

    def station_data(self, station: str, ignore_static_flags: bool = False):
        """A station's sweep as a UVX object."""
        from mccs_data_qa.reports.report import read_station

        return read_station(str(self.uvx(station)), ignore_static_flags)

    def aa(
        self,
        station: str,
        cal: bool | str | Run = False,
        delay: bool | str | Run = False,
        ignore_static_flags: bool = False,
    ):
        """A station's sweep as an ApertureArray, with a calibration applied if asked.

        Args:
            station (str): Station, e.g. 's8-1'.
            cal: False for none, True for the newest calibration run, or a run name.
            delay: False for none, True for the delay fit of the `cal` run, or a delay fit run name: replaces the
                cal's phases with the fitted delay model.
            ignore_static_flags (bool): Clear the file's static antenna flags.
        """
        if not cal:
            from ska_ost_low_uv.postx import ApertureArray

            aa = ApertureArray(self.station_data(station, ignore_static_flags))
            aa.set_task_verbosity('silent')
            return aa
        from mccs_data_qa.reports.station_sensitivity import load_aa

        cal_file = self.cal_path(station, None if cal is True else cal)
        delay_path = None
        if delay:
            fit = self.run(cal_file.parent.name if delay is True else delay, task='delay_fit')
            delay_path = str(fit.dir / f'{station}_delay.cal')
        return load_aa(str(self.uvx(station)), str(cal_file), ignore_static_flags, delay_path)

    def diagnose(self, table: str = 'antennas'):
        """Diagnose's tables as a DataFrame: 'antennas' (every measured value and grade, per station, antenna and
        pol), 'checks' (which checks ran on each station) or 'issues' (the failures, issues.csv)."""
        import pandas as pd

        d = self.run('diagnose').dir
        if table == 'issues':
            return pd.read_csv(d / 'issues.csv')
        return pd.read_parquet(d / f'{table}.parquet')

    def sensitivity(self, spike_thr: float = 5, senscalc_table: str | None = None) -> dict:
        """{station: sensitivity dict} from the sensitivity run, flagged channels blanked, as its report reads them."""
        from mccs_data_qa.reports.station_sensitivity import load_sensitivity

        d = self.run('sensitivity').dir
        stations = sorted(
            (p.name.removesuffix('_sensitivity.hkl') for p in d.glob('*_sensitivity.hkl')), key=station_key
        )
        return load_sensitivity(str(d), stations, spike_thr, senscalc_table)


def open_set(path: str | Path) -> CalSet:
    """The calibration set in a folder."""
    return CalSet(path)


def open_sets(
    root: str | Path, pattern: str = 'set_*', tags: list[str] | str | None = None, db: str | Path | None = None
) -> list[CalSet]:
    """Calibration sets in the folders under `root` matching `pattern`, in folder name order (date, then LST).

    With `tags` (and `db`, the folder of set_tags.json), only the sets carrying all of them.
    """
    sets = [CalSet(p) for p in sorted(Path(root).expanduser().glob(pattern)) if (p / SET_YAML).exists()]
    if tags:
        if db is None:
            raise ValueError('Selecting sets by tag needs db, the folder of set_tags.json')
        want = {tags} if isinstance(tags, str) else set(tags)
        all_tags = _read_json(Path(db) / 'set_tags.json')
        sets = [s for s in sets if want <= set(all_tags.get(s.name, []))]
    return sets


def diagnose_trends(db: str | Path, table: str = 'antennas', sets: list[str] | None = None):
    """Diagnose's per-set tables kept in `<db>/diagnose/<table>/<set>.parquet`, as one DataFrame with a 'set'
    column; only the named set folders if `sets` is given."""
    import pandas as pd

    files = sorted((Path(db) / 'diagnose' / table).glob('*.parquet'))
    if sets is not None:
        files = [f for f in files if f.stem in set(sets)]
    if not files:
        raise FileNotFoundError(f'There are no diagnose tables in {Path(db) / "diagnose" / table}')
    return pd.concat([pd.read_parquet(f).assign(set=f.stem) for f in files], ignore_index=True)
