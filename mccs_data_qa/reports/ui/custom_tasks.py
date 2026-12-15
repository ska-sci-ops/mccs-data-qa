"""custom_tasks: Extra report tasks for the report UI, declared in a YAML tasks file.

    mccs-report-ui --tasks ui-tasks.yaml      # or MCCS_REPORT_UI_TASKS=ui-tasks.yaml (several: separated by ':')

Each task becomes a card on every calibration set, beside the built-in reports, and runs the same way: from the
reports queue, with its Options form built from the script's argparse parser, a log, a Report tab, Batch, and the job
history. The set fills in --datadir, --eb and --outdir (`<set>/reports/<name>/`), and the calibration run picked on
the card, if the task picks one, as --caldir. The file:

    tasks:
      - name: rfi_scan                      # Card key and report folder; lower case, digits and _
        script: ../analysis/rfi/rfi_scan.py # A .py file (relative to this file) or a dotted module
        icon: sensors                       # Material icon name (https://fonts.google.com/icons)
        title: RFI scan
        desc: Flags RFI channels in every station's autocorrelations.
        picks: ''                           # '' none, 'optional' or 'one' calibration run, passed as --caldir
        priority: false                     # Queued ahead of the other reports, like quicklook
        day_only: false                     # Only on sets with the Sun up
        two_integrations: false             # Only on sets with two integrations per channel

The script needs `build_parser()` (with --datadir, --eb and --outdir, e.g. from `report.input_parser()`) and to write
`<outdir>/index.html`; see docs/custom_tasks.md. A bad entry is logged and skipped, so it can't stop the UI.
"""

import importlib.util
import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from loguru import logger

from mccs_data_qa.reports.ui import calsets

ENV = 'MCCS_REPORT_UI_TASKS'  # Tasks files, separated by os.pathsep, when --tasks isn't given
NAME = re.compile(r'[a-z][a-z0-9_]*')
PICKS = {'': None, 'optional': 'OPTIONAL_CAL', 'one': 'NEEDS_CAL'}  # picks: calsets list the task joins
FLAGS = {'priority': 'PRIORITY', 'day_only': 'DAY_ONLY', 'two_integrations': 'TWO_INTEGRATIONS'}  # flag: list
FIELDS = {'name', 'script', 'icon', 'title', 'desc', 'picks', *FLAGS}
CUSTOM: dict[str, 'CustomTask'] = {}  # Registered tasks, by name


@dataclass(frozen=True)
class CustomTask:
    """A task from a tasks file. `script` is an absolute .py path or a dotted module."""

    name: str
    script: str
    icon: str
    title: str
    desc: str
    picks: str = ''
    priority: bool = False
    day_only: bool = False
    two_integrations: bool = False
    source: Path | None = None  # Tasks file it came from


def reserved() -> set[str]:
    """Names a custom task can't take: the built-in reports and the other folders in a set's reports/."""
    return {*calsets.SCRIPTS, *calsets.KEEP_IN_REPORTS, 'calibration'} - set(CUSTOM)


def _script(value, base: Path) -> str:
    """A task's script as run: a .py path resolved against base (the tasks file's folder), or a module that exists."""
    if not isinstance(value, str) or not value:
        raise ValueError('script must be a .py path or a dotted module')
    if value.endswith('.py'):
        p = (base / value).expanduser().resolve()
        if not p.is_file():
            raise ValueError(f'script {p} does not exist')
        return str(p)
    if '.' not in value:  # A bare name would be looked up among the built-in report scripts
        raise ValueError(f'script {value!r}: give a .py path or a dotted module, e.g. mypkg.my_task')
    try:
        found = importlib.util.find_spec(value) is not None
    except (ImportError, ValueError):  # A missing parent package
        found = False
    if not found:
        raise ValueError(f'module {value} was not found')
    return value


def parse_task(entry, base: Path, source: Path | None = None) -> CustomTask:
    """A CustomTask from one entry of a tasks file, or ValueError saying what is wrong with it."""
    if not isinstance(entry, dict):
        # One error type, logged and skipped
        raise ValueError('the entry is not a mapping of name, script, icon, title, desc')  # noqa: TRY004
    if unknown := set(entry) - FIELDS:
        raise ValueError(f'the entry has unknown keys {", ".join(sorted(unknown))}')
    name = entry.get('name')
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError(f'name {name!r}: use lower case letters, digits and _, starting with a letter')
    if name in reserved():
        raise ValueError(f'name {name!r} is taken by a built-in report or folder')
    for key in ('icon', 'title', 'desc'):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            raise ValueError(f'{name}: {key} is required')
    picks = entry.get('picks') or ''
    if picks not in PICKS:
        raise ValueError(f'{name}: picks must be one of {", ".join(map(repr, PICKS))}')
    flags = {k: entry.get(k, False) for k in FLAGS}
    if bad := [k for k, v in flags.items() if not isinstance(v, bool)]:
        raise ValueError(f'{name}: {", ".join(bad)} must be true or false')
    return CustomTask(
        name, _script(entry.get('script'), base), entry['icon'].strip(), entry['title'].strip(),
        entry['desc'].strip(), picks, **flags, source=source,
    )


def load_tasks(path: Path) -> list[CustomTask]:
    """The valid tasks of a tasks file, in file order. Bad entries, and a file that can't be read, are logged."""
    path = Path(path).expanduser().resolve()
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as err:
        logger.error(f'Cannot read the tasks file {path}: {err}')
        return []
    entries = data.get('tasks') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        logger.error(f'{path}: the file needs a top-level "tasks:" list')
        return []
    tasks, seen = [], set()
    for i, entry in enumerate(entries, 1):
        try:
            t = parse_task(entry, path.parent, path)
            if t.name in seen:
                raise ValueError(f'name {t.name!r} appears twice')
        except ValueError as err:
            logger.warning(f'{path}: task {i} skipped: {err}')
            continue
        seen.add(t.name)
        tasks.append(t)
    return tasks


def register(tasks: list[CustomTask]) -> list[str]:
    """Add tasks to the report UI: SCRIPTS and INFO, and the lists for their picks and flags. Call before the UI
    starts, so that the pages and preload_parsers() see them. Returns the names added; a clash is logged."""
    added = []
    for t in tasks:
        if t.name in calsets.SCRIPTS:
            logger.warning(f'Custom task {t.name!r} ({t.source}) skipped: the name is already a task')
            continue
        calsets.SCRIPTS[t.name] = t.script
        calsets.INFO[t.name] = (t.icon, t.title, t.desc)
        joins = [PICKS[t.picks]] + [lst for flag, lst in FLAGS.items() if getattr(t, flag)]
        for lst in filter(None, joins):
            getattr(calsets, lst).append(t.name)  # In place: report_ui imported these lists by name
        CUSTOM[t.name] = t
        added.append(t.name)
        logger.info(f'Custom task {t.name}: {t.script}')
    return added


def unregister(names=None):
    """Take custom tasks (all by default) out of the report UI again, e.g. after a test."""
    for name in list(CUSTOM if names is None else names):
        if CUSTOM.pop(name, None) is None:
            continue
        calsets.SCRIPTS.pop(name, None)
        calsets.INFO.pop(name, None)
        for lst in filter(None, [*PICKS.values(), *FLAGS.values()]):
            with_name = getattr(calsets, lst)
            while name in with_name:
                with_name.remove(name)


def tasks_files(given: list[Path] | None) -> list[Path]:
    """Tasks files from --tasks, or else from $MCCS_REPORT_UI_TASKS."""
    if given:
        return list(given)
    return [Path(p) for p in os.environ.get(ENV, '').split(os.pathsep) if p]


def load_and_register(paths: list[Path]) -> list[str]:
    """Register the tasks of every tasks file; returns the names added."""
    return [name for p in paths for name in register(load_tasks(p))]
