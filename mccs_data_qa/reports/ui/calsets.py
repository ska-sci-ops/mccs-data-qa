"""calsets: Calibration sets and the reports run on them, without the UI.

A calibration set is a folder holding `calibration_set.yaml` and one UVX sweep per station. Each report is written
to `<set>/reports/<name>/`, along with its log. Each calibration run (a stefcal option combination, or Sun
holography) goes in its own folder `<set>/reports/calibration/<run>/`, with the `{station}.cal` files that the
delay fit and sensitivity reports read; `reports/calibration/index.html` compares the runs. Delay fit writes
`reports/delay_fit/<run>/`, and Delay comparison plots the fits of the calibration runs picked on its card against
each other in `reports/delay_compare/`, first fitting any picked run that has no delay fit yet; its Compare all
button, and a batch with it, compares every calibration run of each set, and the batch ticks only the sets whose
comparison lacks some of them (see compare_stale()).

Reports run from REPORTS, a queue shared across sets, as many at once as its Queue menu setting allows; quicklooks go
to its front, and reports that read calibration runs wait for them. Conversions and database updates run from TOOLS,
alongside, with their own setting.
Also here: QA marks of sets, runs and stations, set tags, deleting and importing, and the rows of the
the Browse sets grid, read from `<db>/calibration_sets.parquet`.
"""

import contextlib
import fcntl
import functools
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import h5py
from nicegui import app
import openpyxl  # noqa: F401  # import eagerly: pandas' lazy import from concurrent io_bound threads races ("partially initialized module")
import pandas  # noqa: F401  # same reason

from mccs_data_qa import analyse
from mccs_data_qa.reports.ui.argparse_form import (
    PARSERS,
    Field,
    argv_error,
    build_argv,
    form_state,
    hidden_dests,
)
from mccs_data_qa.reports.ui.disk import disk_cache, disk_changed, read_json, read_yaml, refresh_sets, set_cache, set_of_file, write_json
from mccs_data_qa.reports.ui.jobs import RUNNING_ELSEWHERE, Job, JobQueue, Run, ago, module_of

# The report scripts are imported here to rebuild comparison pages, which only save plots
os.environ.setdefault('MPLBACKEND', 'Agg')
DEFAULT_ROOT = Path.cwd()



SET_YAML = 'calibration_set.yaml'
# Report name: script, in card order; custom_tasks.register() adds the custom tasks after these
SCRIPTS = {
    'quicklook': 'quicklook_aa1',
    'calibration': 'run_stefcal',
    'delay_fit': 'delay_fit_report',
    'delay_compare': 'delay_compare',
    'holo_suncal': 'holo_suncal',
    'sensitivity': 'station_sensitivity',
    'diagnose': 'diagnose',
}
CALIBRATION = ('calibration', 'holo_suncal')  # Write a calibration run folder in reports/calibration/
# Lists, not tuples, where custom_tasks.register() adds custom tasks
NEEDS_CAL = ['delay_fit', 'delay_compare', 'sensitivity']  # Read the {station}.cal files of calibration runs
FITS_CAL = ('delay_fit', 'delay_compare')  # Write delay fits, to `delay_fit/<run>` per calibration run read
OPTIONAL_CAL = ['diagnose']  # Can read a calibration run, if one is picked
# Delay fit's Fit new (runs without a fit) and Refit all (every run); Delay comparison's Compare all (every run).
# In a batch, each set's own runs
FIT_NEW, FIT_ALL = 'new', 'all'
DELAY_CAL = ('sensitivity',)  # Can also read a delay fit run, with its calibration run's amplitudes
INDENTED = ('delay_fit', 'delay_compare')  # Cards shown under the Calibration card
PRIORITY = ['quicklook']  # Queued ahead of the other reports
DAY_ONLY = ['holo_suncal']  # Need the Sun up
TWO_INTEGRATIONS = ['sensitivity']  # Need two integrations per channel, for difference images
# Report name: (icon, title, one-line description) for its card
INFO = {
    'quicklook': ('visibility', 'Quicklook', 'Calibrates one channel, then makes all-sky images and compares the stations.'),
    'calibration': ('tune', 'Calibration', 'Calibrates every channel with StefCal and writes the {station}.cal files.'),
    'delay_fit': ('timeline', 'Delay fit', 'Fits delays to the gain phases of the calibration runs.'),
    'delay_compare': (
        'compare',
        'Delay comparison',
        'Plots the delay fits of the picked calibration runs against each other, fitting any run that has none first.',
    ),
    'holo_suncal': (
        'wb_sunny',
        'Sun holography',
        'Calibrates on the Sun by self-holography and adds the run to the calibration summary.',
    ),
    'sensitivity': ('speed', 'Sensitivity', 'Measures SEFD and A/T from difference images, so it needs two '
                                            'integrations per channel.'),
    'diagnose': (
        'troubleshoot',
        'Diagnose',
        'Checks every antenna for faults and lists the suspects. A calibration run adds delay checks.',
    ),
}
SET_ARGS = ('datadir', 'eb', 'outdir', 'caldir', 'delay_caldir', 'fitdir', 'db')  # Filled in from the selected set
# Form fields shown only for these --cal-model values
CAL_MODEL_ONLY = {
    'sky_model': ('sun+sky', 'sky'),
    'sun_fwhm': ('sun+sky', 'sun-ext'),
    'n_flux_iter': ('sun+sky',),
    'min_gsm_snr': ('sun+sky',),
    'min_sun_alt': ('sun+sky',),
    # The MCCS solver has its own antenna flagging, beam (EEPs) and sky model; only mccs-gsm has an NSIDE
    'sigma_thr': ('sun+sky', 'sky', 'sun', 'sun-ext'),
    'beam': ('sun+sky', 'sky', 'sun', 'sun-ext'),
    'nside': ('sun+sky', 'sky', 'sun', 'sun-ext', 'mccs-gsm'),
    'min_baseline': ('sky', 'sun', 'sun-ext'),  # suncal and the MCCS solver take no baseline cut
    'mccs_eep': ('mccs-gsm', 'mccs-sun'),  # mccs-sunfast has no EEPs
}


ONLY_WHEN = {'cal_model': CAL_MODEL_ONLY}


# Form select labels, by field and choice
CHOICE_LABELS = {
    'cal_model': {
        'sun+sky': 'low-uv: diffuse sky + Sun (extended)',
        'sky': 'low-uv: diffuse sky',
        'sun': 'low-uv: Sun (point source)',
        'sun-ext': 'low-uv: Sun (extended)',
        'mccs-gsm': 'MCCS cal: GSM (GSM + point Sun, EEPs)',
        'mccs-sun': 'MCCS cal: SUN (point Sun, EEPs)',
        'mccs-sunfast': 'MCCS cal: SUN_FAST (point Sun, no EEPs)',
    },
    'sky_model': {'mckay25': 'mckay25 (above 60 MHz only)'},
    'mccs_eep': {'regular': 'regular (npz, $EEP_PATH)'},
}
SET_QA = ('healthy', 'mostly_healthy', 'degraded', 'fail')
STATION_QA = ('healthy', 'mostly_healthy', 'degraded', 'fail')  # Per station, in a quicklook
CAL_QA = ('pass', 'fail')  # Per station, in a calibration run


# QA marks in order of severity; their colours are the --color-qa-* variables in report_ui.css
QA_SEVERITY = ('pass', 'healthy', 'mostly_healthy', 'degraded', 'fail')


QA_ICON = {
    'pass': 'check_circle',
    'healthy': 'check_circle',
    'mostly_healthy': 'check_circle_outline',
    'degraded': 'warning',
    'fail': 'cancel',
}


# Settings shared by every user: the sets folder, and the db and DAQ folders for the sets page
STATE = {'root': DEFAULT_ROOT, 'db': Path('db'), 'daq_dir': Path('/home/jovyan/daq-data'),
         'test_executions': Path('/home/jovyan/shared/test_executions')}

_NAV: dict[str, dict] = {}  # Per browser, by the id in its cookie; in memory, so reset when the UI restarts


def nav() -> dict:
    """This browser's navigation state, kept across its page loads: 'dir' browsed, 'set' selected, 'filter' of the
    folder list, and one-shot 'show_run' / 'show_tool'. Call it from a page or an event handler, not at import."""
    return _NAV.setdefault(app.storage.browser['id'], {'dir': STATE['root'], 'set': None, 'filter': ''})


# Kept by Delete reports: the conversion log belongs to the set, and the set QA mark is the reviewer's
KEEP_IN_REPORTS = ('convert', 'set_qa.json')


# calibration_sets.xlsx 'Calibration Sets' column: grid field
SET_FIELDS = {
    'Set ID': 'set_id',
    'Date (UTC)': 'date',
    'LST (hr)': 'lst',
    'UTC Time': 'utc',
    'Perth Local Time (AWST)': 'awst',
    'Day/Night (AWST)': 'day',
    'Observations': 'n_obs',
    'Timesteps': 'n_timesteps',
    'Stations': 'stations',
    'Failed': 'n_failed',
    'Failed stations': 'failed_stations',
    'Status': 'status',
    'On disk': 'on_disk',
}
DETAIL_COLS = ('Station ID', 'Observation ID', 'UTC Start', 'n_timesteps', 'n_files', 'Duration (s)', 'Status', 'error', 'on_disk')


# Set folder options of mccs-convert-set, filled in by the page
CONVERT_SET_ARGS = ('set_id', 'xlsx', 'daq_dir', 'out_dir', 'list', 'obs', 'station')
CONVERT, SPIDER = 'mccs_data_qa.convert_set', 'mccs_data_qa.cli'




@dataclass
class ReportJob(Job):
    """A report on a set waiting in REPORTS: `argv` holds its form options; the set's arguments are added at start."""

    set: Path | None = None
    name: str = ''  # Report name, a key of SCRIPTS
    caldirs: list[Path] = field(default_factory=list)  # Calibration run folders read

    def command_argv(self) -> list[str]:
        return set_argv(self) + self.argv


def report_job(
    setdir: Path, name: str, argv: list[str], d: Path | None = None, caldirs: list[Path] | None = None
) -> ReportJob:
    """A report job on a set.

    Args:
        setdir (Path): Calibration set.
        name (str): Report name.
        argv (list): Form arguments.
        d (Path): Run folder. (default: `run_dir()` without form values)
        caldirs (list): Calibration run folders, for delay fit and sensitivity.
    """
    return ReportJob(
        d or run_dir(setdir, name), SCRIPTS[name], argv, priority=name in PRIORITY,
        set=setdir, name=name, caldirs=caldirs or [],
    )


def enqueue(
    setdir: Path, name: str, argv: list[str], d: Path | None = None, caldirs: list[Path] | None = None
) -> Run | None:
    """Queue a report (see report_job()), then start whatever can start. Returns its run if it started straight away."""
    return REPORTS.add(report_job(setdir, name, argv, d, caldirs))



def set_argv(job: ReportJob) -> list[str]:
    """Arguments that point a script at the set's files, its report folder, and the calibration runs it reads."""
    args = {'datadir': job.set, 'eb': '*', 'outdir': report_dir(job.set, job.name)}
    if job.name == 'delay_compare':
        args['fitdir'] = report_dir(job.set, 'delay_fit')
    if job.name == 'diagnose':
        args['db'] = STATE['db']  # Its per-antenna tables, kept for trends across sets
    argv = [f'--{k}={v}' for k, v in args.items()]
    if not job.caldirs:
        return argv
    # A delay fit run is read with the calibration run of the same name, for its amplitudes
    delay = [d for d in job.caldirs if d.parent.name == 'delay_fit']
    cals = [report_dir(job.set, 'calibration') / d.name if d in delay else d for d in job.caldirs]
    return argv + ['--caldir', *map(str, cals)] + (['--delay-caldir', *map(str, delay)] if delay else [])


def report_form(name: str, key: str = '') -> tuple[list[Field], dict]:
    """Form fields of a report's script, without the set-derived ones, and their values (kept per key, e.g. per
    browser). Its parser must be loaded."""
    script = SCRIPTS[name]
    return form_state(module_of(script), SET_ARGS, key)


def form_argv(fields: list[Field], values: dict) -> list[str]:
    """A report form's argv, leaving out the options hidden for the --cal-model (e.g. --beam for mccs-*)."""
    return build_argv(fields, values, hidden_dests(values, ONLY_WHEN))


def form_error(setdir: Path, name: str, argv: list[str], caldirs: list[Path]) -> str:
    """argparse's error for a report's argv with the set's arguments added, as the queue will run it, or ''."""
    if name == 'delay_fit' and not caldirs:
        return 'there is no calibration run to fit'
    if name == 'delay_compare' and len(caldirs) < 2:
        return 'pick two or more calibration runs to compare'
    if name in FITS_CAL and (failed := [d.name for d in caldirs if failed_cal(d)]):
        return f'calibration run {", ".join(failed)} failed QA'
    job = report_job(setdir, name, argv, run_dir(setdir, name), caldirs)
    return argv_error(PARSERS[module_of(SCRIPTS[name])], job.command_argv())



def _fits(job: ReportJob) -> set[Path]:
    """`delay_fit/<run>` per calibration run a delay fit or comparison reads."""
    return {report_dir(job.set, 'delay_fit') / d.name for d in job.caldirs} if job.name in FITS_CAL else set()


def _writes(job: ReportJob) -> set[Path]:
    """Run folders a job will write: its own, and for a delay fit or comparison, `delay_fit/<run>` per run read.

    A comparison writes only the fits it is missing, but might write any of them.
    """
    return {job.dir} | _fits(job)


def _reads(job: ReportJob) -> set[Path]:
    """Calibration (or delay fit) run folders a job reads; a comparison also reads its runs' delay fits."""
    # A delay fit run is read with the calibration run of the same name, see set_argv()
    return set(job.caldirs) | (_fits(job) if job.name == 'delay_compare' else set()) | {
        report_dir(job.set, 'calibration') / d.name for d in job.caldirs if d.parent.name == 'delay_fit'
    }


def cal_ready(job: ReportJob) -> bool:
    """Whether the calibration runs a job reads are done, and no other queued job will rewrite them."""
    reads = _reads(job)
    if job.name not in NEEDS_CAL and not reads:
        return True
    # Not the job itself: a comparison writes the delay fits it reads
    pending = set().union(*(_writes(j) for j in REPORTS.jobs if j is not job))
    has_cals = bool(job.caldirs) or job.name not in NEEDS_CAL
    return has_cals and all(has_cal_files(d) for d in job.caldirs) and not reads & pending


def run_now_blocked(job: ReportJob) -> str:
    """Why a queued job can't start alongside the running ones, or '' if it can."""
    if not cal_ready(job):
        return 'Waits for calibration'
    live = {r.dir for r in REPORTS.live()}
    # The delay fits a running comparison may write, which aren't under its own folder
    live |= set().union(*(_writes(j) for j in map(_live_job, REPORTS.live()) if j is not None))
    # A folder clashes if a live run writes it or a folder above it (e.g. delay_fit/ over delay_fit/<run>)
    if any(p in live or live & set(p.parents) for p in _writes(job) | _reads(job)):
        return 'A running report uses its folders'
    if any(busy_elsewhere(p) for p in _writes(job) | _reads(job)):
        return 'Another UI is running a report in its folders'
    return ''


def _live_job(r: Run) -> ReportJob | None:
    """The report job a run was started from, or None if it wasn't one (or ran before jobs were recorded)."""
    if not r.job or 'set' not in r.job:
        return None
    return job_from_spec(r.job)


def _after_run(r: Run):
    """Mark the stations of a quicklook that finished, from its flagged antennas."""
    if r.returncode == 0 and r.script == SCRIPTS['quicklook']:
        auto_station_qa(r.dir)


# Reports, shared across sets; conversions and database updates, alongside. Each runs max_jobs at once
def tool_blocked(job: Job) -> str:
    """Why a conversion or database update can't start now: another UI on the root is running it, or ''."""
    r = Run.load(job.dir, with_log=False)  # Not cached: the database update's folder is in no set
    return 'Another UI is running it' if r is not None and r.running_elsewhere() else ''


REPORTS = JobQueue('reports', ready=cal_ready, blocked=run_now_blocked, on_finished=_after_run)
TOOLS = JobQueue('tools', blocked=tool_blocked)


def job_from_spec(spec: dict) -> Job:
    """A job to resume, from its `jobs.job_spec()`: a ReportJob if it was one, else a Job.

    A calibration resumes with --reuse-cal, so it keeps the stations and channels already solved; anything else
    runs again from the start.
    """
    spec = {k: v for k, v in spec.items() if k != 'queued'}  # Queued now
    argv = list(spec['argv'])
    if spec['script'] == SCRIPTS['calibration'] and '--reuse-cal' not in argv:
        argv.append('--reuse-cal')
    paths = {'dir': Path(spec['dir'])}
    if 'set' not in spec:
        return Job(**spec | paths | {'argv': argv})
    paths |= {'set': Path(spec['set']), 'caldirs': [Path(d) for d in spec['caldirs']]}
    return ReportJob(**spec | paths | {'argv': argv})


def resume(entry: dict) -> Run | None:
    """Queue a job interrupted by the UI stopping, a `jobs.INTERRUPTED` entry. Returns its run if it started."""
    queue = TOOLS if entry['queue'] == TOOLS.name else REPORTS
    return queue.add(job_from_spec(entry['job']))



def run_for(d: Path, name: str) -> Run | None:
    """The run in a folder started since the UI started, or the last one on disk.

    A report written outside the UI (e.g. from the command line), or the calibration comparison page,
    has no run.json, so it is returned as a finished run with no log.
    """
    r = REPORTS.runs.get(d) or Run.load(d)
    if r is None and has_report(d):
        # .get(): a report of a custom task no longer in the tasks file still shows
        r = Run(d, SCRIPTS.get(name, name), [], (d / 'index.html').stat().st_mtime, returncode=0)
    return r


def by_line(mark: dict) -> str:
    """'by DP, 2 h ago' for a QA mark, or ''."""
    if not mark.get('updated'):
        return ''
    return f'by {mark.get("by") or "?"}, {ago(mark["updated"])}'


def report_dir(setdir: Path, name: str) -> Path:
    """Output folder of a report on a set: `reports/calibration` for the calibrations, else `reports/<name>`."""
    return setdir / 'reports' / ('calibration' if name in CALIBRATION else name)


def form_min_baseline(values: dict) -> float:
    """The form's StefCal baseline cut, ignoring a value left in the field after --cal-model changed to one
    that hides it."""
    from mccs_data_qa.reports.report import resolve_min_baseline

    hidden = 'min_baseline' in hidden_dests(values, ONLY_WHEN)
    return resolve_min_baseline(values['cal_model'], None if hidden else values.get('min_baseline'))


def run_dir(setdir: Path, name: str, values: dict | None = None) -> Path:
    """Folder of a run of a report: `reports/calibration/<run>` for a calibration, else `reports/<name>`.

    A stefcal run is named from its form values; without them, this is the calibration folder.
    """
    # Imported with the scripts, after startup
    from mccs_data_qa.reports.report import cal_variant, holo_run

    if name == 'holo_suncal':
        return report_dir(setdir, name) / holo_run((values or {}).get('eep'))
    if name == 'calibration' and values:
        run = cal_variant(
            values['cal_model'],
            values['leakage'],
            values['beam'],
            values['sky_model'],
            values['nside'],
            values.get('mccs_eep', 'regular'),
            form_min_baseline(values),
        )
        return report_dir(setdir, name) / run
    return report_dir(setdir, name)


def set_of(d: Path) -> Path:
    """Set folder of a run folder."""
    return next(p for p in d.parents if p.name == 'reports').parent


def run_name(d: Path) -> str:
    """'<report>[/<run>]' for a run folder."""
    return d.relative_to(set_of(d) / 'reports').as_posix()


def run_label(d: Path) -> str:
    """'<set> / <report>[/<run>]' for a run folder."""
    return f'{set_of(d).name} / {run_name(d)}'


@set_cache
def has_report(d: Path) -> bool:
    """Whether the run folder holds its report page."""
    return (d / 'index.html').exists()


def is_holo_run(d: Path) -> bool:
    """Whether a run folder is a Sun holography run: HOLO_RUN, or one of its EEP-corrected variants."""
    base = run_dir(set_of(d), 'holo_suncal')
    return d.parent == base.parent and (d.name == base.name or d.name.startswith(f'{base.name}_'))


def holo_runs(setdir: Path) -> list[Path]:
    """Sun holography run folders of a set the UI can show (a live run, a run.json or a report), newest first."""
    d = report_dir(setdir, 'holo_suncal')
    if not d.is_dir():
        return []
    runs = [
        p for p in d.iterdir()
        if is_holo_run(p) and (p in REPORTS.runs or has_report(p) or (p / 'run.json').exists())
    ]
    return sorted(runs, key=started_at, reverse=True)


def report_ran(setdir: Path, name: str) -> bool:
    """Whether a set has a report page for a report; for holo_suncal, from any of its runs."""
    if name == 'holo_suncal':
        d = report_dir(setdir, name)
        return d.is_dir() and any(is_holo_run(p) and has_report(p) for p in d.iterdir())
    return has_report(run_dir(setdir, name))


@set_cache
def report_mtime(d: Path) -> float | None:
    """Modification time of the run folder's report page, or None if there is none."""
    with contextlib.suppress(OSError):
        return (d / 'index.html').stat().st_mtime
    return None


@set_cache
def has_cal_files(d: Path, pattern: str = '*.cal') -> bool:
    """Whether the run folder holds cal files."""
    return any(d.glob(pattern))


@set_cache
def cal_runs(setdir: Path) -> list[Path]:
    """Calibration run folders of a set that hold cal files, newest first. Don't change the list: it is cached."""
    runs = [d for d in report_dir(setdir, 'calibration').glob('*/') if has_cal_files(d)]
    return sorted(runs, key=lambda d: d.stat().st_mtime, reverse=True)


def set_runs(setdir: Path) -> list[Path]:
    """Run folders of a set the UI can show: the calibration comparison page and runs, then the other reports."""
    cal = report_dir(setdir, 'calibration')
    dirs = [cal, *sorted(cal.glob('*/'))] + [report_dir(setdir, n) for n in SCRIPTS if n not in CALIBRATION]
    return [d for d in dirs if has_report(d) or (d / 'run.json').exists() or d in REPORTS.runs]


def started_at(d: Path) -> float:
    """Start time of the run in a folder, or its report's time if written outside the UI."""
    r = REPORTS.runs.get(d)
    if r:
        return r.started
    meta = read_json(d / 'run.json')
    return meta['started'] if 'started' in meta else (d / 'index.html').stat().st_mtime


@set_cache
def run_qa(d: Path) -> str:
    """QA mark of the run in a folder: its worst station mark, 'stale' if for an earlier run, or 'unreviewed'."""
    qa = read_json(d / 'qa.json')
    if not qa.get('status'):
        return 'unreviewed'
    return qa['status'] if qa.get('run_started') == started_at(d) else 'stale'


def qa_choices(d: Path) -> tuple:
    """Station QA marks of the run in a folder: STATION_QA for a quicklook, CAL_QA for a calibration run, else ()."""
    s = set_of(d)
    if d == report_dir(s, 'quicklook'):
        return STATION_QA
    return CAL_QA if d.parent == report_dir(s, 'calibration') else ()


@set_cache
def qa_label(d: Path, qa: str) -> str:
    """Chip text of a run's QA mark, with the failed stations of a degraded calibration run, e.g. (2/14)."""
    text = f'QA {qa.replace("_", " ")}'
    if qa == 'degraded' and qa_choices(d) == CAL_QA:
        status = [m.get('status') for m in station_marks(d).values() if m.get('status')]
        text += f' ({status.count("fail")}/{len(status)})'
    return text


def station_marks(d: Path) -> dict:
    """Station QA marks of the run in a folder, {station_id: {status, note, by, updated}}.

    Marks made on an earlier run keep only their note.
    """
    marks = read_json(d / 'qa.json').get('stations', {})
    if run_qa(d) == 'stale':
        return {st: {'note': m.get('note', '')} for st, m in marks.items()}
    return marks


def write_station_marks(d: Path, marks: dict, by: str):
    """Write the station QA marks of the run in a folder, and the run's status from them.

    A calibration run passes if every marked station passes, is degraded if over half pass, and else fails.
    A quicklook takes its worst station mark.
    """
    status = [m['status'] for m in marks.values() if m.get('status')]
    worst = max(status, key=QA_SEVERITY.index, default=None)
    if worst == 'fail' and qa_choices(d) == CAL_QA and status.count('pass') > len(status) / 2:
        worst = 'degraded'
    qa = {'status': worst, 'by': by, 'updated': time.time(), 'run_started': started_at(d)}
    write_json(d / 'qa.json', qa | {'stations': marks}, indent=1)


def save_station_qa(d: Path, station: str, status: str | None, note: str, by: str):
    """Write the QA mark and note of a station in the run in a folder, by a reviewer."""
    marks = station_marks(d)
    marks[station] = {'status': status, 'note': note, 'by': by, 'updated': time.time()}
    write_station_marks(d, marks, by)


def flag_qa(n_flagged: int) -> str:
    """Station QA mark from its number of flagged antennas: healthy under 10, degraded over 20."""
    if n_flagged < 10:
        return 'healthy'
    return 'mostly_healthy' if n_flagged <= 20 else 'degraded'


def auto_station_qa(d: Path):
    """Mark the stations of a quicklook from their flagged antennas in its flags.json.

    Stations already marked on this run keep their mark.
    """
    flags = read_json(d / 'flags.json')
    if not flags:
        return
    marks = station_marks(d)
    for st, n in flags.items():
        if not marks.get(st, {}).get('status'):
            marks[st] = {
                'status': flag_qa(n),
                'note': f'Flagged antennas: {n}',
                'by': 'auto',
                'updated': time.time(),
            }
    write_station_marks(d, marks, 'auto')


def set_stations(setdir: Path) -> list[str]:
    """Station IDs in a set's file list, s8 before s9 before s10."""
    from mccs_data_qa.reports.report import station_key

    files = read_set(setdir).get('filelist') or []
    return sorted({str(f['station_id']) for f in files if f.get('station_id')}, key=station_key)


def set_qa_path(setdir: Path) -> Path:
    """File of a set's QA mark, {status, note, by, updated}."""
    return setdir / 'reports' / 'set_qa.json'


def set_qa(setdir: Path) -> str:
    """QA mark of a set: one of SET_QA, or 'unreviewed'."""
    return read_json(set_qa_path(setdir)).get('status') or 'unreviewed'


def save_set_qa(setdir: Path, status: str | None, note: str, by: str):
    """Write the QA mark and note of a set, by a reviewer."""
    mark = {'status': status, 'note': note, 'by': by, 'updated': time.time()}
    write_json(set_qa_path(setdir), mark, indent=1)


def tags_path() -> Path:
    """File of all sets' tags, {set folder name: [tag, ...]}: in the db folder, so unconverted sets can be tagged
    and tags survive Delete set and re-conversion."""
    return STATE['db'] / 'set_tags.json'


def clean_tags(tags) -> list[str]:
    """Tags as stored, sorted: '#DCP night' is 'dcp-night'. Letters, digits, - and _ only: the grid renders tags as HTML."""
    return sorted({re.sub(r'[^\w-]', '', '-'.join(str(t).lower().split())) for t in tags} - {''})


@functools.lru_cache(maxsize=2)
def _read_tags(path: Path, mtime: int) -> dict[str, list[str]]:
    """Tags file contents (cached per file version, as the grid reads it every tick), cleaned again on read: the
    file is synced with acacia and can be edited by hand."""
    data = read_json(path)
    if not isinstance(data, dict):
        return {}
    return {k: tags for k, v in data.items() if isinstance(v, list) and (tags := clean_tags(v))}


def all_set_tags() -> dict[str, list[str]]:
    """{set folder name: [tag, ...]}, or {} before anything is tagged."""
    path = tags_path()
    return _read_tags(path, path.stat().st_mtime_ns) if path.exists() else {}


def set_tags(name: str) -> list[str]:
    """Tags of the set in the folder of this name, without their '#'."""
    return all_set_tags().get(name, [])


def all_tags() -> list[str]:
    """Every tag in use, for autocomplete."""
    return sorted({t for tags in all_set_tags().values() for t in tags})


def save_set_tags(name: str, tags: list[str]):
    """Write the tags of the set in the folder of this name: '#DCP night' is stored as 'dcp-night'."""
    clean = clean_tags(tags)
    lock = tags_path().with_name('.set_tags.lock')  # Not the tags file: write_json() replaces that
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # Other UIs on the root save tags too: read and write theirs in turn
        _read_tags.cache_clear()
        data = dict(all_set_tags())  # Copy: the cached dict must not change
        if clean:
            data[name] = clean
        else:
            data.pop(name, None)
        write_json(tags_path(), data, indent=1, sort_keys=True)
    # A save within the file's mtime resolution (coarse on some NFS) would otherwise read the cache from before it
    _read_tags.cache_clear()


@set_cache
def n_integrations(setdir: Path) -> int | None:
    """Integrations per channel in the set's first UVX file, or None if it can't be read."""
    try:
        uvx = sorted(setdir.glob('*.uvx'))[0]
        return _n_integrations(uvx, uvx.stat().st_mtime_ns)
    except (IndexError, OSError, KeyError):
        return None


@functools.lru_cache(maxsize=512)
def _n_integrations(uvx: Path, mtime: int) -> int:
    """n_integrations() of a UVX file, cached per file version: a re-convert rewrites it."""
    with h5py.File(uvx, 'r') as h:
        return len(h['visibilities/coords/time/unix'])


def is_daytime(setdir: Path) -> bool | None:
    """Whether the set was observed in the day, from its yaml, or None if the yaml doesn't say."""
    days = {d.get('Day/Night (AWST)') for d in read_set(setdir).get('set_details') or []} - {None}
    return 'Day' in days if days else None


def unavailable(setdir: Path, name: str, values: dict | None = None) -> str:
    """Why a report can't be run or queued on a set with these form values, or '' if it can."""
    if name in SCRIPTS and name not in FITS_CAL and uvx_deleted(setdir):  # Delay fits read cal files only
        return 'The set has no UVX files: convert it again from Browse sets.'
    n = n_integrations(setdir) if name in TWO_INTEGRATIONS else None
    if n is not None and n < 2:
        return 'The set has one integration per channel, but difference images need two.'
    if name in NEEDS_CAL and not cal_coming(setdir):
        return 'This needs a calibration run: run Calibration or Sun holography first.'
    if name == 'delay_compare' and len(fit_runs(setdir)) < 2:
        return 'This needs two or more calibration runs to compare.'
    if name in DAY_ONLY and is_daytime(setdir) is False:
        return 'The data were taken at night, and this needs the Sun up.'
    if values and 'cal_model' in values:
        from mccs_data_qa.reports.report import SUN_ONLY_MODELS, cal_args_problem

        if values['cal_model'] in SUN_ONLY_MODELS and is_daytime(setdir) is False:
            return 'The data were taken at night, and a Sun-only cal needs the Sun up.'
        return cal_args_problem(
            values['cal_model'],
            values['leakage'],
            values['beam'],
            values.get('mccs_eep', 'regular'),
            form_min_baseline(values),
        )
    return ''


def cal_warning(setdir: Path, values: dict) -> str:
    """A warning about form values that can run on a set but probably shouldn't, or ''."""
    if values.get('cal_model') == 'sky' and is_daytime(setdir):
        return (
            'The data were taken by day, so the Sun is up, but it is not in the sky model. '
            'low-uv: diffuse sky + Sun (extended) includes it.'
        )
    return ''


@set_cache
def read_set(setdir: Path) -> dict:
    """The set's calibration_set.yaml. Don't change it: it is cached."""
    return read_yaml(setdir / SET_YAML)


def cal_runs_coming(setdir: Path) -> list[Path]:
    """Folders of the set's calibration runs going or queued."""
    live = [r.dir for r in REPORTS.live() if r.dir.parent == report_dir(setdir, 'calibration')]
    return live + [j.dir for j in REPORTS.jobs if j.set == setdir and j.name in CALIBRATION]


def failed_cal(d: Path) -> bool:
    """Whether a calibration run folder is marked QA fail and isn't being run again, so delay fit can't read it."""
    if d.parent.name != 'calibration':
        return False
    return d not in cal_runs_coming(set_of(d)) and run_qa(d) == 'fail'


@set_cache
def unfinished(d: Path) -> str:
    """Status of the last run in a folder if it didn't finish ('interrupted', 'failed (-9)', 'cancelled'), else ''.

    A live run reads as interrupted here (its run.json has no return code yet): callers rule those out first.
    """
    r = Run.load(d, with_log=False)
    return r.status if r is not None and r.status != 'done' else ''


def busy_elsewhere(d: Path) -> bool:
    """Whether another UI on the root (or a UI that stopped) is running a report or conversion in a folder.

    The cached unfinished() answers no at once; a yes is checked again, as that run may have stopped since.
    """
    if unfinished(d) != RUNNING_ELSEWHERE:
        return False
    r = Run.load(d, with_log=False)
    return r is not None and r.running_elsewhere()


def fit_runs(setdir: Path) -> list[Path]:
    """Calibration runs of a set delay fit can read, done or coming: those not marked QA fail, nor left unfinished."""
    coming = cal_runs_coming(setdir)
    return [d for d in dict.fromkeys(cal_runs(setdir) + coming) if not failed_cal(d) and (d in coming or not unfinished(d))]


def cal_paths(setdir: Path, names: list[str]) -> list[Path]:
    """Calibration (or delay fit, 'delay_fit/<run>') run folders of these names in a set.

    FIT_ALL is every calibration run delay fit can read, done or coming; FIT_NEW those of them without a delay fit.
    """
    if names in ([FIT_ALL], [FIT_NEW]):
        runs = fit_runs(setdir)
        fitted = {d.name for d in delay_fit_runs(setdir)} if names == [FIT_NEW] else set()
        return [d for d in runs if d.name not in fitted]
    return [setdir / 'reports' / n if '/' in n else report_dir(setdir, 'calibration') / n for n in names]


def compared_runs(d: Path) -> list[str] | None:
    """Names of the calibration runs a delay comparison folder's report compares, or None if it doesn't say.

    From its compared.json, or for a comparison written before those, the runs its last UI run was queued with.
    """
    from mccs_data_qa.reports.delay_fit_report import COMPARED

    if runs := read_json(d / COMPARED).get('runs'):
        return list(runs)
    r = Run.load(d, with_log=False)
    caldirs = ((r.job if r else None) or {}).get('caldirs')
    return [Path(c).name for c in caldirs] if caldirs else None


def _newest_cal(d: Path, pattern: str) -> float:
    """Modification time of the newest file matching pattern in a run folder, or 0 if none."""
    return max((p.stat().st_mtime for p in d.glob(pattern)), default=0.0)


def compare_stale(setdir: Path, runs: list[Path]) -> str:
    """What a set's delay comparison report lacks of these calibration runs, or '' if it compares them all as they
    are now (or was never written, so a batch runs it anyway).

    Lists runs it doesn't compare, runs it compares that are gone, and runs whose cal files or delay fit changed
    since, or are being calibrated again.
    """
    d = run_dir(setdir, 'delay_compare')
    t = report_mtime(d)
    if t is None:
        return ''
    compared = compared_runs(d)
    if compared is None:
        return 'runs compared unknown'
    names = [r.name for r in runs]
    coming = cal_runs_coming(setdir)
    fits = report_dir(setdir, 'delay_fit')
    changed = [
        r.name for r in runs
        if r.name in compared
        and (r in coming or max(_newest_cal(r, '*.cal'), _newest_cal(fits / r.name, '*_delay.cal')) > t)
    ]
    notes = [
        ('new', [n for n in names if n not in compared]),
        ('changed', changed),
        ('gone', [n for n in compared if n not in names]),
    ]
    return '; '.join(f'{label} {", ".join(sorted(ns))}' for label, ns in notes if ns)


def batch_state(setdir: Path, name: str, values: dict, cal_names: list[str]) -> tuple[str, bool, str]:
    """(why the report can't be queued on a set in a batch, or ''; whether it overwrites a report there; why its
    report there needs redoing, else '': its last run didn't finish (that run's status), or for a comparison of
    every run, the runs it lacks (see compare_stale())).

    A batch runs the same options on every set, and reads calibration runs of the same names, or with FIT_ALL or
    FIT_NEW, each set's own runs (see cal_paths()).
    """
    d = run_dir(setdir, name, values)
    coming = cal_runs_coming(setdir)
    every = cal_names in ([FIT_ALL], [FIT_NEW])
    have = {x.name for x in cal_runs(setdir) + coming}
    have |= {f'delay_fit/{x.name}' for x in delay_fit_runs(setdir)} if name in DELAY_CAL else set()
    missing = [] if every else [n for n in cal_names if n not in have]
    paths = [] if missing else cal_paths(setdir, cal_names)
    failed = [x.name for x in paths if failed_cal(x)] if name in FITS_CAL else []
    # A calibration killed part-way can still hold some stations' cal files
    cut = [f'{x.name} ({u})' for x in paths if x not in coming and (u := unfinished(x))]
    busy = REPORTS.position(d) or (d in REPORTS.runs and REPORTS.runs[d].live) or busy_elsewhere(d)
    reason = (
        unavailable(setdir, name, values)
        or ('No calibration run is picked.' if name in NEEDS_CAL and not cal_names else '')
        or ('Every calibration run has a delay fit.' if cal_names == [FIT_NEW] and not paths else '')
        or ('There is no calibration run to read.' if every and not paths else '')
        or ('Pick two or more calibration runs.' if name == 'delay_compare' and len(paths or cal_names) < 2 else '')
        or (f'The set has no calibration run {", ".join(missing)}.' if missing else '')
        or (f'Calibration run {", ".join(failed)} failed QA.' if failed else '')
        or (f'Calibration run {", ".join(cut)} did not finish.' if cut else '')
        or ('It is already queued or running.' if busy else '')
    )
    # Fit new only adds the new runs' fits to the delay fit page
    overwrites = has_report(d) and cal_names != [FIT_NEW]
    redo = '' if busy else unfinished(d)
    if not redo and not reason and name == 'delay_compare' and cal_names == [FIT_ALL]:
        redo = compare_stale(setdir, paths)
    return reason, overwrites, redo


@set_cache
def delay_fit_runs(setdir: Path) -> list[Path]:
    """Delay fit run folders of a set that hold delay cal files. Don't change the list: it is cached."""
    return sorted(d for d in report_dir(setdir, 'delay_fit').glob('*/') if has_cal_files(d, '*_delay.cal'))


def cal_in_use(d: Path) -> str:
    """Why a calibration run can't be deleted now, or '' if it can."""
    fits = report_dir(set_of(d), 'delay_fit') / d.name  # Deleted with it
    if any(j.dir == d or {d, fits} & set(j.caldirs) for j in REPORTS.jobs):
        return 'It is queued, or a queued report reads it.'
    if any(r.dir == d or str(d) in r.argv for r in REPORTS.live()):
        return 'It is running, or a running report reads it.'
    readers = [report_dir(set_of(d), n) for n in (*NEEDS_CAL, *OPTIONAL_CAL)]
    if busy_elsewhere(d) or any(
        busy_elsewhere(x) and (r := Run.load(x, with_log=False)) and str(d) in r.argv for x in readers
    ):
        return 'Another UI is running it, or a report that reads it.'
    return ''


def delete_cal_run(d: Path):
    """Delete a calibration run and its delay fits, and rebuild the comparison pages of both."""
    from mccs_data_qa.reports.delay_fit_report import delay_fit_summary
    from mccs_data_qa.reports.run_stefcal import write_summary

    s = set_of(d)
    shutil.rmtree(d)
    disk_changed(s)
    write_summary(report_dir(s, 'calibration'))
    fits = report_dir(s, 'delay_fit') / d.name
    if fits.is_dir():
        shutil.rmtree(fits)
        delay_fit_summary(report_dir(s, 'delay_fit'))
    disk_changed(s)  # Again: reads made while the comparison pages were rewritten are stale


def set_in_use(s: Path) -> str:
    """Why a set's files can't be deleted now (a report or conversion running or queued on it), or ''."""
    s = s.resolve()

    def touches(paths) -> bool:
        return any(p.resolve() == s or s in p.resolve().parents for p in paths)

    def names(r: Run | Job) -> bool:
        return any(str(s) in a for a in r.argv)

    live = REPORTS.live()
    if touches([r.dir for r in live]) or any(names(r) for r in live):
        return 'A report is running on it.'
    if any(j.set.resolve() == s or touches([j.dir, *j.caldirs]) for j in REPORTS.jobs):
        return 'A report is queued on it.'
    tools = [*TOOLS.live(), *TOOLS.jobs]
    if touches([r.dir for r in tools]) or any(names(r) for r in tools):
        return 'A conversion is running or queued on it.'
    if any((r := Run.load(p.parent, with_log=False)) and r.running_elsewhere() for p in s.glob('reports/**/run.json')):
        return 'Another UI is running a report or conversion on it.'
    return ''


def deletable(s: Path) -> str:
    """Why a folder must not be deleted as a set, or '' if it may: it must be a set, not a symlink, and
    strictly inside the UI's --root."""
    root = STATE['root'].resolve()
    if s.is_symlink():
        return f'{s} is a symlink.'
    if not (s / SET_YAML).is_file():
        return f'{s} is not a calibration set (no {SET_YAML}).'
    if root not in s.resolve().parents:
        return f'{s} is not inside {root}.'
    return set_in_use(s)


def report_paths(s: Path) -> list[Path]:
    """What Delete reports removes: everything in the set's reports/ but KEEP_IN_REPORTS."""
    reports = s / 'reports'
    return sorted(p for p in reports.iterdir() if p.name not in KEEP_IN_REPORTS) if reports.is_dir() else []


def delete_reports(s: Path) -> list[Path]:
    """Delete a set's reports (not its data, conversion log or set QA mark). Returns what was deleted.

    Raises:
        PermissionError: If `deletable()` refuses the set.
    """
    if why := deletable(s):
        raise PermissionError(why)
    paths = report_paths(s)
    for p in paths:
        # Never follow a symlink out of the set: unlink the link itself
        shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    disk_changed(s)
    return paths


@set_cache
def uvx_paths(s: Path) -> list[Path]:
    """The set's UVX files, in its top folder: what Delete UVX removes."""
    return sorted(s.glob('*.uvx'))


def human_size(n: float) -> str:
    """A size in bytes as text: kB, MB, GB or TB (powers of 1000)."""
    for unit in ('B', 'kB', 'MB', 'GB'):
        if n < 1000:
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1000
    return f'{n:.2f} TB'


def file_size(p: Path) -> int | None:
    """Size of a file in bytes, or None if it isn't on disk."""
    try:
        return p.stat().st_size if p.is_file() else None
    except OSError:
        return None


def uvx_deleted(s: Path) -> bool:
    """Whether the set's yaml names UVX files but none are in its folder (Delete UVX, or deleted by hand)."""
    return any(f.get('file') for f in read_set(s).get('filelist') or []) and not uvx_paths(s)


def delete_uvx(s: Path) -> list[Path]:
    """Delete a set's UVX files, keeping its yaml, reports, calibration runs and QA marks. Returns what was deleted.

    Raises:
        PermissionError: If `deletable()` refuses the set.
    """
    from mccs_data_qa.reports.ui import imager

    if why := deletable(s):
        raise PermissionError(why)
    imager.forget(s)  # Close the Imager's open handles on these files
    paths = uvx_paths(s)
    for p in paths:
        p.unlink()  # A symlink is unlinked, not followed
    disk_changed(s)
    return paths


def delete_set(s: Path):
    """Delete a whole set folder: its data, calibration_set.yaml, reports and QA marks.

    Raises:
        PermissionError: If `deletable()` refuses the set.
    """
    from mccs_data_qa.reports.ui import imager

    if why := deletable(s):
        raise PermissionError(why)
    imager.forget(s)
    shutil.rmtree(s)
    disk_changed(s)


def import_cal_run(src: Path, dest: Path):
    """Copy a calibration run of another set into a set, and rebuild the set's comparison page.

    The copy keeps the run's report, log and QA mark; its run.json still names the source set's files.
    """
    from mccs_data_qa.reports.run_stefcal import write_summary

    shutil.copytree(src, dest)
    disk_changed(set_of(dest))
    write_summary(dest.parent)
    disk_changed(set_of(dest))  # Again: reads made while the comparison page was rewritten are stale


def importable_sets(setdir: Path) -> dict[str, list[str]]:
    """Sets next to a set with calibration runs, {set folder: [run names]}, in natural order."""
    from mccs_data_qa.reports.report import station_key

    sets = sorted(
        (p for p in setdir.parent.iterdir() if (p / SET_YAML).exists()), key=lambda p: station_key(p.name)
    )
    return {str(p): names for p in sets if p != setdir and (names := [d.name for d in cal_runs(p)])}


def cal_coming(setdir: Path) -> bool:
    """Whether the set has cal files, or a calibration run going or queued that will write them."""
    return bool(cal_runs(setdir) or cal_runs_coming(setdir))


def warm_index(s: Path | None, dirs: list[Path], caldirs: list[Path], folders: list[Path], shown: Path | None):
    """What the report page's tick() reads from disk, read in a worker thread (see warm()).

    The selected set and the shown run's set are read again, as other processes may be writing to them; the
    other folders' reads are only made if missing (their sets are read again when they change, see disk.py).

    Args:
        s: Selected set. dirs: its cards' run folders. caldirs: calibration runs picked on the cards.
        folders: Folders in the folder list. shown: Run folder shown in the Log and Report tabs.
    """
    refresh_sets(list(dict.fromkeys([s, set_of_file(shown) if shown else None])))
    for p in folders:
        folder_item(p)
    if shown:
        report_mtime(shown)
    if s is None:
        return
    with contextlib.suppress(OSError):  # The set was deleted meanwhile
        for d in [*dirs, *cal_runs(s), *delay_fit_runs(s)]:
            if has_report(d):
                qa_label(d, run_qa(d))
        for d in cal_runs(s):
            unfinished(d)
        for d in caldirs:
            has_cal_files(d)
        read_set(s)
        n_integrations(s)


def warm_sets(root: Path, folders: list[Path]):
    """What the Browse sets page's refresh_rows() reads from disk, read in a worker thread (see warm()).

    Only reads that are missing touch the disk: a set's reads are kept until it changes (see disk.py)."""
    names = folder_names(root)
    for d in folders:
        if d.name in names:
            with contextlib.suppress(OSError):
                set_disk_state(d)


def sets_file(db: Path) -> Path:
    """The sets file in a database folder: calibration_sets.parquet, else the workbook of an older database if that is
    all there is, else where the Parquet will be written."""
    p = db / analyse.SETS
    x = db / 'calibration_sets.xlsx'
    return x if x.exists() and not p.exists() else p


@functools.lru_cache(maxsize=2)
def _read_sets(path: Path, mtime: float) -> tuple[list[dict], dict[int, list[dict]]]:
    """The set rows and their observations from calibration_sets.parquet (or an old workbook), cached per file
    version."""
    import pandas as pd

    if path.suffix == '.parquet':
        sheets = {'Calibration Sets': pd.read_parquet(path),
                  'Set Details': pd.read_parquet(path.with_name(analyse.DETAILS))}
        for t in sheets.values():
            t['Date (UTC)'] = pd.to_datetime(t['Date (UTC)'])  # Dates, not text, as the workbook gave them
        sheets = {k: t.replace('', float('nan')) for k, t in sheets.items()}  # An empty cell is blank, as in the workbook
    else:
        sheets = pd.read_excel(path, sheet_name=['Calibration Sets', 'Set Details'])
    summary = sheets['Calibration Sets'].rename(columns=SET_FIELDS)
    rows = json.loads(summary[[c for c in SET_FIELDS.values() if c in summary]].to_json(orient='records', date_format='iso'))
    det = sheets['Set Details']
    det = det[[c for c in ('Set ID', *DETAIL_COLS) if c in det]]
    details = {
        int(k): json.loads(g.drop(columns='Set ID').to_json(orient='records', date_format='iso'))
        for k, g in det.groupby('Set ID')
    }
    return rows, details


def load_sets(path: Path, root: Path) -> tuple[list[dict], dict[int, list[dict]]]:
    """Set rows for the grid, each with the folder it converts to, and the observations of each set.

    path is sets_file(db). Returns ([], {}) if it doesn't exist yet. Rows are copies, so a page can update them.
    """
    from mccs_data_qa.convert_set import set_folder

    if not path.exists():
        return [], {}
    rows, details = _read_sets(path, path.stat().st_mtime)
    rows = [r | {'folder': set_folder(root, r['set_id'], r['date'], r.get('n_obs') == 1)} for r in rows]
    rows = [r | set_row_state(r, set()) for r in rows]  # After the folder: the state (tags) needs it
    return rows, details


def convert_dir(setdir: Path) -> Path:
    """Folder of a set's convert run (its run.log)."""
    return setdir / 'reports' / 'convert'


def set_row_state(row: dict, existing: set[str]) -> dict:
    """The parts of a set's grid row that change: action, set QA (+ tooltip), reports, tags and converted.

    Args:
        row (dict): Grid row, with 'folder'.
        existing (set): Names of the folders in the convert folder, so sets never converted cost no disk reads.
    """
    d = Path(row['folder']) if 'folder' in row else None
    st = {'action': 'convert', 'qa': '', 'qa_tip': 'Not converted', 'reports': [], 'converted': False}
    if d is None:
        return st
    st['tags'] = set_tags(d.name)  # Unconverted sets can be tagged too
    conv = convert_dir(d)
    r = TOOLS.runs.get(conv)
    if pos := TOOLS.position(conv):
        st['action'] = f'queued {pos}'
    elif r is not None and r.live:
        st['action'] = 'running'
    elif row.get('on_disk') == 0:  # Nothing left to convert from; None (not checked yet) keeps the button
        st['action'] = 'missing'
    if d.name not in existing:
        return st
    disk = set_disk_state(d)
    # mccs-convert-set exits 1 if any EB failed, but still writes the yaml: offer a retry either way
    rc = r.returncode if r is not None else disk['rc']
    if st['action'] == 'convert' and rc not in (0, None):
        st['action'] = 'failed'
    if disk['converted']:
        if st['action'] == 'convert':
            st['action'] = 'reconvert'
        st |= {k: disk[k] for k in ('qa', 'qa_tip', 'reports')} | {'converted': True}
    return st


@set_cache
def set_disk_state(d: Path) -> dict:
    """The parts of a set folder's grid row read from disk: its convert run's return code, whether it is
    converted, and if so its set QA mark (+ tooltip) and reports. Don't change it: it is cached."""
    st = {'rc': read_json(convert_dir(d) / 'run.json').get('returncode'), 'converted': (d / SET_YAML).exists()}
    if st['converted']:
        mark = read_json(set_qa_path(d))
        tip = ', '.join(x for x in (by_line(mark), mark.get('note')) if x)
        st |= {
            'qa': mark.get('status') or 'unreviewed',
            'qa_tip': tip or 'Nobody has reviewed it yet: click to open the set and mark it',
            'reports': [n for n in SCRIPTS if report_ran(d, n)],
        }
    return st


@disk_cache
def folder_names(d: Path) -> frozenset[str]:
    """Names in a folder, or none if it isn't one."""
    return frozenset(p.name for p in d.iterdir()) if d.is_dir() else frozenset()


@set_cache
def folder_item(p: Path) -> tuple[str, tuple[str, ...]] | None:
    """(set QA mark, reports run) of a folder in the folder list, or None if it isn't a set."""
    if not (p / SET_YAML).exists():
        return None
    return set_qa(p), tuple(n for n in SCRIPTS if report_ran(p, n))


def folder_set_row(p: Path) -> dict:
    """Folder table row of a converted set, from its folder and calibration_set.yaml."""
    meta = read_set(p)
    details = meta.get('set_details') or []
    days = {d.get('Day/Night (AWST)') for d in details} - {None}  # As is_daytime(), without re-reading the yaml
    set_id = meta.get('set_id')
    st = set_row_state({'folder': str(p)}, {p.name})
    # The first observation's start, as the sets grid's AWST column; ISO strings sort as times
    awst = min((str(d['Perth Local Time (AWST)']) for d in details if d.get('Perth Local Time (AWST)')), default=None)
    steps = [d['n_timesteps'] for d in details if isinstance(d.get('n_timesteps'), int)]
    return {
        'name': p.name,
        'folder': str(p),
        **{k: st[k] for k in ('qa', 'qa_tip', 'reports', 'tags')},
        'lst': set_id % 1000 / 10 if isinstance(set_id, int) else None,  # Set ID = yyyymmdd * 1000 + LST in 0.1 hr
        'awst': awst,
        'day': ('Day' if 'Day' in days else 'Night') if days else '',
        'n_obs': len(details),
        'n_timesteps': max(steps, default=None),  # The most, if the observations differ, as in the sets grid
    }


def tool_label(r: Run) -> str:
    """'Convert set614_2025-03-01' or 'Update database'."""
    if r.script == SPIDER:
        return 'Update file availability' if '--no-spider' in r.argv else 'Update database'
    return f'Convert {r.dir.parent.parent.name}'
