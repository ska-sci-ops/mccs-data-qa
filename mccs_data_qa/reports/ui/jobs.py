"""jobs: Run scripts as subprocesses from a UI, up to max_jobs at a time per queue, streaming their output.

A Job waits in a JobQueue; when the queue starts it, it becomes a Run, which streams the script's output into
memory (the last LOG_TAIL lines) and `<run folder>/run.log`, and records its outcome in `run.json` and, once it
finishes, as a line of the HISTORY file.

The jobs running or queued are saved in this UI's own file in QUEUE_DIR whenever they change, so that after a
restart, or a crash, the UI can offer to resume them.

Several UIs can share one folder of sets. A run's run.json names the machine and process running it, so the other
UIs show it as 'running elsewhere' and keep out of its folder. On the same machine they check the process; on
another machine they check that its run.json was touched in the last STALE s (the UI running it touches it every
HEARTBEAT s).

Usage, to add the runs from before the history file existed (once; runs already in it are skipped):
    python -m mccs_data_qa.reports.ui.jobs --backfill ROOT
"""

import asyncio
import codecs
import contextlib
import getpass
import itertools
import json
import os
import re
import shlex
import signal
import socket
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path

import psutil
from loguru import logger
from nicegui import background_tasks

from mccs_data_qa.reports.ui.disk import disk_cache, write_json

ANSI = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
LOG_TAIL = 3000  # Lines of a run's log kept and shown; the whole log is in its run.log
PACKAGE = 'mccs_data_qa.reports'  # Where a script given by its bare name lives
HISTORY_NAME = '.job_history.jsonl'  # Name of the history file, in the folder of calibration sets
HISTORY: Path | None = None  # Every finished run, a JSON line each; set by the UI. None: not recorded
QUEUE_DIR = '.ui-queues'  # Next to HISTORY: each UI's jobs running or queued, saved on every change
INTERRUPTED_NAME = '.interrupted_jobs.json'  # Next to HISTORY, from before each UI had its own file: moved into it
INTERRUPTED: list[dict] = []  # Saved jobs the UI found at startup, not resumed or dismissed yet: {'queue', 'job', 'running'}
HOST = socket.gethostname()
UI_ID = f'{getpass.getuser()}-{HOST}'  # Name of this UI's file in QUEUE_DIR; the UI adds its port
RUNNING_ELSEWHERE = 'running elsewhere'  # Status of a run another UI on the root started, or a stopped UI left going
HEARTBEAT = 30  # s between touches of a live run's run.json, so UIs on other machines can tell it is still going
STALE = 180  # s after its last touch that a run on another machine counts as stopped (network folders cache mtimes)


def code_version() -> tuple[str, str]:
    """(mccs-data-qa's installed version, e.g. '0.9.0'; its git checkout as 'branch @ commit[ + local changes]', or
    '' if it isn't one), recorded with each run so stale reports can be told apart (see report_state.py)."""
    import importlib.metadata
    import subprocess

    try:
        version = importlib.metadata.version('mccs-data-qa')
    except importlib.metadata.PackageNotFoundError:
        version = ''
    repo = Path(__file__).parents[3]

    def git(*args) -> str:
        return subprocess.run(['git', '-C', str(repo), *args], check=False, capture_output=True, text=True,
                              timeout=5).stdout.strip()

    try:
        commit = git('rev-parse', '--short', 'HEAD') if (repo / '.git').exists() else ''
        dirty = ' + local changes' if commit and git('status', '--porcelain', '--untracked-files=no') else ''
        source = f'{git("rev-parse", "--abbrev-ref", "HEAD")} @ {commit}{dirty}' if commit else ''
    except (OSError, subprocess.SubprocessError):
        source = ''
    return version, source


VERSION, SOURCE = code_version()  # Of this UI: what its runs are made with
_stopping = False  # The UI is shutting down, so the runs it kills are interrupted, not failed
_saved: list = [None]  # The jobs as last saved in this UI's file


def ago(t: float) -> str:
    """Time since t, e.g. '5 min ago'."""
    m = (time.time() - t) / 60
    if m < 1:
        return 'just now'
    if m < 60:
        return f'{m:.0f} min ago'
    return f'{m / 60:.0f} h ago' if m < 48 * 60 else f'{m / 1440:.0f} d ago'


def gib(n: int) -> str:
    """Bytes as GiB, e.g. '12.3 GiB'."""
    return f'{n / 2**30:.1f} GiB'


def is_path(script: str) -> bool:
    """Whether a script is a .py file (a custom task's), run as `python FILE`, not `python -m MODULE`."""
    return script.endswith('.py')


def module_of(script: str) -> str:
    """Module run with `python -m`: a report script's bare name, or a dotted module. A .py path is returned as it
    is, and keys PARSERS like a module."""
    return script if '.' in script else f'{PACKAGE}.{script}'


def script_argv(script: str) -> list[str]:
    """What follows `python` to run a script: `FILE` for a .py path, else `-m MODULE`."""
    return [script] if is_path(script) else ['-m', module_of(script)]


NEEDS_REVIEW = 3  # db_sync.NEEDS_REVIEW


@dataclass
class Run:
    """A script run, live or loaded from its run folder."""

    dir: Path
    script: str
    argv: list[str]
    started: float
    live: bool = False
    lines: deque = field(default_factory=lambda: deque(maxlen=LOG_TAIL))  # The last LOG_TAIL lines
    n_lines: int = 0  # Lines ever added, so a viewer knows which are new once old ones drop off
    progress: str = ''
    returncode: int | None = None
    cancelled: bool = False
    finished: float | None = None
    proc: asyncio.subprocess.Process | None = None
    rss: int = 0  # Memory of the script and the processes it started, bytes, while running
    peak_rss: int = 0
    job: dict | None = None  # job_spec() of the job it was started from, to resume it
    by: str = ''  # Initials of whoever queued it
    host: str = ''  # Machine, process ID and process start time of the script, so other UIs can tell it is going
    pid: int = 0
    pid_started: float = 0.0
    version: str = ''  # mccs-data-qa version it ran with ('' if recorded before versions were)
    source: str = ''  # Its git checkout, see code_version()

    @property
    def status(self) -> str:
        """One of running, running elsewhere, done, failed (code), cancelled, interrupted."""
        if self.returncode is None:
            if self.live:
                return 'running'
            return RUNNING_ELSEWHERE if self.running_elsewhere() else 'interrupted'
        if self.cancelled:
            return 'cancelled'
        if self.returncode == NEEDS_REVIEW and self.script == 'mccs_data_qa.cli':
            return 'needs review'  # A database update that stopped on conflicts with acacia
        return 'done' if self.returncode == 0 else f'failed ({self.returncode})'

    def running_elsewhere(self) -> bool:
        """Whether this run, though not live in this UI, is still going: started by another UI on the root, or left
        going by a UI that stopped. On this machine its process is checked; on another, its run.json's last touch."""
        if self.live or self.returncode is not None or not self.pid:
            return False
        if any(q.runs.get(self.dir, self).live for q in QUEUES):  # A copy of a run this UI started
            return False
        if self.host == HOST:
            try:
                return abs(psutil.Process(self.pid).create_time() - self.pid_started) < 1  # Not a reused PID
            except psutil.Error:
                return False
        try:
            return time.time() - (self.dir / 'run.json').stat().st_mtime < STALE
        except OSError:
            return False

    @property
    def elapsed(self) -> str:
        """Run time so far, or in total once finished, as h:mm:ss; '' if unknown."""
        if not (self.live or self.finished):
            return ''
        return str(timedelta(seconds=int((self.finished or time.time()) - self.started)))

    @property
    def module(self) -> str:
        return module_of(self.script)

    @property
    def command(self) -> str:
        """The command line, for display."""
        return shlex.join(['python', *script_argv(self.script), *self.argv])

    def add(self, line: str):
        """Add a line of output."""
        self.lines.append(line)
        self.n_lines += 1

    def new_lines(self, seen: int) -> list[str]:
        """Lines added since a viewer had seen `seen` of n_lines, at most the LOG_TAIL kept."""
        k = min(self.n_lines - seen, len(self.lines))
        return list(itertools.islice(self.lines, len(self.lines) - k, None)) if k > 0 else []

    def report(self) -> Path | None:
        """The report page, once the script has written it."""
        path = self.dir / 'index.html'
        return path if path.exists() else None

    def meta(self) -> dict:
        """The fields of run.json, and of the run's history record."""
        return {
            'script': self.script,
            'argv': self.argv,
            'started': self.started,
            'returncode': self.returncode,
            'cancelled': self.cancelled,
            'finished': self.finished,
            'peak_rss': self.peak_rss,
            'by': self.by,
            'host': self.host,
            'pid': self.pid,
            'pid_started': self.pid_started,
            'version': self.version,
            'source': self.source,
        }

    def save(self):
        """Write run.json."""
        write_json(self.dir / 'run.json', {**self.meta(), 'job': self.job})

    @classmethod
    def load(cls, path: Path, with_log: bool = True) -> 'Run | None':
        """Load a run from its folder, or None if the UI never ran it or its run.json is unreadable.

        with_log=False skips reading the end of its log, for when only its status is wanted.
        """
        if not (path / 'run.json').exists():
            return None
        try:
            meta = json.loads((path / 'run.json').read_text())
            log = path / 'run.log'
            lines = deque(maxlen=LOG_TAIL)
            if with_log and log.exists():
                with open(log, errors='replace') as f:  # Streamed: a log can be far bigger than its tail
                    lines.extend(line.rstrip('\n') for line in f)
            return cls(
                path,
                meta['script'],
                meta['argv'],
                meta['started'],
                lines=lines,
                n_lines=len(lines),
                returncode=meta['returncode'],
                cancelled=meta.get('cancelled', False),
                finished=meta.get('finished'),
                peak_rss=meta.get('peak_rss', 0),
                job=meta.get('job'),
                by=meta.get('by', ''),
                host=meta.get('host', ''),
                pid=meta.get('pid', 0),
                pid_started=meta.get('pid_started', 0.0),
                version=meta.get('version', ''),
                source=meta.get('source', ''),
            )
        except (OSError, ValueError, KeyError) as err:
            logger.warning(f'Cannot read {path / "run.json"}: {err!r}')
            return None


@dataclass
class Job:
    """A script waiting in a queue, with its arguments as they were when queued."""

    dir: Path  # Run folder
    script: str  # Bare report script name, a dotted module, or a .py path (a custom task)
    argv: list[str]  # Options, as shown in the queue
    queued: float = field(default_factory=time.time)
    priority: bool = False  # Queued ahead of the jobs without priority
    by: str = ''  # Initials of whoever queued it

    def command_argv(self) -> list[str]:
        """The arguments the script runs with."""
        return self.argv


def job_spec(job: Job) -> dict:
    """A job's fields as JSON values (paths as strings), from which the UI can queue it again."""
    return json.loads(json.dumps(asdict(job), default=str))


QUEUES: list['JobQueue'] = []  # Every queue, so stop_all() reaches their runs


class JobQueue:
    """Jobs waiting to run, started up to max_jobs at a time, and the runs started since the UI started, by run folder.

    Args:
        name: Key of the queue's settings, e.g. its max_jobs in the UI's storage.
        ready: Whether a job can start now, besides a free slot. (default: always)
        blocked: Why a job can't start alongside the live runs, or ''. (default: never blocked)
        on_finished: Called with each run that finishes, before the next job starts. Errors are logged.
    """

    def __init__(
        self,
        name: str,
        ready: Callable[[Job], bool] = lambda job: True,
        blocked: Callable[[Job], str] = lambda job: '',
        on_finished: Callable[[Run], None] | None = None,
    ):
        self.name = name
        self.max_jobs = 1  # Runs live at once, besides those started with run_now()
        self.jobs: list[Job] = []  # Not started yet; in memory, so lost if the UI restarts
        self.runs: dict[Path, Run] = {}
        self.ready, self.blocked, self.on_finished = ready, blocked, on_finished
        QUEUES.append(self)

    def live(self) -> list[Run]:
        return [r for r in self.runs.values() if r.live]

    def running(self) -> Run | None:
        """A run in progress, if any."""
        return next((r for r in self.runs.values() if r.live), None)

    def latest(self) -> Run | None:
        """The most recently started run, preferring one still running."""
        return max(self.runs.values(), key=lambda r: (r.live, r.started), default=None)

    def position(self, d: Path) -> int | None:
        """1-based queue position of the job with this run folder, or None if it is not queued."""
        return next((i + 1 for i, j in enumerate(self.jobs) if j.dir == d), None)

    def job(self, d: Path) -> Job | None:
        """The queued job with this run folder, if any."""
        return next((j for j in self.jobs if j.dir == d), None)

    def add(self, job: Job) -> Run | None:
        """Queue a job, then start whatever can start. Returns its run if it started straight away.

        A job with priority goes ahead of those without, behind any with priority already queued.
        """
        if job.priority:
            self.jobs.insert(next((i for i, j in enumerate(self.jobs) if not j.priority), len(self.jobs)), job)
        else:
            self.jobs.append(job)
        self.start()
        r = self.runs.get(job.dir)
        return r if r and r.live else None

    def can_start(self, job: Job) -> bool:
        """Whether the queue would start a job now: a slot is free, it is ready, and it clashes with no live run."""
        return len(self.live()) < self.max_jobs and self.ready(job) and not self.blocked(job)

    def start(self):
        """Start queued jobs, first first, while there are free slots and jobs that can start; then save the jobs."""
        if _stopping:  # The jobs stay queued: stop_all() saves them
            return
        while job := next((j for j in self.jobs if self.can_start(j)), None):
            self.jobs.remove(job)
            self._start(job)
        save_queues()

    def run_now(self, job: Job):
        """Start a queued job straight away, even with no free slot; the queue then waits for one."""
        if job in self.jobs and not self.blocked(job):
            self.jobs.remove(job)
            self._start(job)
            save_queues()

    def move(self, job: Job, step: int):
        """Move a queued job up (-1) or down (+1); nothing if it has left the queue."""
        if job in self.jobs:
            i = self.jobs.index(job)
            self.jobs.insert(min(max(i + step, 0), len(self.jobs) - 1), self.jobs.pop(i))
        self.start()

    def remove(self, job: Job):
        """Take a job out of the queue, if it is still there."""
        if job in self.jobs:
            self.jobs.remove(job)
        self.start()

    def clear(self):
        self.jobs.clear()
        save_queues()

    def _start(self, job: Job) -> Run:
        """Start a job's script, in its run folder."""
        r = Run(job.dir, job.script, job.command_argv(), time.time(), live=True, job=job_spec(job), by=job.by, host=HOST,
                version=VERSION, source=SOURCE)
        r.dir.mkdir(parents=True, exist_ok=True)
        r.save()
        self.runs[r.dir] = r
        background_tasks.create(execute(r, self.on_finished, self.start))
        return r


async def _pump(r: Run, stream: asyncio.StreamReader, log):
    """Copy a subprocess's output into the run's lines and log file, splitting tqdm redraws from lines."""
    buf = ''
    # Incremental, so a multibyte character split across reads (e.g. a tqdm bar) decodes whole
    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
    while chunk := await stream.read(4096):
        buf += decoder.decode(chunk)
        *done, buf = buf.split('\n')
        for line in done:
            line = ANSI.sub('', line).rsplit('\r', 1)[-1]
            r.add(line)
            log.write(line + '\n')
        log.flush()
        r.progress = ANSI.sub('', buf).rsplit('\r', 1)[-1] if '\r' in buf else ''
    if buf := buf + decoder.decode(b'', final=True):
        line = ANSI.sub('', buf).rsplit('\r', 1)[-1]
        r.add(line)
        log.write(line + '\n')
    r.progress = ''


def tree_rss(pid: int) -> int:
    """Resident memory of a process and all its descendants (e.g. loky workers), bytes; 0 if it has gone.

    Pages shared between processes count once per process, so this overstates a little.
    """
    try:
        root = psutil.Process(pid)
        procs = [root, *root.children(recursive=True)]
    except psutil.Error:
        return 0
    total = 0
    for proc in procs:
        with contextlib.suppress(psutil.Error):  # Exited since listed
            total += proc.memory_info().rss
    return total


@disk_cache  # Shared by every tab's Queue menu
def memory_use() -> tuple[int, int]:
    """(used, limit) memory in bytes: of this container if it has a cgroup v2 limit (as in JupyterHub, where
    the machine's figures are the host's), else of the machine."""
    # Cgroup v2 only; v1 (memory/memory.limit_in_bytes) falls back to the machine's figures
    cg = Path('/sys/fs/cgroup')
    try:
        limit = (cg / 'memory.max').read_text().strip()
        if limit != 'max':
            stat = dict(line.split() for line in (cg / 'memory.stat').read_text().splitlines())
            # The working set, as kubectl top reports: page cache that can be dropped doesn't count
            return int((cg / 'memory.current').read_text()) - int(stat.get('inactive_file', 0)), int(limit)
    except (OSError, ValueError):
        pass
    vm = psutil.virtual_memory()
    return vm.total - vm.available, vm.total


async def _sample_memory(r: Run, every: float = 2):
    """Track a run's memory, and its peak, and touch its run.json every HEARTBEAT s, until cancelled."""
    beat = time.monotonic()
    while True:
        r.rss = tree_rss(r.proc.pid)
        r.peak_rss = max(r.peak_rss, r.rss)
        if time.monotonic() - beat > HEARTBEAT:
            beat = time.monotonic()
            with contextlib.suppress(OSError):
                os.utime(r.dir / 'run.json')
        await asyncio.sleep(every)


async def execute(r: Run, on_finished: Callable[[Run], None] | None, then: Callable[[], None]):
    """Run a script, streaming its output into the run, then call on_finished(r) and then() (start the next job)."""
    env = {**os.environ, 'MPLBACKEND': 'Agg', 'PYTHONUNBUFFERED': '1'}
    cmd = [sys.executable, *script_argv(r.script), *r.argv]
    shutdown = False
    sampler = None
    try:
        with open(r.dir / 'run.log', 'w') as log:
            # Own session, so cancel also reaches the dask/loky workers the script starts
            r.proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=r.dir,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
            r.pid = r.proc.pid
            with contextlib.suppress(psutil.Error):
                r.pid_started = psutil.Process(r.pid).create_time()
            r.save()  # With the process, so the other UIs on the root see it is going
            sampler = asyncio.create_task(_sample_memory(r))
            await _pump(r, r.proc.stdout, log)
            code = await r.proc.wait()
            r.returncode = None if _stopping else code
    except asyncio.CancelledError:
        # The UI is shutting down: start nothing else
        shutdown = True
        raise
    finally:
        if sampler:
            sampler.cancel()
        if r.returncode is None:
            _kill_group(r, signal.SIGKILL)
        r.rss = 0
        r.finished = time.time()
        r.live = False
        r.save()
        record(r)
        if not shutdown:
            if on_finished:
                try:
                    on_finished(r)
                except Exception:
                    logger.exception(f'After {r.dir}')
            then()


def _kill_group(r: Run, sig: int):
    """Signal a run's process group, if it started."""
    if r.proc is None:
        return
    try:
        os.killpg(r.proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


async def cancel_run(r: Run):
    """Stop a run and everything it started; nothing if it has already finished."""
    if not r.live or r.proc is None:
        return
    r.cancelled = True
    _kill_group(r, signal.SIGTERM)
    try:
        await asyncio.wait_for(r.proc.wait(), 5)
    except asyncio.TimeoutError:
        pass
    _kill_group(r, signal.SIGKILL)


def record(r: Run, path: Path | None = None):
    """Append a finished run to the history file (HISTORY by default). A failed write is logged, not raised."""
    path = path or HISTORY
    if path is None:
        return
    try:
        with open(path, 'a') as f:
            f.write(json.dumps({'dir': str(r.dir), **r.meta()}) + '\n')
    except OSError as err:
        logger.warning(f'Cannot record {r.dir} in {path}: {err!r}')


def read_history(path: Path) -> list[dict]:
    """The runs in a history file, newest first; [] if it doesn't exist. Unreadable lines are skipped."""
    if not path.exists():
        return []
    out = []
    with open(path, errors='replace') as f:
        for line in f:
            with contextlib.suppress(ValueError):
                rec = json.loads(line)
                if isinstance(rec, dict) and {'dir', 'script', 'started'} <= rec.keys():
                    out.append(rec)
    return sorted(out, key=lambda rec: rec.get('finished') or rec['started'], reverse=True)


def history_run(rec: dict) -> Run:
    """A history record as a (finished) Run, without its log."""
    return Run(
        Path(rec['dir']), rec['script'], rec.get('argv', []), rec['started'],
        returncode=rec.get('returncode'), cancelled=rec.get('cancelled', False),
        finished=rec.get('finished'), peak_rss=rec.get('peak_rss', 0), by=rec.get('by', ''),
    )


def backfill(root: Path, path: Path) -> int:
    """Add the runs in root's sets (and its database update) to a history file, skipping those already in it.

    Only the last run of each folder is on disk: a re-run overwrites run.json. Returns the number added.
    """
    seen = {(rec['dir'], rec['started']) for rec in read_history(path)}
    found = [*root.glob('*/reports/**/run.json'), root / '.update_db' / 'run.json']
    runs = [r for p in found if p.exists() and (r := Run.load(p.parent, with_log=False))]
    new = sorted((r for r in runs if (str(r.dir), r.started) not in seen), key=lambda r: r.finished or r.started)
    for r in new:
        record(r, path)
    return len(new)


def interrupted_path() -> Path | None:
    """This UI's file of the jobs to offer to resume when it starts again, in QUEUE_DIR next to HISTORY; None if
    HISTORY is not set."""
    return HISTORY.parent / QUEUE_DIR / f'{UI_ID}.json' if HISTORY else None


def queue_entries() -> list[dict]:
    """The jobs to offer to resume if the UI stopped now: those found at startup and not resumed or dismissed yet,
    then those running, then those queued."""
    return [
        *INTERRUPTED,
        *({'queue': q.name, 'job': r.job, 'running': True} for q in QUEUES for r in q.live() if r.job),
        *({'queue': q.name, 'job': job_spec(j), 'running': False} for q in QUEUES for j in q.jobs),
    ]


def save_queues():
    """Save queue_entries() in this UI's file if they changed, so not even a crash loses a queued job; with none, the
    file is deleted. A failed write is logged, not raised."""
    path = interrupted_path()
    entries = queue_entries()
    if _stopping or path is None or entries == _saved[0]:
        return
    try:
        if entries:
            write_json(path, entries)
        else:
            path.unlink(missing_ok=True)
        _saved[0] = entries
    except OSError as err:
        logger.warning(f'Cannot save the queued jobs in {path}: {err!r}')


def load_interrupted():
    """Read the jobs saved when the UI last stopped into INTERRUPTED, at startup. An unreadable file is logged."""
    path = interrupted_path()
    if path is None:
        return
    legacy = HISTORY.with_name(INTERRUPTED_NAME)
    if legacy.exists() and not path.exists():
        with contextlib.suppress(OSError):  # FileNotFoundError: another UI on the root took it first
            path.parent.mkdir(exist_ok=True)
            os.replace(legacy, path)
    if not path.exists():
        return
    try:
        INTERRUPTED[:] = json.loads(path.read_text())
    except (OSError, ValueError) as err:
        logger.warning(f'Cannot read {path}: {err!r}')


def clear_interrupted():
    """Forget the jobs found at startup, once resumed or dismissed."""
    INTERRUPTED.clear()
    save_queues()


def stop_all():
    """Kill every live run, as the UI shuts down, saving the jobs running or queued (and those interrupted
    before, not yet resumed or dismissed) for the UI to offer to resume when it starts again."""
    global _stopping
    jobs = queue_entries()
    _stopping = True
    if (path := interrupted_path()) and jobs:
        try:
            write_json(path, jobs)
        except OSError as err:
            logger.warning(f'Cannot save the interrupted jobs in {path}: {err!r}')
    for q in QUEUES:
        for r in q.live():
            _kill_group(r, signal.SIGKILL)


if __name__ == '__main__':
    import argparse

    cli = argparse.ArgumentParser(description='Add the runs from before the job history existed to it.')
    cli.add_argument('--backfill', type=Path, required=True, metavar='ROOT', help='Folder that holds the '
                                                                                  'calibration sets (--root)')
    root = cli.parse_args().backfill.expanduser().resolve()
    path = root / HISTORY_NAME
    n = backfill(root, path)
    print(f'Added {n} run{"s" * (n != 1)} to {path}')
