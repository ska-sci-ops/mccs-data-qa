"""report_ui.py: Web UI for running the report scripts on calibration sets.

Browse to a folder of calibration sets (subfolders holding `calibration_set.yaml` and one UVX sweep per
station), pick a set to see its yaml, and run reports on it (see calsets.py for where they go and what they need).
Delay fit and sensitivity read the runs picked on their cards (Delay fit also has Fit new and Refit all); Delay
comparison plots every delay fit. Reports wait in a queue shared across sets, managed from the Queue button in the
header, which also sets how many run at once. Quicklooks go to the front of the queue.
Every finished job is listed on the History page (`jobs/`, job_history.py), which also shows the logs of
conversions and database updates. Each page's header links to the others.

The Browse sets page (`sets/`, calibration_browser.py) lists every set in `<db>/calibration_sets.parquet`,
converts sets and updates the database.

The report page is a report_page.ReportPage, built from ui_kit's components; the styles are in ui_kit.css and
report_ui.css, and the sets grids' cell renderers in report_ui.js.

Usage:
    mccs-report-ui [--root DIR] [--db db] [--daq-dir DIR] [--tasks FILE] [--port 8080] # then open http://127.0.0.1:8080

--tasks adds custom report tasks, each a card on every set, from a YAML file (custom_tasks.py, docs/custom_tasks.md).

In JupyterHub (needs jupyter-server-proxy), open <hub>/user/<name>/proxy/8080/ instead.
"""

import argparse
import os
import shlex
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse
from loguru import logger
from nicegui import app, run, ui

from mccs_data_qa.reports.ui import calsets, custom_tasks
from mccs_data_qa.reports.ui.argparse_form import (
    load_parser,
)
from mccs_data_qa.reports.ui.calsets import (
    CALIBRATION,
    CHOICE_LABELS,
    DEFAULT_ROOT,
    DELAY_CAL,
    FIT_ALL,
    FIT_NEW,
    FITS_CAL,
    INDENTED,
    INFO,
    NEEDS_CAL,
    ONLY_WHEN,
    OPTIONAL_CAL,
    QA_ICON,
    REPORTS,
    SCRIPTS,
    SET_QA,
    SET_YAML,
    STATE,
    nav,
    TOOLS,
    all_tags,
    by_line,
    cal_in_use,
    cal_ready,
    cal_runs,
    cal_runs_coming,
    delay_fit_runs,
    deletable,
    delete_cal_run,
    delete_reports,
    delete_set,
    delete_uvx,
    file_size,
    human_size,
    folder_item,
    import_cal_run,
    importable_sets,
    n_integrations,
    qa_choices,
    qa_label,
    read_set,
    report_dir,
    report_paths,
    run_label,
    run_name,
    run_qa,
    save_set_qa,
    save_set_tags,
    save_station_qa,
    set_of,
    set_qa_path,
    set_stations,
    set_tags,
    station_marks,
    tool_label,
    uvx_paths,
)
from mccs_data_qa.compress_reports import EXCLUDE_EXT
from mccs_data_qa.reports.ui import disk
from mccs_data_qa.reports.ui.disk import read_json
from mccs_data_qa.reports.ui import jobs
from mccs_data_qa.reports.ui.jobs import QUEUES, Job, Run, ago, module_of, stop_all
from mccs_data_qa.reports.ui.imager_dialog import imager_dialog
from mccs_data_qa.reports.ui.notebook_dialog import compare_dialog, notebook_dialog
from mccs_data_qa.reports.ui.report_page import ItemState, ReportPage, RunButton, Task
from mccs_data_qa.reports.ui.ui_kit import (
    STATUS_COLOR,
    QueueView,
    about_dialog,
    confirm,
    download_zip,
    in_page,
    load_max_jobs,
    mark_color,
    mark_row,
    nav_button,
    nav_menu,
    queue_menu,
    reviewer_chip,
    search_table,
    tag_select,
    theme,
)

HERE = Path(__file__).parent
TITLE = 'MCCS Data QA'


def _patch_file_response():
    """Stop a download the browser cancels early from logging "RuntimeError: No response returned."

    uvicorn says it speaks ASGI spec 2.3, so Starlette's FileResponse (behind every file route and NiceGUI's static
    files) watches for a client disconnect while it sends; one that comes before the first byte makes it return
    having sent nothing, which each of NiceGUI's BaseHTTPMiddlewares then raises as an error (Starlette 1.10).
    Under spec 2.4 it just sends the file, and uvicorn drops what is sent after a disconnect.
    """
    if getattr(FileResponse, '_mccs_patched', False):
        return
    call = FileResponse.__call__

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            scope = {**scope, 'asgi': {**scope.get('asgi', {}), 'spec_version': '2.4'}}
        await call(self, scope, receive, send)

    FileResponse.__call__ = __call__
    FileResponse._mccs_patched = True


_patch_file_response()


def report_theme():
    """ui_kit's theme with report_ui.css, and report_ui.js with the QA and report icons its renderers draw."""
    data = {'qaIcon': QA_ICON, 'reports': {n: [INFO[n][0], INFO[n][1]] for n in INFO}}
    theme(css=[HERE / 'report_ui.css'], js=[HERE / 'report_ui.js'], data={'reportUIData': data})


@app.api_route('/files/{path:path}', methods=['GET', 'HEAD'])
def serve_file(path: str):
    """Serve files inside a set's `reports` folder, and nothing else on disk."""
    p = Path('/', path).resolve()
    reports = next((q for q in p.parents if q.name == 'reports'), None)
    if reports is None or not (reports.parent / SET_YAML).exists() or not p.is_file():
        raise HTTPException(404)
    # Reports are rewritten in place on a re-run, so the browser must revalidate
    return FileResponse(p, headers={'Cache-Control': 'no-cache'})


def tidy_item(label: str, icon: str, color: str, on_click, why_not: str, caption: str):
    """One action in the Set tab's Tidy menu: icon, label and what it keeps; disabled with `why_not` as caption."""
    with ui.item(on_click=on_click).props('clickable' + (' disable' if why_not else '')):
        with ui.item_section().props('avatar'):
            ui.icon(icon, color=color)
        with ui.item_section():
            ui.item_label(label).classes(f'text-{color}' if not why_not else '')
            ui.item_label(why_not or caption).props('caption')


def job_detail(job: calsets.ReportJob) -> str:
    """Options, calibration runs read, and whether it waits for them, of a queued report."""
    extra = shlex.join(job.argv) or 'default options'
    if job.caldirs:
        extra += f', cal {" ".join(d.name for d in job.caldirs)}'
    return extra + (', waits for calibration' if not cal_ready(job) else '')


def tool_status(r: Run) -> tuple[str, str]:
    """(status text, badge colour) of a convert / database-update job."""
    if pos := TOOLS.position(r.dir):
        return f'queued #{pos}', STATUS_COLOR['queued']
    return r.status, STATUS_COLOR.get(r.status, 'negative')


def queue_views(show_report, show_tool) -> list[QueueView]:
    """The Queue menu, the same on every page: reports, then conversions and database updates."""
    return [
        QueueView(
            REPORTS, 'Reports', lambda x: run_label(x.dir), show_report, detail=job_detail,
            tip='Run now, without waiting for a free slot', idle='Reports started while another runs are queued here.',
        ),
        QueueView(
            TOOLS, 'Conversions & database', tool_label, show_tool,
            idle='Conversions and database updates started while another runs are queued here.',
        ),
    ]


QUEUE_TIP = 'Shows the running, queued and recently completed reports, conversions and database updates'

# The UI's pages, {URL relative to the report page: (button text, icon, tooltip)}, in header order: pages in a MENUS
# entry show in that menu, where its first page is; the Queue menu goes after QUEUE_AFTER
PAGES = {
    '': ('Reports', 'article', 'Run reports on the calibration sets'),
    'sets/': ('Browse sets', 'table_view', 'Browse, convert and update the calibration sets'),
    'observations/': ('Observation log', 'list_alt', 'Lists every observation mccs-spider found (latest.parquet), '
                                                     'and converts a '
                      'sweep on its own as a run'),
    'health/': ('Station health', 'monitor_heart', "Shows Diagnose's antenna grades across sets: what fails, "
                                                   "and since when"),
    'trends/': ('Trends', 'show_chart', "Shows the delay fits across sets: each antenna's delay over time"),
    'coverage/': ('Coverage', 'calendar_month', 'Shows the sweeps by date, LST and station, and the sets left to convert'),
    'matrix/': ('Report matrix', 'grid_on', 'Shows every set against every report, and reruns the stale reports'),
    'events/': ('Events', 'event_note', 'Lists what happened on site (construction, handovers, faults, solar activity) '
                                       'and adds or edits events; the QA charts show them'),
    'jobs/': ('History', 'history', 'Lists every finished job, with the logs of conversions and database updates'),
}
# Header menus: (text, icon, tooltip, their pages' keys in PAGES)
MENUS = [
    ('Browse', 'travel_explore', 'Browse the calibration sets and the observation log', ('sets/', 'observations/')),
    ('QA', 'fact_check', 'Shows results across sets: station health, delay trends, sweep coverage, the report matrix '
                         'and site events', ('health/', 'trends/', 'coverage/', 'matrix/', 'events/')),
]
QUEUE_AFTER = 'events/'
# Shown in the About dialog (Reviewer menu > About)
ABOUT_PACKAGES = ('mccs-data-qa', 'ska-low-mccs-calibration', 'ska-ost-low-uv')
CHANGELOG = Path(__file__).parents[3] / 'CHANGELOG.md'  # Repo root; found in a checkout or editable install


def header_nav(here: str, views: list[QueueView]):
    """End of every page's header, the same on each: links to every page with the Queue menu among them (the page
    shown marked, see nav_button()), the resume toast and the Reviewer menu.

    Args:
        here: This page's key in PAGES.
        views: The Queue menu's queues (see queue_views()).
    """
    up = '../' * here.count('/')
    menu_of = {p: m for m in MENUS for p in m[3]}
    for path, (text, icon, tip) in PAGES.items():
        if (m := menu_of.get(path)) is None:
            nav_button(text, icon, tip, up + path, active=path == here)
        elif path == m[3][0]:
            nav_menu(m[0], m[1], m[2], [(*PAGES[p], up + p, p == here) for p in m[3]])
        if path == QUEUE_AFTER:
            queue_menu(views, QUEUE_TIP)
    offer_resume()
    reviewer_chip(about=lambda: about_dialog(TITLE, ABOUT_PACKAGES, CHANGELOG))


def offer_resume():
    """A toast, while there are jobs the UI's last shutdown interrupted, offering to resume them (see jobs.stop_all())."""
    if not jobs.INTERRUPTED:
        return
    entries = list(jobs.INTERRUPTED)
    labels = []
    for e in entries:
        job = calsets.job_from_spec(e['job'])
        label = run_label(job.dir) if isinstance(job, calsets.ReportJob) else tool_label(job)
        labels.append(f'{label} ({"running" if e["running"] else "queued"})')

    def resume():
        if jobs.INTERRUPTED == entries:  # Else answered on another page meanwhile
            jobs.clear_interrupted()
            # Those running first, then those queued, each in the order they were
            for e in sorted(entries, key=lambda e: not e['running']):
                calsets.resume(e)
            ui.notify(f'Resumed {len(entries)} job{"s" * (len(entries) != 1)}; calibrations keep what they had solved')
        # Last: ui.notify() finds the page through the clicked button, which deleting the toast deletes
        toast.delete()

    def dismiss():
        toast.delete()
        jobs.clear_interrupted()

    n = len(entries)
    # In the page's layout, not the header it is called from, so it takes none of the header's styles
    # Capped to the screen, the job list scrolling, so a long queue keeps the buttons in view; above Quasar's header
    # (z-index 2000), which a short window would put over its top
    with ui.context.client.layout, ui.card().classes(
        'fixed bottom-4 right-4 z-[2100] w-96 max-w-full max-h-[calc(100vh-2rem)] shadow-lg flex-nowrap'
    ) as toast:
        ui.label(f'The UI restarted while {n} job{"s were" if n != 1 else " was"} running or queued').classes(
            'text-subtitle2 shrink-0'
        )
        ui.label('\n'.join(labels)).classes(
            'text-xs font-mono whitespace-pre-line break-all w-full min-h-0 max-h-[50vh] overflow-y-auto'
        )
        with ui.row().classes('w-full justify-end shrink-0'):
            ui.button('Dismiss', on_click=dismiss).props('flat no-caps').tooltip(
                'Leave them; an interrupted calibration run can still be resumed from its row'
            )
            ui.button('Resume', icon='restore', on_click=resume).props('unelevated no-caps')


def task_of(d: Path) -> str:
    """Report name of a run folder: 'holo_suncal' for a Sun holography run, else its folder under reports/."""
    return 'holo_suncal' if calsets.is_holo_run(d) else run_name(d).split('/')[0]


async def preload_parsers():
    """Import every script at startup, so the forms appear without waiting. A failed import is logged."""
    for script in SCRIPTS.values():
        try:
            await run.io_bound(load_parser, module_of(script))
        except Exception:
            logger.exception(f'Cannot load the options of {script}')


# --- Report page ----------------------------------------------------------------------------------------------


class CalibrationPage(ReportPage):
    """The report page: calibration sets in the folder browser, a card per report, and the set's QA and tags."""

    title = TITLE
    item_tab = 'Set'
    summary_tab = 'Summary'
    items_noun = 'sets'
    search_placeholder = 'Search for a name, date or #tag'
    no_item_text = 'Select a calibration set from the folder panel.'
    no_tasks_text = 'Select a calibration set to run reports on it.'
    queue_tip = QUEUE_TIP
    labels = CHOICE_LABELS
    only_when = ONLY_WHEN

    def __init__(self):
        tasks = []
        for name, script in SCRIPTS.items():
            optional = name in OPTIONAL_CAL
            fit, compare = name == 'delay_fit', name == 'delay_compare'
            tasks.append(
                Task(
                    name, script, *INFO[name],
                    picks='optional' if optional else 'many' if compare else 'one' if name in NEEDS_CAL else '',
                    pick_label='Calibration runs' if compare else 'Calibration run' + ' (optional)' * optional,
                    indent=name in INDENTED,
                    compare=compare,
                    compare_tip='Compare the delay fits of the picked calibration runs' if compare else '',
                    rerun_warn='It also replaces the cal files of this run that delay fit and sensitivity read.'
                    if name in CALIBRATION else '',
                    buttons=(
                        RunButton('Fit new', 'add_chart', (FIT_NEW,), 'Fit the calibration runs without a delay fit',
                                  ask=False),
                        RunButton('Refit all', 'replay', (FIT_ALL,), 'Fit every calibration run again'),
                    ) if fit else (
                        # In a batch, each set's own runs; sets whose comparison already has them all are unticked
                        RunButton('Compare all', 'compare_arrows', (FIT_ALL,),
                                  'Compare every calibration run of the set, fitting any without a delay fit first',
                                  batch_default=True),
                    ) if compare else (),
                    card=self.calibration_card if name == 'calibration' else None,
                )
            )
        super().__init__(nav(), REPORTS, tasks)
        self.browser = app.storage.browser['id']  # Each browser has its own form options

    # --- Hooks ---

    def theme(self):
        report_theme()

    def is_item(self, p: Path) -> bool:
        return (p / SET_YAML).exists()

    def item_state(self, p: Path) -> ItemState | None:
        info = folder_item(p)
        if info is None:
            return None
        qa, done = info
        tags = [f'#{t}' for t in set_tags(p.name)]
        return ItemState(mark_color(qa), f'Set QA: {qa.replace("_", " ")}', ' '.join(tags) or p.name,
                         ' '.join([p.name, *tags]), done)

    def sort_key(self, p: Path):
        from mccs_data_qa.reports.report import (
            station_key,  # Natural sort, so set614 comes before set1172
        )

        return station_key(p.name)

    def table_columns(self) -> list[dict]:
        return folder_columns()

    can_analyse = True
    analyse_tip = 'Compare the ticked sets in a new Jupyter notebook'

    async def analyse_items(self, items: list[Path]):
        await compare_dialog(items)

    def table_row(self, p: Path) -> dict:
        return calsets.folder_set_row(p)

    def save_table_cell(self, p: Path, field: str, value) -> dict:
        # Only the tags column is editable (folder_columns())
        save_set_tags(p.name, value if isinstance(value, list) else [])
        return {'tags': set_tags(p.name)}

    def form(self, task: Task):
        return calsets.report_form(task.name, self.browser)

    def form_argv(self, fields, values):
        return calsets.form_argv(fields, values)

    def run_dir(self, item: Path, task: Task, values: dict | None) -> Path:
        return calsets.run_dir(item, task.name, values)

    def run_for(self, d: Path) -> Run | None:
        return calsets.run_for(d, task_of(d))

    def runs_of(self, item: Path) -> list[Path]:
        return calsets.set_runs(item)

    def task_runs(self, item: Path, task: Task) -> list[Path]:
        return calsets.holo_runs(item) if task.name == 'holo_suncal' else []

    def run_name(self, d: Path) -> str:
        return run_name(d)

    def item_of(self, d: Path) -> Path:
        return set_of(d)

    def same_run(self, item: Path, r: Run) -> Run | None:
        rel = run_name(r.dir)
        name = rel.split('/')[0]
        return calsets.run_for(item / 'reports' / rel, name) or calsets.run_for(report_dir(item, name), name)

    def has_report(self, d: Path) -> bool:
        return calsets.has_report(d)

    def report_mtime(self, d: Path) -> float | None:
        return calsets.report_mtime(d)

    def run_mark(self, task: Task, d: Path) -> tuple[str, str] | None:
        if task.name == 'calibration':  # Each calibration run has its own mark, in the card's run list
            return None
        qa = run_qa(d)
        return None if qa == 'unreviewed' else (qa_label(d, qa), mark_color(qa))

    def unavailable(self, item: Path, task: Task, values: dict) -> str:
        return calsets.unavailable(item, task.name, values)

    def warning(self, item: Path, task: Task, values: dict) -> str:
        return calsets.cal_warning(item, values)

    def pick_options(self, item: Path, task: Task) -> list[str]:
        # Finished calibration runs, newest first, then those going or queued; delay fit and comparison leave out failed ones
        runs = calsets.fit_runs(item) if task.name in FITS_CAL else cal_runs(item) + cal_runs_coming(item)
        options = list(dict.fromkeys(x.name for x in runs))
        if task.name in DELAY_CAL:
            options += [f'delay_fit/{x.name}' for x in delay_fit_runs(item)]
        return options

    def picked_dirs(self, item: Path, names: list[str]) -> list[Path]:
        return calsets.cal_paths(item, names)

    def make_job(self, item: Path, task: Task, argv: list[str], d: Path, picked: list[Path]) -> Job:
        return calsets.report_job(item, task.name, argv, d, picked)

    def form_error(self, item: Path, task: Task, argv: list[str], picked: list[Path]) -> str:
        return calsets.form_error(item, task.name, argv, picked)

    def batch_state(self, item: Path, task: Task, values: dict, names: list[str]) -> tuple[str, bool, str]:
        return calsets.batch_state(item, task.name, values, names)

    def label(self, d: Path) -> str:
        return run_label(d)

    def card_status(self, item: Path, task: Task, d: Path, status: str, color: str) -> tuple[str, str]:
        from mccs_data_qa.reports.ui import report_state

        if task.name == 'calibration':
            n = len(cal_runs(item))
            stale = sum(report_state.disk_state(item, c)[0] == 'stale' for c in cal_runs(item))
            text = f'{n} run{"s" * (n != 1)}' + (f', {stale} stale' if stale else '')
            return text, 'orange' if stale else 'positive' if n else 'grey-5'
        # A finished run whose inputs changed since: the Report matrix reruns these
        if status.startswith('done') and d.is_dir() and report_state.disk_state(item, d)[0] == 'stale':
            return f'stale ({status})', 'orange'
        return status, color

    def card_extra(self, item: Path, task: Task, c: dict, d: Path):
        if task.name == 'calibration':
            c['summary'].set_enabled(bool(cal_runs(item)))

    def report_notice(self, r: Run) -> str:
        if r.live or not qa_choices(r.dir) or run_qa(r.dir) != 'stale':
            return ''
        mark = read_json(r.dir / 'qa.json')
        return (
                   f'It was marked {mark["status"]} on an earlier run ({ago(mark["updated"])}) and has not been '
                   'reviewed since the re-run.'
               )

    def report_toolbar(self, r: Run):
        choices = () if r.live else qa_choices(r.dir)
        if choices:
            self.qa_menu(r.dir, choices)
        ui.button('Notebook', icon='science', on_click=lambda: notebook_dialog(set_of(r.dir), r.dir)).props(
            'flat dense no-caps'
        ).tooltip('Start a Jupyter notebook on this set and run, from a template')

    def header_end(self):
        header_nav('', self.queue_views())

    def queue_views(self) -> list[QueueView]:
        return queue_views(self.show, lambda r: (nav().update(show_tool=r), ui.navigate.to('jobs/')))

    def tick_extra(self):
        if 'calibration' in self.cards and self.cal_list_state(self.item) != self.view.get('cal_list'):
            self.cal_list.refresh()

    def warm_reads(self, item, dirs, picked, folders, shown):
        calsets.warm_index(item, dirs, picked, folders, shown)

    # --- The Set tab ---

    def item_panel(self, s: Path):
        from mccs_data_qa.reports.report import station_key

        mark = read_json(set_qa_path(s))
        mark_row(
            'Set QA', {c: QA_ICON[c] for c in SET_QA}, mark,
            lambda status, note, by: save_set_qa(s, status, note, by), by_line(mark), on_saved=self.paint_folder,
        )
        # The folder list shows tags on hover
        tag_select(set_tags(s.name), all_tags, lambda tags: (save_set_tags(s.name, tags), set_tags(s.name))[1],
                   on_change=self.paint_folder)
        meta = read_set(s)
        ui.label(f'Calibration set {meta.get("set_id", "?")}').classes('eyebrow')
        ui.label(s.name).classes('text-h6')
        ui.label(str(s)).classes('text-xs text-grey-7 font-mono')
        details = sorted(meta.get('set_details') or [], key=lambda d: station_key(str(d.get('Station ID', ''))))
        if details:
            keys = [k for k in details[0] if k not in ('Set ID', 'pb-id', 'n_files')]
            keys.insert(keys.index('n_channel') + 1 if 'n_channel' in keys else len(keys), 'n_timestep')
            n_time = n_integrations(s)
            fmt = {
                'Date (UTC)': lambda v: v[:10],
                'UTC Start': lambda v: v[:19],
                'Perth Local Time (AWST)': lambda v: v[11:16],
            }
            cols = [{'name': k, 'label': k, 'field': k, 'align': 'left'} for k in keys]
            rows = [
                {
                    k: str(n_time or '') if k == 'n_timestep' else '' if d.get(k) is None else fmt.get(k, str)(str(d[k]))
                    for k in keys
                }
                for d in details
            ]
            search_table(cols, rows)
        files = sorted(meta.get('filelist') or [], key=lambda f: station_key(str(f.get('station_id', ''))))
        if files:
            # The yaml keeps the paths of the machine the set was converted on: look the files up here by name
            sizes = [file_size(s / Path(str(f.get('file', ''))).name) for f in files]
            on_disk = [n for n in sizes if n is not None]
            total = f' · {len(on_disk)} on disk, {human_size(sum(on_disk))}' if on_disk else ' · none on disk'
            ui.label(f'Files{total}').classes('eyebrow mt-4')
            keys = ['station_id', 'observation_id', 'status', 'file']
            cols = [{'name': k, 'label': k, 'field': k, 'align': 'left'} for k in keys]
            cols.append({'name': 'size', 'label': 'size', 'field': 'size', 'align': 'right', 'sortable': True,
                         ':sort': '(a, b, rowA, rowB) => rowA.bytes - rowB.bytes'})  # fmt: skip
            rows = [
                {**{k: str(f.get(k, '')) for k in keys}, 'size': human_size(n) if n is not None else 'not on disk',
                 'bytes': n or 0}
                for f, n in zip(files, sizes, strict=True)
            ]  # fmt: skip
            cols.append({'name': 'download', 'label': '', 'field': 'file'})
            t = search_table(cols, rows)
            t.add_slot('body-cell-download', '''
                <q-td :props="props">
                    <q-btn flat dense round size="sm" icon="download" @click="$parent.$emit('download', props.row.file)">
                        <q-tooltip>Download this file</q-tooltip>
                    </q-btn>
                </q-td>
            ''')
            t.on('download', lambda e: self.download_file(Path(e.args)))
        # Checked again on click and after the confirmation, as runs start and finish meanwhile
        root = STATE['root']
        outside = '' if root.resolve() in s.resolve().parents else f'Only sets inside {root} can be deleted.'
        uvx = uvx_paths(s)
        reports = bool(report_paths(s))
        with ui.row().classes('w-full items-center justify-end gap-2 mt-4 set-actions'):
            b = ui.button('Imager', icon='auto_awesome', on_click=lambda: imager_dialog(s))
            b.props('outline no-caps').set_enabled(bool(uvx))
            b.tooltip('Images the sky for one station and channel, with or without a calibration run'
                      if uvx else 'The set has no UVX files: convert it again from Browse sets.')  # fmt: skip
            ui.button('Analyse (Jupyter)', icon='science', on_click=lambda: notebook_dialog(s)).props(
                'outline no-caps'
            ).tooltip('Start a Jupyter notebook on this set, from a template')
            b = ui.button(
                'Download reports', icon='folder_zip',
                on_click=lambda: download_zip(s / 'reports', f'{s.name}_reports', s.parent, EXCLUDE_EXT,
                                              f'the reports of {s.name}'),
            ).props('outline no-caps')
            b.set_enabled(reports)
            b.tooltip(f'Downloads every report of the set as a zip: pages, plots and logs, less the data files '
                      f'({", ".join(EXCLUDE_EXT)}). A run\'s Files tab downloads one run with its cal files.')
            with ui.dropdown_button('Tidy', icon='cleaning_services', auto_close=True).props(
                'outline no-caps menu-anchor="bottom end" menu-self="top end"'
            ).tooltip('Delete reports, data or the whole set'):
                # Least to most destructive, top to bottom
                tidy_item(
                    'Delete reports', 'delete_sweep', 'orange', lambda: self.ask_delete_reports(s),
                    outside or ('' if reports else 'There are no reports to delete'),
                    'Keeps the data, conversion log and set QA mark',
                )
                tidy_item(
                    'Delete UVX', 'hide_source', 'deep-orange', lambda: self.ask_delete_uvx(s),
                    outside or ('' if uvx else 'There are no UVX files to delete'),
                    f'Deletes {len(uvx)} file{"s" * (len(uvx) != 1)} '
                    f'({human_size(sum(file_size(p) or 0 for p in uvx))}) and keeps reports, cal runs and QA marks',
                )
                ui.separator()
                tidy_item(
                    'Delete set', 'delete_forever', 'negative', lambda: self.ask_delete_set(s), outside,
                    'Deletes the whole folder: data, reports and QA marks',
                )

    # --- The Summary tab ---

    def summary_panel(self, s: Path):
        from mccs_data_qa.reports.ui.summary_view import summary_view

        summary_view(s, set_stations(s), lambda d: self.show(self.run_for(d), self.t_report), self.on_summary_tab)

    @staticmethod
    def download_file(f: Path):
        """Send one file of the set's file list to the browser, if it is still on disk."""
        if f.is_file():
            ui.download.file(f)
        else:
            ui.notify(f'{f} is not on disk', type='warning')

    def qa_menu(self, d: Path, choices: tuple):
        """Button showing the run's QA mark, with a popup of station marks, in the Report tab."""

        def save(st: str, status: str | None, note: str, by: str):
            save_station_qa(d, st, status, note, by)
            qa = run_qa(d)
            btn.set_text(qa_label(d, qa))
            btn.props(f'color={mark_color(qa)}')

        qa = run_qa(d)
        marks = station_marks(d)
        with ui.button(qa_label(d, qa), icon='fact_check').props(
            f'unelevated dense no-caps color={mark_color(qa)} text-color=primary'
        ) as btn:
            with ui.menu().classes('p-3 w-[40rem] max-w-full'):
                ui.label('Station QA').classes('eyebrow mb-1')
                for st in set_stations(set_of(d)):
                    mark = marks.get(st, {})
                    mark_row(
                        st, {c: QA_ICON[c] for c in choices}, mark,
                        lambda status, note, by, st=st: save(st, status, note, by), by_line(mark),
                        on_saved=self.paint_folder,
                    )

    # --- The calibration card: a list of runs, each added from a dialog ---

    def calibration_card(self, task: Task, c: dict):
        s = self.item
        open_opts = self.options_dialog(task, c, 'Add a calibration run')
        self.cal_list()
        with ui.row().classes('w-full items-center gap-1'):
            c['summary'] = (
                ui.button(
                    'Compare', icon='compare',
                    on_click=lambda: self.show(self.run_for(report_dir(s, 'calibration')), self.t_report),
                )
                .props('flat dense no-caps')
                .tooltip('Compare the calibration runs')
            )
            ui.space()
            ui.button('Import', icon='download', on_click=lambda: self.import_dialog(s)).props(
                'flat dense no-caps'
            ).tooltip('Copy a calibration run from another set')
            ui.button('Add cal', icon='add', on_click=open_opts).props(
                'unelevated dense no-caps'
            )

    def cal_list_state(self, s: Path) -> tuple:
        """Per calibration run: folder, status, colour, QA mark, QA chip text, and why it can't be deleted."""
        out = []
        for d in dict.fromkeys(cal_runs(s) + cal_runs_coming(s)):
            r, status, color, busy = self.status_of(d)
            qa = run_qa(d) if calsets.has_report(d) and not busy else 'unreviewed'
            resumable = r is not None and r.status == 'interrupted' and bool(r.job) and not busy
            out.append((d, status, color, qa, qa_label(d, qa), cal_in_use(d), resumable))
        return tuple(out)

    def resume_run(self, r: Run):
        """Queue an interrupted calibration run again with its options, keeping the stations and channels it solved."""
        started = self.queue.add(calsets.job_from_spec(r.job))
        if started:
            self.show(started)
        else:
            ui.notify(f'Queued {self.label(r.dir)} at position {self.queue.position(r.dir)}')

    @ui.refreshable_method
    def cal_list(self):
        s = self.item
        rows = self.cal_list_state(s) if s else ()
        self.view['cal_list'] = rows
        if not rows:
            ui.label('There are no calibration runs yet: add one.').classes('text-xs text-grey-7')
        for d, status, color, qa, label, in_use, resumable in rows:
            with ui.row().classes('w-full items-center no-wrap gap-1'):
                name = ui.label(d.name).classes('text-xs font-mono grow break-all')
                # The name opens the run's report, like the Report button, once there is one
                if calsets.has_report(d):
                    name.classes('run-link').on('click', lambda d=d: self.show(self.run_for(d), self.t_report))
                    name.tooltip('Open the report')
                ui.badge(status, color=color).props('rounded')
                if resumable:
                    r = self.run_for(d)
                    ui.button(icon='restore', on_click=lambda r=r: self.resume_run(r)).props(
                        'flat dense size=sm color=primary'
                    ).tooltip('Resumes the run, keeping the stations and channels already solved')
                if qa != 'unreviewed':
                    ui.badge(label).props(f'rounded color={mark_color(qa)} text-color=primary')
                ui.button(icon='article', on_click=lambda d=d: self.show(self.run_for(d), self.t_report)).props(
                    'flat dense size=sm'
                ).tooltip('Report').set_enabled(calsets.has_report(d))
                ui.button(icon='terminal', on_click=lambda d=d: self.show(self.run_for(d), self.t_log)).props(
                    'flat dense size=sm'
                ).tooltip('Log').set_enabled(status != 'not run' and not status.startswith('queued'))
                ui.button(icon='delete', color='negative', on_click=lambda d=d: self.confirm_delete(d)).props(
                    'flat dense size=sm'
                ).tooltip(in_use or 'Delete this run and its delay fits').set_enabled(not in_use)

    @in_page
    async def import_dialog(self, s: Path):
        """Ask for a calibration run of another set, then copy it into this set."""
        sets = await run.io_bound(importable_sets, s)
        if not sets:
            ui.notify(f'No other set in {s.parent} has calibration runs')
            return
        with ui.dialog() as dialog, ui.card().classes('w-[34rem] max-w-full'):
            ui.label('Import a calibration run').classes('text-h6')
            ui.label(f'Copies the run folder into {s.name}/reports/calibration/.').classes('text-xs text-grey-7')
            src_set = ui.select({k: Path(k).name for k in sets}, label='From set', value=next(iter(sets)))
            src_run = ui.select([], label='Calibration run')
            name = ui.input('Name in this set')
            for w in (src_set, src_run, name):
                w.classes('w-full')

            def on_pick():
                name.set_value(f'{src_run.value}_from_{Path(src_set.value).name}' if src_run.value else '')

            def on_set():
                src_run.set_options(sets[src_set.value], value=sets[src_set.value][0])
                # Same run name in the new set fires no change event, so refresh the name here too
                on_pick()

            src_set.on_value_change(on_set)
            src_run.on_value_change(on_pick)
            on_set()
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat no-caps')
                ui.button(
                    'Import',
                    icon='download',
                    on_click=lambda: dialog.submit(
                        (report_dir(Path(src_set.value), 'calibration') / src_run.value, name.value.strip())
                    ),
                ).props('unelevated no-caps')
        picked = await dialog
        dialog.delete()
        if not picked:
            return
        src, new = picked
        dest = report_dir(s, 'calibration') / new
        # One folder name, inside this set's calibration folder
        if not new or Path(new).name != new or new.startswith('.'):
            ui.notify(f'Not imported: {new!r} is not a folder name')
        elif dest.exists():
            ui.notify(f'Not imported: {run_label(dest)} already exists')
        elif why := cal_in_use(src):
            ui.notify(f'Not imported: {why}')
        else:
            await run.io_bound(import_cal_run, src, dest)
            ui.notify(f'Imported {run_label(src)} as {run_label(dest)}')
            self.paint_folder()

    @in_page
    async def confirm_delete(self, d: Path):
        """Ask, then delete a calibration run and its delay fits."""
        s = set_of(d)
        fits = report_dir(s, 'delay_fit') / d.name
        if not await confirm(
            f'Delete calibration run {d.name}?', 'Delete', 'delete', color='negative',
            body=f'This deletes {d.relative_to(s)}/, with its cal files, report and QA mark.',
            warn=f'It also deletes its delay fits in {fits.relative_to(s)}/.' if fits.is_dir() else '',
        ):
            return
        if why := cal_in_use(d):
            ui.notify(f'Not deleted: {why}')
            return
        await run.io_bound(delete_cal_run, d)
        self.forget(lambda x: x in (d, fits))
        ui.notify(f'Deleted {run_label(d)}')
        self.paint_folder()

    @in_page
    async def ask_delete_reports(self, s: Path):
        """Ask, then delete a set's reports, keeping its data, conversion log and set QA mark."""
        if why := deletable(s):
            ui.notify(f'Not deleted: {why}', type='warning')
            return
        if not await confirm(
            f'Delete the reports of {s.name}?', 'Delete reports', 'delete_sweep', color='orange',
            body=f'This permanently deletes these from {s / "reports"}/:',
            mono=', '.join(p.name for p in report_paths(s)),
            warn='The data, conversion log and set QA mark are kept. This cannot be undone.',
        ):
            return
        try:
            gone = await run.io_bound(delete_reports, s)  # Checks deletable() again: a run may have started
        except PermissionError as err:
            ui.notify(f'Not deleted: {err}', type='warning')
            return
        self.forget(lambda d: s in d.parents)
        ui.notify(f'Deleted {len(gone)} report folder{"s" * (len(gone) != 1)} of {s.name}')
        self.refresh_all()

    @in_page
    async def ask_delete_uvx(self, s: Path):
        """Ask, then delete a set's UVX files, keeping its yaml, reports, calibration runs and QA marks."""
        if why := deletable(s):
            ui.notify(f'Not deleted: {why}', type='warning')
            return
        paths = uvx_paths(s)
        if not paths:
            ui.notify(f'{s.name} has no UVX files')
            return
        size = human_size(sum(file_size(p) or 0 for p in paths))
        n = len(paths)
        if not await confirm(
            f'Delete the UVX files of {s.name}?', 'Delete UVX', 'hide_source', color='deep-orange',
            body=f'This permanently deletes {n} UVX file{"s" * (n != 1)} ({size}) from {s}/:',
            mono=', '.join(p.name for p in paths), warn_color='deep-orange-9',
            warn=f'Reports, calibration runs, {SET_YAML} and QA marks are kept. Reports and the Imager need the data, '
            'so they can\'t run until the set is converted again from Browse sets. This cannot be undone.',
        ):
            return
        try:
            gone = await run.io_bound(delete_uvx, s)  # Checks deletable() again: a run may have started
        except PermissionError as err:
            ui.notify(f'Not deleted: {err}', type='warning')
            return
        ui.notify(f'Deleted {len(gone)} UVX file{"s" * (len(gone) != 1)} of {s.name}')
        self.refresh_all()

    @in_page
    async def ask_delete_set(self, s: Path):
        """Ask, with the set's name typed to confirm, then delete the whole set folder."""
        if why := deletable(s):
            ui.notify(f'Not deleted: {why}', type='warning')
            return
        if not await confirm(
            f'Delete set {s.name}?', 'Delete set', 'delete_forever', color='negative',
            body='This permanently deletes the whole folder:', mono=str(s), typed=s.name, warn_color='negative',
            warn=f'Its UVX files, {SET_YAML}, every report and all QA marks go. This cannot be undone. '
            'If its data is still on the server, it can be converted again from Browse sets.',
        ):
            return
        try:
            await run.io_bound(delete_set, s)  # Checks deletable() again: a run may have started
        except PermissionError as err:
            ui.notify(f'Not deleted: {err}', type='warning')
            return
        self.forget(lambda d: s in d.parents)
        if self.state['set'] == s:
            self.state['set'] = None
        ui.notify(f'Deleted set {s.name}')
        self.refresh_all()
        self.pick_options_update()


@ui.page('/')
def index():
    """The report page: folder browser in a drawer, report cards, and set info, log and report tabs."""
    CalibrationPage().build()


# --- Grid columns, shared with Browse sets (calibration_browser.py) -------------------------------


def set_columns() -> list[dict]:
    """AG Grid column definitions of the sets grid. Fields hold raw values; report_ui.js draws chips and buttons."""
    num = {'filter': 'agNumberColumnFilter'}
    return [
        {
            'field': 'action',
            'headerName': '',
            'pinned': 'left',
            'width': 140,
            'sortable': False,
            'headerTooltip': 'Convert the set to UVX in the --root folder (options: Convert options)',
            'filter': False,
            ':cellRenderer': 'reportUI.action',
        },
        {'field': 'set_id', 'headerName': 'Set', 'width': 95, 'sort': 'desc', **num},
        {
            'field': 'date',
            'headerName': 'Date (UTC)',
            'width': 150,
            'filter': 'agDateColumnFilter',
            ':filterParams': 'reportUI.dateFilter()',
            ':valueFormatter': 'reportUI.date',
        },
        {'field': 'qa', 'headerName': 'Set QA', 'width': 160, 'tooltipField': 'qa_tip', ':cellRenderer': 'reportUI.qa'},
        {'field': 'tags', 'headerName': 'Tags', 'width': 200, ':cellRenderer': 'reportUI.tags',
         'filter': 'agTextColumnFilter', ':filterValueGetter': 'reportUI.tagsText',
         ':getQuickFilterText': 'reportUI.tagsText', ':tooltipValueGetter': 'reportUI.tagsText',
         # Edited in the cell; each page saves the edit on cellValueChanged
         'editable': True,
         'singleClickEdit': True,  # A click on the tags edits them rather than opening the set
         'cellDataType': False,  # A list: no inferred type, so the formatter and parser below are used as given
         'cellEditor': 'agTextCellEditor',
         'cellEditorParams': {'useFormatter': True},  # Start from '#a #b', as the cell shows them
         ':valueFormatter': 'reportUI.tagsText',
         ':valueParser': 'reportUI.tagsParse',
         'headerTooltip': 'Tags of the set: click to edit, e.g. #dcp-night #test, and press Enter to save'},
        {'field': 'reports', 'headerName': 'Reports', 'width': 130, ':cellRenderer': 'reportUI.reports',
         'headerTooltip': 'Shows the reports run on the set; click to open the set in the report UI'},
        {'field': 'status', 'headerName': 'Status', 'width': 105, ':cellRenderer': 'reportUI.status'},
        {'field': 'on_disk', 'headerName': 'On disk', 'width': 105, ':cellRenderer': 'reportUI.onDisk', **num,
         'headerTooltip': 'Counts the observations still on the server (Update database > Update file availability)'},
        {'field': 'lst', 'headerName': 'LST (h)', 'width': 105, ':valueFormatter': 'reportUI.lst', **num},
        {'field': 'utc', 'headerName': 'UTC', 'width': 95, ':valueFormatter': 'reportUI.time'},
        {'field': 'awst', 'headerName': 'AWST', 'width': 95, ':valueFormatter': 'reportUI.time'},
        {'field': 'day', 'headerName': 'Day/Night', 'width': 115, ':cellRenderer': 'reportUI.day'},
        {'field': 'n_obs', 'headerName': 'Obs', 'width': 85, **num},
        {'field': 'n_timesteps', 'headerName': 'Timesteps', 'width': 115, **num,
         'headerTooltip': "Counts the timesteps per observation (the most, if the set's observations differ)"},
        {'field': 'stations', 'headerName': 'Stations', 'flex': 2, 'minWidth': 180, 'tooltipField': 'stations'},
        {'field': 'n_failed', 'headerName': 'Failed', 'width': 95, **num},
        {'field': 'failed_stations', 'headerName': 'Failed stations', 'flex': 1, 'minWidth': 140,
         'tooltipField': 'failed_stations'},
    ]


def folder_columns() -> list[dict]:
    """Columns of the folder table: the set folder, then the sets grid's QA, tags, reports, LST, AWST, Obs and
    Timesteps columns. Tags are edited in the cell (CalibrationPage.save_table_cell())."""
    # Sort only: no filters in this stripped-back table
    cols = {c['field']: c | {'filter': False} for c in set_columns()}
    return [
        {'field': 'name', 'headerName': 'Set', 'flex': 1, 'minWidth': 190, 'sort': 'desc'},
        cols['qa'],
        cols['tags'],
        cols['reports'],
        cols['lst'],
        cols['awst'] | {'headerTooltip': 'Gives the Perth local time (UTC+8) of the first observation'},
        {'field': 'day', 'headerName': '', 'width': 60, 'headerTooltip': 'Shows whether the set was taken by '
                                                                         'day or night (AWST)',
         ':cellRenderer': 'reportUI.dayIcon'},
        cols['n_obs'],
        cols['n_timesteps'],
    ]


async def watch_changes():
    """Read again the sets other UIs on the root changed, and a few of the oldest reads (see disk.py)."""
    changed = await run.io_bound(disk.tail_changes)
    await run.io_bound(lambda: (disk.refresh_sets(changed), disk.sweep()))


app.on_startup(preload_parsers)
app.on_startup(lambda: disk.start_changes(STATE['root']))
app.timer(disk.WARM_EVERY, watch_changes)
# Start what can start: a job held back by another UI's run starts once that run ends, which no event here signals
app.timer(5.0, lambda: [q.start() for q in QUEUES])
app.on_startup(lambda: load_max_jobs(QUEUES))
app.on_startup(jobs.load_interrupted)
app.on_shutdown(stop_all)


def main():
    # Register the other pages (sets/, observations/, health/, trends/, coverage/, matrix/, events/, jobs/); they
    # import this module
    from mccs_data_qa.reports.ui import (  # noqa: F401
        calibration_browser,
        coverage_page,
        events_page,
        health,
        job_history,
        matrix_page,
        observation_log,
        trends_page,
    )

    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument(
        '--root', type=Path, default=DEFAULT_ROOT, help='Folder of calibration sets to start in, and convert sets to'
    )
    cli.add_argument('--port', type=int, default=8080)
    cli.add_argument(
        '--db', type=Path, default=Path('db'), help='Database folder, which holds latest.parquet and calibration_sets.parquet'
    )
    cli.add_argument('--daq-dir', type=Path, default=STATE['daq_dir'], help='Folder that holds the eb-* DAQ folders')
    cli.add_argument(
        '--test-executions-dir', type=Path, default=STATE['test_executions'],
        help='Folder of notebook runs, which Update database > Rescan test_executions reads (only on the MCCS server)',
    )
    cli.add_argument(
        '--tasks',
        type=Path,
        action='append',
        metavar='FILE',
        help=f'YAML file that defines custom report tasks (repeatable; default ${custom_tasks.ENV}); see '
             'docs/custom_tasks.md',
    )
    cli.add_argument(
        '--notebook-dir',
        type=Path,
        default=Path('notebooks'),
        help="Folder where the Notebook button writes notebooks, one subfolder per set; it must be outside --root "
        "(default: ./notebooks)",
    )
    cli.add_argument(
        '--notebook-templates', type=Path, metavar='DIR', help='Folder that holds more notebook templates (see notebooks.py)'
    )
    opts = cli.parse_known_args()[0]
    # Before ui.run(): the pages and preload_parsers() read SCRIPTS
    custom_tasks.load_and_register(custom_tasks.tasks_files(opts.tasks))
    STATE['root'] = opts.root.expanduser().resolve()
    STATE['db'], STATE['daq_dir'] = opts.db.expanduser().resolve(), opts.daq_dir.expanduser()
    STATE['test_executions'] = opts.test_executions_dir.expanduser()
    jobs.HISTORY = STATE['root'] / jobs.HISTORY_NAME
    STATE['notebook_dir'] = opts.notebook_dir.expanduser().resolve()
    STATE['notebook_templates'] = opts.notebook_templates.expanduser() if opts.notebook_templates else None
    STATE['hub'] = bool(os.environ.get('JUPYTERHUB_SERVICE_PREFIX'))
    # The sets' folders hold data and reports only
    if STATE['notebook_dir'] == STATE['root'] or STATE['root'] in STATE['notebook_dir'].parents:
        cli.error(f'--notebook-dir {STATE["notebook_dir"]} is inside --root {STATE["root"]}: pick a folder outside it')
    jobs.UI_ID += f'-{opts.port}'  # Its saved jobs, apart from those of other UIs on the root
    if hub := os.environ.get('JUPYTERHUB_SERVICE_PREFIX'):
        print(f'In JupyterHub, open {hub}proxy/{opts.port}/ (needs jupyter-server-proxy)', flush=True)
    # 127.0.0.1, as the default 0.0.0.0 would expose a no-login launcher of arbitrary report jobs
    # The secret only signs the cookie that keeps each browser's reviewer initials; it is not a login
    secret = os.environ.get('MCCS_REPORT_UI_SECRET', 'mccs-report-ui')
    ui.run(host='127.0.0.1', port=opts.port, reload=False, show=False, title=TITLE, storage_secret=secret)


if __name__ in {'__main__', '__mp_main__'}:
    main()
