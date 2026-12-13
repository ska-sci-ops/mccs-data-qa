"""report_state.py: Where each report of a set stands, and the jobs that run its stale reports again.

Behind the Report matrix page and the cards' "stale" status. A run folder is:
- none: never run; n/a: can't run on the set (e.g. Sun holography on night data, see disk_unavailable());
- done; failed (or cancelled, interrupted); running (in another UI; queue_state() adds this UI's runs and queue);
- stale: it finished, but what it read changed after it started:
  - the set was converted again (its UVX files are newer; calibration_set.yaml isn't used, as renaming a set's ID
    rewrites it);
  - a calibration run or delay fit run it read ran again, or was deleted.
  Delay fit holds a fit per calibration run, from several jobs: each `delay_fit/<run>` is checked against its run.

A calibration run imported from another set is never stale: it was made from that set's data.

Apart from that, a run made with an older mccs-data-qa than the one installed is from an *old version*
(version_old()): still done, but worth rerunning to pick up fixes. A run records its version in run.json; for one
recorded before that, the version is the newest release (CHANGELOG.md) out by the end of the day before it started.

rerun_plan() lists the stale (and optionally failed) runs of some sets, and the reports that read a calibration run
being run again; rerun_job() makes each one's job from the options it last ran with (its run.json), so it reruns as
it ran. The queue runs a calibration before the reports reading it.

The disk_* functions only read files (cached per set, see disk.py), so pages call them from a worker thread; the
others read the job queues, so call them from the event loop.
"""

import contextlib
import datetime
import functools
import re
from pathlib import Path

from mccs_data_qa.reports.ui.calsets import (
    CALIBRATION,
    DAY_ONLY,
    FITS_CAL,
    NEEDS_CAL,
    OPTIONAL_CAL,
    PARSERS,
    REPORTS,
    SCRIPTS,
    TWO_INTEGRATIONS,
    ReportJob,
    cal_runs,
    convert_dir,
    form_error,
    has_cal_files,
    has_report,
    is_daytime,
    is_holo_run,
    n_integrations,
    report_dir,
    report_job,
    report_mtime,
    run_name,
    run_qa,
    unfinished,
    uvx_deleted,
    uvx_paths,
)
from mccs_data_qa.reports.ui.disk import read_json, set_cache
from mccs_data_qa.reports.ui.jobs import RUNNING_ELSEWHERE, VERSION, module_of

# A cell's state, and how bad it is when a report has several runs (calibration): the worst shows
SEVERITY = {'none': 0, 'n/a': 0, 'done': 1, 'stale': 2, 'failed': 3, 'queued': 4, 'running': 5}
RERUN_STATES = ('stale', 'failed')
SET_OPTIONS = ('--datadir', '--eb', '--outdir', '--caldir', '--delay-caldir', '--fitdir', '--db')  # calsets.SET_ARGS
SLACK_S = 2.0  # Clock slack between a run's start and the files it read
CHANGELOG = Path(__file__).parents[3] / 'CHANGELOG.md'  # Its release dates date the runs recorded without a version
RELEASE = re.compile(r'^## \[(\d+(?:\.\d+)*)\] - (\d{4}-\d{2}-\d{2})', re.MULTILINE)


# --- Which mccs-data-qa made a run --------------------------------------------------------------------------------


def version_key(v: str) -> tuple[int, ...]:
    """'0.9.0' (or '0.9.0.dev3', '0.9') as (0, 9, 0) for comparing; () if it has no number."""
    m = re.match(r'\d+(?:\.\d+)*', v or '')
    parts = tuple(int(x) for x in m[0].split('.')) if m else ()
    return parts + (0,) * (3 - len(parts)) if parts else ()


@functools.lru_cache(maxsize=1)
def releases(changelog: Path = CHANGELOG) -> list[tuple[float, str]]:
    """(end of release day, UTC, as a timestamp; version) of each release in the changelog, oldest first."""
    try:
        text = changelog.read_text()
    except OSError:
        return []
    out = []
    for version, day in RELEASE.findall(text):
        end = datetime.datetime.fromisoformat(day).replace(tzinfo=datetime.UTC) + datetime.timedelta(days=1)
        out.append((end.timestamp(), version))
    return sorted(out)


def run_version(d: Path) -> tuple[str, bool]:
    """(mccs-data-qa version of the last run in a folder, whether it was inferred from its start date); ('', False)
    if unknown (no run.json and no report). A run started before a release's day is over counts as the release
    before: what it ran may have been either."""
    rec = run_record(d)
    if rec.get('version'):
        return rec['version'], False
    t = started(d)
    if t is None:
        return '', False
    known = [v for end, v in releases() if end <= t]
    return (known[-1] if known else '0.0.0'), True


def versions() -> list[str]:
    """The installed mccs-data-qa version and every release in the changelog, newest first: the versions the
    Report matrix can compare runs against."""
    out = sorted({VERSION, *(v for _, v in releases())} - {''}, key=version_key, reverse=True)
    return out


def older_than(v: str, threshold: str) -> bool:
    """Whether version v is an older release than threshold ('' for either: no)."""
    return bool(v and threshold) and version_key(v) < version_key(threshold)


def version_old(d: Path, installed: str | None = None) -> bool:
    """Whether the last run in a folder was made with an older mccs-data-qa release than the one installed (or
    `installed`)."""
    installed = installed or VERSION
    v, _ = run_version(d)
    return bool(v and installed) and version_key(v) < version_key(installed)


# --- What a run read and how it ran ------------------------------------------------------------------------------


@set_cache
def run_record(d: Path) -> dict:
    """A run folder's run.json, or {} for a report written outside the UI. Don't change it: it is cached."""
    return read_json(d / 'run.json')


def strip_set_args(argv: list[str]) -> list[str]:
    """A run's command line less the arguments the UI fills in from the set (SET_OPTIONS and their values): its
    form options, for a run.json written before the UI recorded them separately."""
    out, skip = [], False
    for a in argv:
        if a.split('=', 1)[0] in SET_OPTIONS:
            skip = '=' not in a  # --caldir A B: skip the values that follow
            continue
        if skip and not a.startswith('--'):
            continue
        skip = False
        out.append(a)
    return out


def option_values(argv: list[str], option: str) -> list[str]:
    """Every value given to an option in a command line, in either form (--opt=a, or --opt a b)."""
    out, on = [], False
    for a in argv:
        if a.startswith(f'{option}='):
            out.append(a.split('=', 1)[1])
            on = False
        elif a == option:
            on = True
        elif on and not a.startswith('--'):
            out.append(a)
        else:
            on = False
    return out


def rebase(setdir: Path, d: Path) -> Path:
    """A calibration or delay fit run folder a run read, in this set: run.json may name it on another machine."""
    return report_dir(setdir, 'delay_fit' if d.parent.name == 'delay_fit' else 'calibration') / d.name


def recorded(setdir: Path, d: Path) -> tuple[list[str], list[Path]] | None:
    """(form options, calibration or delay fit runs read) of the last run in a folder, or None if it has no
    run.json. Leaves out --reuse-cal, so a rerun solves again instead of keeping the old solutions."""
    rec = run_record(d)
    if not rec:
        return None
    if job := rec.get('job'):
        argv, cals = list(job.get('argv') or []), [Path(c) for c in job.get('caldirs') or []]
    else:  # Recorded before the UI kept the job: work it out from the command line, as set_argv() built it
        full = rec.get('argv') or []
        argv = strip_set_args(full)
        delay = {Path(c).name for c in option_values(full, '--delay-caldir')}
        cals = [
            Path(c).parent.parent / 'delay_fit' / Path(c).name if Path(c).name in delay else Path(c)
            for c in option_values(full, '--caldir')
        ]
    return [a for a in argv if a != '--reuse-cal'], [rebase(setdir, c) for c in cals]


def imported(setdir: Path, d: Path) -> bool:
    """Whether the run in a folder was made from another set's data (an imported calibration run)."""
    rec = run_record(d)
    job_set = (rec.get('job') or {}).get('set')
    datadir = option_values(rec.get('argv') or [], '--datadir')
    source = job_set or (datadir[0] if datadir else None)
    return source is not None and Path(source).name != setdir.name


@set_cache
def converted_at(setdir: Path) -> float | None:
    """When the set's data last changed: its newest UVX file's time; with none (deleted), its convert run's end;
    else None."""
    times = []
    for f in uvx_paths(setdir):
        with contextlib.suppress(OSError):
            times.append(f.stat().st_mtime)
    if times:
        return max(times)
    rec = read_json(convert_dir(setdir) / 'run.json')
    return float(rec['finished']) if rec.get('finished') else None


@set_cache
def ran_at(d: Path) -> float | None:
    """When a run folder last changed: its run's end (or start, if still going), else its report or cal files'
    time; None if it is gone."""
    rec = run_record(d)
    times = [float(rec[k]) for k in ('started', 'finished') if rec.get(k)]
    if not times and d.is_dir():
        times = [p.stat().st_mtime for p in d.glob('*.cal')] + [t for t in [report_mtime(d)] if t]
    return max(times) if times else None


def started(d: Path) -> float | None:
    rec = run_record(d)
    return float(rec['started']) if rec.get('started') else report_mtime(d)


@set_cache
def stale_fits(setdir: Path) -> list[Path]:
    """Calibration runs that ran again since their delay fit (`delay_fit/<run>`) was written. A fit whose run was
    deleted is left alone: there is nothing to fit again."""
    fits = report_dir(setdir, 'delay_fit')
    out = []
    for sub in sorted(fits.iterdir()) if fits.is_dir() else []:
        cal = report_dir(setdir, 'calibration') / sub.name
        if not (sub.is_dir() and has_cal_files(sub, '*_delay.cal') and cal.is_dir()):
            continue
        fitted = max(f.stat().st_mtime for f in sub.glob('*_delay.cal'))
        t = ran_at(cal)
        if t is not None and t > fitted + SLACK_S:
            out.append(cal)
    return out


def fitted_runs(setdir: Path) -> list[Path]:
    """Calibration runs with a delay fit (`delay_fit/<run>`) that still exist."""
    fits = report_dir(setdir, 'delay_fit')
    return [report_dir(setdir, 'calibration') / sub.name for sub in sorted(fits.iterdir()) if fits.is_dir()
            and sub.is_dir() and has_cal_files(sub, '*_delay.cal')
            and (report_dir(setdir, 'calibration') / sub.name).is_dir()] if fits.is_dir() else []


def stale_reasons(setdir: Path, d: Path) -> list[str]:
    """Why a finished run is out of date: what it read changed after it started. Empty if it isn't."""
    t0 = started(d)
    if t0 is None or imported(setdir, d):
        return []
    out = []
    conv = converted_at(setdir)
    if conv is not None and conv > t0 + SLACK_S:
        out.append('the set was converted again since')
    if d == report_dir(setdir, 'delay_fit'):
        return out + [f'{run_name(c)} ran again since its fit' for c in stale_fits(setdir)]
    rec = recorded(setdir, d)
    for c in rec[1] if rec else []:
        t = ran_at(c)
        if t is None:
            out.append(f'{run_name(c)} was deleted')
        elif t > t0 + SLACK_S:
            out.append(f'{run_name(c)} ran again since')
    return out


# --- Each report of a set, from its files -------------------------------------------------------------------------


def run_folders(setdir: Path, name: str) -> list[Path]:
    """Run folders of a report on a set that have run: one, or for Calibration and Sun holography, one per run."""
    if name in CALIBRATION:
        base = report_dir(setdir, name)
        if not base.is_dir():
            return []
        runs = [d for d in sorted(base.iterdir()) if d.is_dir() and is_holo_run(d) == (name == 'holo_suncal')]
        return [d for d in runs if has_report(d) or (d / 'run.json').exists()]
    d = report_dir(setdir, name)
    return [d] if has_report(d) or (d / 'run.json').exists() else []


def disk_state(setdir: Path, d: Path) -> tuple[str, str]:
    """(state, why) of the last run in a folder, from its files: done, stale, failed or running (another UI)."""
    status = unfinished(d)
    if status == RUNNING_ELSEWHERE:
        return 'running', 'Running in another UI'
    if status:
        return 'failed', status.capitalize()  # Failed (1), cancelled, interrupted
    if imported(setdir, d):
        return 'done', 'Imported from another set'
    reasons = stale_reasons(setdir, d)
    if reasons:
        return 'stale', 'Out of date: ' + '; '.join(reasons)
    return 'done', ''


def disk_unavailable(setdir: Path, name: str) -> str:
    """Why a report can't run on a set, from its files only (calsets.unavailable() also counts queued
    calibrations), or ''."""
    if name in SCRIPTS and name not in FITS_CAL and uvx_deleted(setdir):
        return 'The set has no UVX files'
    if name in TWO_INTEGRATIONS and (n := n_integrations(setdir)) is not None and n < 2:
        return 'One integration per channel: difference images need two'
    if name in NEEDS_CAL and not cal_runs(setdir):
        return 'Needs a calibration run'
    if name == 'delay_compare' and len(cal_runs(setdir)) < 2:
        return 'Needs two or more calibration runs'
    if name in DAY_ONLY and is_daytime(setdir) is False:
        return 'Night data: needs the Sun up'
    return ''


def ran_when(d: Path) -> float | None:
    """When the last run in a folder ended (or started, if it didn't finish)."""
    rec = run_record(d)
    t = rec.get('finished') or rec.get('started')
    return float(t) if t else report_mtime(d)


def disk_cell(setdir: Path, name: str) -> dict:
    """A report's cell of the matrix, from the set's files.

    Returns:
        dict: 'state' (the worst of its runs), 'why' (for a report not run), 'n' runs, 't' when the newest ran
        (timestamp), 'old' (a done or stale run was made with an older mccs-data-qa), and 'runs', one list each:
        [name (the run folder's, for a calibration; else ''), state, why, when it ran, version, whether the
        version is inferred from the date, whether it is old]. For the quicklook, 'qa': its QA mark.
    """
    runs = []
    for d in run_folders(setdir, name):
        st, why = disk_state(setdir, d)
        v, inferred = run_version(d)
        runs.append([d.name if name in CALIBRATION else '', st, why, ran_when(d), v, inferred, version_old(d)])
    if not runs:
        why = disk_unavailable(setdir, name)
        return {'state': 'n/a' if why else 'none', 'why': why, 'n': 0, 't': None, 'old': False, 'runs': []}
    runs.sort(key=lambda r: r[3] or 0, reverse=True)  # Newest first
    worst = max(runs, key=lambda r: SEVERITY[r[1]])
    cell = {
        'state': worst[1], 'why': '', 'n': len(runs), 't': runs[0][3],
        'old': any(r[6] for r in runs if r[1] in ('done', 'stale')), 'runs': runs,
    }
    if name == 'quicklook':
        cell['qa'] = run_qa(report_dir(setdir, name))
    return cell


def disk_row(setdir: Path, names: list[str]) -> dict:
    """A set's row of the matrix, from its files: a cell per report."""
    return {name: disk_cell(setdir, name) for name in names}


# --- With this UI's queue (event loop only) -------------------------------------------------------------------


def queue_state(setdir: Path, name: str, cell: dict) -> dict:
    """A cell with this UI's runs going and jobs queued on the report laid over it."""
    live = [r for r in REPORTS.live()
            if (r.job or {}).get('name') == name and Path((r.job or {}).get('set') or '/') == setdir]
    queued = [j for j in REPORTS.jobs if j.set == setdir and j.name == name]
    if live:
        return cell | {'state': 'running', 'why': f'Running: {", ".join(run_name(r.dir) for r in live)}'}
    if queued:
        pos = REPORTS.position(queued[0].dir)
        return cell | {'state': 'queued', 'why': f'Queued #{pos}' + (f' (+{len(queued) - 1} more)' * (len(queued) > 1))}
    return cell


def busy(d: Path) -> bool:
    """Whether a run folder has a run going or a job queued in this UI."""
    return bool(REPORTS.position(d)) or any(r.dir == d for r in REPORTS.live())


def rerun_plan(sets: list[Path], names: list[str], failed: bool = False, downstream: bool = True,
               old: bool = False, threshold: str | None = None) -> list[dict]:
    """The runs to run again on some sets: the stale ones of these reports (and the failed ones, with `failed`; those
    made with a mccs-data-qa older than `threshold` (default: the installed one), with `old`); with `downstream`,
    also every report that reads a calibration run being run again. Calibration runs first.

    Returns:
        list: {'set', 'name', 'dir', 'why', 'cals'} per run folder, none of them running or queued already; 'cals' are
        the calibration runs to read instead of those it last read (a delay fit refits only the stale ones), or None.
    """
    want = set(RERUN_STATES if failed else ('stale',))
    plan: dict[Path, dict] = {}
    for s in sets:
        for name in names:
            for d in run_folders(s, name):
                st, why = disk_state(s, d)
                version = old and st == 'done' and version_old(d, threshold) and not imported(s, d)
                if version:
                    st, why = 'stale', f'Made with mccs-data-qa {run_version(d)[0]}, older than {threshold or VERSION}'
                if st in want and not busy(d):
                    cals = None
                    if name == 'delay_fit' and st == 'stale':  # Refit the stale fits, or for a new version, all
                        cals = fitted_runs(s) if version else stale_fits(s) or None
                    plan[d] = {'set': s, 'name': name, 'dir': d, 'why': why, 'cals': cals}
        if not downstream:
            continue
        redo = {d for d, p in plan.items() if p['set'] == s and p['name'] in CALIBRATION}
        fits = report_dir(s, 'delay_fit')
        refit = [c for c in redo if (fits / c.name).is_dir()]  # Delay fits of the runs, written again too
        if refit and 'delay_fit' in names and not busy(fits):
            entry = plan.setdefault(fits, {'set': s, 'name': 'delay_fit', 'dir': fits, 'why': '', 'cals': []})
            entry['cals'] = sorted({*(entry['cals'] or []), *refit})
            entry['why'] = entry['why'] or f'Fits {", ".join(c.name for c in refit)}, which runs again'
        redo |= {fits / c.name for c in redo}
        for name in [n for n in [*NEEDS_CAL, *OPTIONAL_CAL] if n in names and n != 'delay_fit']:
            for d in run_folders(s, name):
                rec = recorded(s, d)
                hit = sorted(c.name for c in (rec[1] if rec else []) if c in redo)
                if hit and d not in plan and not busy(d) and not imported(s, d):
                    plan[d] = {'set': s, 'name': name, 'dir': d, 'why': f'Reads {", ".join(hit)}, which runs again',
                               'cals': None}
    return sorted(plan.values(), key=lambda p: (p['name'] not in CALIBRATION, str(p['set']), str(p['dir'])))


def rerun_job(setdir: Path, name: str, d: Path, by: str = '', cals: list[Path] | None = None) -> ReportJob | str:
    """The job that runs a report folder again with the options it last ran with, or why it can't be.

    Args:
        cals: Calibration runs to read instead of those it last read (rerun_plan()'s 'cals'), or None.
    """
    if imported(setdir, d):
        return 'imported from another set: import it again instead'
    rec = recorded(setdir, d)
    if rec is None:
        if name in NEEDS_CAL or name in CALIBRATION:
            return 'written outside the UI, so its options are unknown'
        rec = ([], [])
    argv, cals = rec[0], cals if cals is not None else rec[1]
    if why := disk_unavailable(setdir, name):
        return why[0].lower() + why[1:]
    if missing := [run_name(c) for c in cals if not c.is_dir()]:
        return f'{", ".join(missing)} no longer exists'
    if module_of(SCRIPTS[name]) not in PARSERS:
        return 'its options are still loading: try again in a moment'
    if err := form_error(setdir, name, argv, cals):
        return err
    job = report_job(setdir, name, argv, d, cals)
    job.by = by
    return job
