"""ui_kit: Generic NiceGUI building blocks of the report UI pages, with no knowledge of what the reports are.

theme() loads the SKAO styles (ui_kit.css), page scripts (ui_kit.js) and colours; brand() puts the logo and title in
a header, nav_button() links its pages and about_dialog() shows the package versions and changelog. Also: dialogs,
search boxes and tables, forms built from argparse parsers, QA-mark rows, tag editors, a
log viewer that follows a run, and the Queue menu of the job queues.
"""

import contextlib
import functools
import json
import re
import shlex
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from urllib.parse import quote

from nicegui import app, run, ui

from mccs_data_qa.reports.ui.argparse_form import Field
from mccs_data_qa.reports.ui.jobs import (
    LOG_TAIL,
    RUNNING_ELSEWHERE,
    Job,
    JobQueue,
    Run,
    ago,
    cancel_run,
    gib,
    memory_use,
)

HERE = Path(__file__).parent
KIT_CSS, KIT_JS = HERE / 'ui_kit.css', HERE / 'ui_kit.js'
# Status: badge colour
STATUS_COLOR = {'done': 'positive', 'running': 'primary', RUNNING_ELSEWHERE: 'primary', 'queued': 'orange', 'cancelled': 'grey'}
N_RECENT = 20  # Finished runs listed in the Queue menu
MAX_JOBS = 8  # Most a queue's jobs-at-once box allows
# AG Grid options shared by the pages' grids
GRID_OPTIONS = {
    'defaultColDef': {'sortable': True, 'resizable': True, 'suppressHeaderMenuButton': True},
    'tooltipShowDelay': 300,
    'animateRows': False,
}
QUASAR_BRAND = ('primary', 'secondary', 'accent', 'dark', 'positive', 'negative', 'info', 'warning')


@functools.lru_cache
def theme_colors(*css: Path) -> dict[str, str]:
    """Quasar colours from the --color-<name> variables of CSS files, {name: value}, resolving var(--x) references
    to variables in any of the files: '--color-qa-fail: var(--red)' is {'qa_fail': <the value of --red>}."""
    defs = dict(re.findall(r'--([\w-]+)\s*:\s*([^;]+);', '\n'.join(p.read_text() for p in css)))

    def resolve(v: str, depth: int = 0) -> str:
        m = re.fullmatch(r'var\(--([\w-]+)(?:,[^)]*)?\)', v.strip())
        return resolve(defs[m[1]], depth + 1) if m and m[1] in defs and depth < 10 else v.strip()

    return {k.removeprefix('color-').replace('-', '_'): resolve(v) for k, v in defs.items() if k.startswith('color-')}


def theme(css=(), js=(), data: dict | None = None):
    """Load the page skeleton's styles, scripts and colours, then the page's own.

    Args:
        css: The page's CSS files, after ui_kit.css. Their --color-<name> variables become Quasar colours too.
        js: The page's script files, run in the head before the page loads.
        data: Set as window.<key> = <JSON value> before the scripts run, for the data they need from Python.
    """
    css = (KIT_CSS, *css)
    scripts = [f'window.{k} = {json.dumps(v)};' for k, v in (data or {}).items()]
    scripts += [Path(p).read_text() for p in (KIT_JS, *js)]
    ui.add_head_html(''.join(f'<script>{s}</script>' for s in scripts))
    for p in css:
        ui.add_css(p)
    colors = theme_colors(*css)
    ui.colors(**{k: v for k, v in colors.items() if k in QUASAR_BRAND},
              **{k: v for k, v in colors.items() if k not in QUASAR_BRAND})


def url(path: Path) -> str:
    """URL of a file, served by the page's /files/ route, versioned by its modification time so a rewrite is never
    cached.

    Relative to the page (served only at '/'), so it resolves under any proxy prefix, e.g. JupyterHub's
    <hub>/user/<name>/proxy/<port>/, without needing the proxy to send X-Forwarded-Prefix.
    """
    return f'files{quote(path.resolve().as_posix())}?v={path.stat().st_mtime_ns}'


DOWNLOADS = Path(tempfile.gettempdir()) / 'mccs-report-ui-downloads'  # Zips made for download, kept an hour
DOWNLOAD_KEEP_S = 3600


def _write_zip(src: Path, name: str, arc_root: Path, exclude: tuple[str, ...]) -> tuple[Path, int]:
    """Zip src to a fresh file under DOWNLOADS, removing zips older than DOWNLOAD_KEEP_S; (zip, files in it)."""
    from mccs_data_qa.compress_reports import zip_folder

    DOWNLOADS.mkdir(exist_ok=True)
    for old in DOWNLOADS.glob('*/*.zip'):
        if time.time() - old.stat().st_mtime > DOWNLOAD_KEEP_S:
            old.unlink(missing_ok=True)
            with contextlib.suppress(OSError):  # Another UI's zip, or a file left beside it
                old.parent.rmdir()
    out = DOWNLOADS / uuid.uuid4().hex / f'{name}.zip'
    out.parent.mkdir()
    return out, zip_folder(src, out, arc_root, exclude)


async def download_zip(src: Path, name: str, arc_root: Path, exclude: tuple[str, ...], what: str):
    """Zip a folder in a worker thread, outside the set's folders, and send it to the browser as <name>.zip.

    Args:
        src: Folder to zip.
        name: Download file name, without .zip.
        arc_root: Paths in the zip are relative to this, e.g. the set's parent, so it unzips into <set>/reports/.
        exclude: File endings left out (see compress_reports).
        what: What is zipped, for the notices, e.g. 'the reports of set_2026-12-11_164'.
    """
    # In the page's layout: the button's own slot may be rebuilt while the zip is written (see in_page())
    with ui.context.client.layout:
        ui.notify(f'Zipping {what}…')
        try:
            out, n = await run.io_bound(_write_zip, src, name, arc_root, exclude)
        except OSError as err:
            ui.notify(f'Not zipped: {err}', type='negative')
            return
        if not n:
            ui.notify(f'There is nothing to download in {what}', type='warning')
            return
        ui.download.file(out, out.name, 'application/zip')
        ui.notify(f'{out.name}: {n} files, {out.stat().st_size / 1e6:.1f} MB')


def brand(title: str):
    """SKAO logo and the page title, at the start of a page's header."""
    ui.html((HERE.parent / 'skao_logo.svg').read_text(), sanitize=False).classes('skao-logo w-20 mx-2')
    ui.label(title).classes('text-h6')


def nav_button(text: str, icon: str, tip: str, target: str, active: bool = False):
    """Header link to a page. The page shown is marked: underlined and bold (.nav-active), and aria-current=page
    for screen readers."""
    btn = ui.button(text, icon=icon, on_click=lambda: ui.navigate.to(target)).props('flat no-caps color=white')
    if active:
        btn.classes('nav-active').props('aria-current=page')
    return btn.tooltip(f'{tip} (this page)' if active else tip)


def nav_menu(text: str, icon: str, tip: str, entries: list[tuple[str, str, str, str, bool]]):
    """Header menu of page links, each entry (text, icon, tooltip, target, active). Marked like nav_button() when one
    of its pages is shown."""
    active = any(e[4] for e in entries)
    with ui.button(text, icon=icon).props('flat no-caps color=white icon-right=arrow_drop_down') as btn:
        if active:
            btn.classes('nav-active').props('aria-current=page')
        btn.tooltip(tip)
        with ui.menu():
            for e_text, e_icon, e_tip, target, here in entries:
                with ui.menu_item(on_click=lambda t=target: ui.navigate.to(t)).classes(
                    'font-bold' if here else ''
                ).tooltip(f'{e_tip} (this page)' if here else e_tip):
                    with ui.item_section().props('avatar'):
                        ui.icon(e_icon)
                    ui.item_section(e_text)
    return btn


def git_source(path: Path) -> str:
    """Branch and short commit of the git checkout holding path, '+ local changes' if it has any; '' if not one."""

    def git(*args) -> str:
        return subprocess.run(['git', '-C', str(path), *args], check=False, capture_output=True, text=True, timeout=5).stdout.strip()

    try:
        commit = git('rev-parse', '--short', 'HEAD')
        if not commit:
            return ''
        branch = git('rev-parse', '--abbrev-ref', 'HEAD')
        dirty = ' + local changes' if git('status', '--porcelain', '--untracked-files=no') else ''
        return f'{branch} @ {commit}{dirty}'
    except (OSError, subprocess.SubprocessError):
        return ''


def package_info(name: str) -> dict:
    """{name, version, source} of an installed package. source says where it was installed from: the branch and
    commit of an editable install's checkout or of a git URL install, else ''."""
    try:
        dist = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        return {'name': name, 'version': 'not installed', 'source': ''}
    source = ''
    direct = json.loads(dist.read_text('direct_url.json') or '{}')  # PEP 610: set for URL and editable installs
    url = direct.get('url', '')
    if direct.get('dir_info', {}).get('editable') and url.startswith('file://'):
        local = Path(url.removeprefix('file://'))
        source = f'editable, {git_source(local) or local}'
    elif vcs := direct.get('vcs_info'):
        rev = vcs.get('requested_revision', '')
        source = f'{url} {rev} @ {vcs.get("commit_id", "")[:7]}'.replace('  ', ' ')
    return {'name': name, 'version': dist.version, 'source': source}


def about_dialog(title: str, packages: tuple[str, ...], changelog: Path | None = None):
    """Open a dialog with the installed versions of packages and, if the file exists, the rendered changelog."""
    with ui.dialog() as dialog, ui.card().style('width: min(820px, 95vw); max-width: none'):
        with ui.row().classes('w-full items-center no-wrap'):
            ui.label(f'About {title}').classes('text-h6 grow')
            ui.button(icon='close', on_click=dialog.close).props('flat round dense').tooltip('Close')
        ui.label('Versions').classes('eyebrow')
        ui.table(
            columns=[
                {'name': 'name', 'label': 'Package', 'field': 'name', 'align': 'left'},
                {'name': 'version', 'label': 'Version', 'field': 'version', 'align': 'left'},
                {'name': 'source', 'label': 'Installed from', 'field': 'source', 'align': 'left',
                 'classes': 'font-mono text-xs', 'style': 'white-space: normal; word-break: break-all'},
            ],
            rows=[package_info(p) for p in packages],
        ).props('dense flat bordered').classes('w-full')
        ui.label('Changelog').classes('eyebrow mt-2')
        if changelog is not None and changelog.is_file():
            with ui.scroll_area().classes('w-full h-[55vh] border rounded'):
                ui.markdown(changelog.read_text()).classes('px-4 changelog')
        else:
            ui.label('This install has no changelog.').classes('text-xs text-grey-7')
    dialog.on('hide', dialog.delete)  # Built per open, so drop it once closed
    dialog.open()


def set_text(label, text: str):
    """Set a label's text, sending an update only if it changed (tick() runs every 0.3 s)."""
    if label.text != text:
        label.set_text(text)


def set_tip(element, text: str):
    """Set an element's native tooltip (title attribute): far lighter than a ui.tooltip on every list item."""
    if element.props.get('title') != text:
        element.props['title'] = text  # Props is observable: this sends the update


def matches(query: str, text: str) -> bool:
    """Whether every word of a search is in text, ignoring case: 'dcp 2026-07' finds a set by tag and date."""
    text = text.lower()
    return all(w in text for w in query.lower().split())


def search_input(placeholder: str, value: str = ''):
    """Dense search box with a clear button."""
    box = ui.input(placeholder=placeholder, value=value).props('dense clearable')
    with box.add_slot('prepend'):
        ui.icon('search', size='xs')
    return box


def search_table(columns: list[dict], rows: list[dict]):
    """Dense table with a search box above it, keeping the rows with the text in any column."""
    box = search_input('Search the table').classes('w-64')
    return ui.table(columns=columns, rows=rows).props('dense flat').classes('w-full').bind_filter_from(box, 'value')


def in_page(handler: Callable) -> Callable:
    """Run an async click handler in the page's layout instead of the clicked button's slot.

    A button inside a refreshable list (a row of runs, say) is deleted when the list is rebuilt, which a timer can
    do while the handler awaits a dialog or a file operation. ui.notify() or a dialog made after that would then
    raise "The parent element this slot belongs to has been deleted". The page layout outlives any such rebuild.
    """

    @functools.wraps(handler)
    async def wrapper(*args, **kwargs):
        with ui.context.client.layout:
            return await handler(*args, **kwargs)

    return wrapper


async def confirm(
    title: str,
    ok: str,
    icon: str,
    *,
    body: str = '',
    mono: str = '',
    warn: str = '',
    warn_color: str = 'orange-9',
    color: str = 'primary',
    typed: str = '',
) -> bool:
    """Ask before an action in a dialog; True if confirmed.

    Args:
        title (str): The question, e.g. 'Delete set X?'.
        ok (str): Confirm button text; icon and color are its icon and colour.
        body (str): Explanation under the title.
        mono (str): Paths or names, in a monospace line.
        warn (str): Consequence, in warn_color.
        typed (str): Text the user must type before the confirm button enables, for the most destructive actions.
    """
    with ui.dialog() as dialog, ui.card().classes('max-w-lg'):
        ui.label(title).classes('text-h6')
        if body:
            ui.label(body)
        if mono:
            ui.label(mono).classes('font-mono text-xs break-all')
        if warn:
            ui.label(warn).classes(f'text-{warn_color}')
        box = ui.input(f'Type {typed} to confirm').props('dense outlined autofocus').classes('w-full') if typed else None
        with ui.row().classes('w-full justify-end'):
            ui.button('Cancel', on_click=lambda: dialog.submit(False)).props('flat no-caps')
            go = ui.button(ok, icon=icon, color=color, on_click=lambda: dialog.submit(True)).props('unelevated no-caps')
        if box:
            go.bind_enabled_from(box, 'value', backward=lambda v: v == typed)
    answer = await dialog
    confirmed = bool(answer) and (box is None or box.value == typed)
    dialog.delete()
    return confirmed


def reviewer() -> str:
    """Reviewer initials of this browser, recorded with QA marks."""
    return app.storage.user.get('initials', '')


async def ask_reviewer() -> bool:
    """Ask for the reviewer's initials if this browser has none; False if the user cancels."""
    if reviewer():
        return True
    with ui.dialog() as dialog, ui.card().classes('w-80'):
        ui.label('Who is reviewing?').classes('text-h6')
        ui.label('Your initials are recorded with your QA marks (kept in this browser).').classes(
            'text-xs text-grey-7'
        )
        box = ui.input('Initials').props('autofocus').classes('w-full')
        box.on('keydown.enter', lambda: dialog.submit(box.value.strip()))
        with ui.row().classes('w-full justify-end'):
            ui.button('Cancel', on_click=lambda: dialog.submit('')).props('flat no-caps')
            ui.button('Save', on_click=lambda: dialog.submit(box.value.strip())).props('unelevated no-caps')
    initials = await dialog
    dialog.delete()
    if initials:
        app.storage.user['initials'] = initials
    return bool(initials)


def reviewer_chip(about: Callable[[], None] | None = None):
    """Header settings button, highlighted while the reviewer's initials are unset, with a menu to change them and,
    if about is given, an About entry that calls it."""
    store = app.storage.user
    store.setdefault('initials', '')
    btn = ui.button(icon='settings').props('unelevated round dense')

    def show():
        i = store['initials']
        btn.tooltip(f'Settings (reviewer: {i})' if i else 'Settings: set your reviewer initials')
        btn.props(f'color={"white" if i else "accent"} text-color={"primary" if i else "white"}')

    with btn, ui.menu().classes('p-3 w-64') as menu:
        ui.label('Reviewer initials').classes('eyebrow')
        ui.label('They are recorded with your QA marks, in this browser.').classes('text-xs text-grey-7')
        ui.input(placeholder='e.g. AB', on_change=show).bind_value(store, 'initials').props('dense autofocus')
        if about is not None:
            ui.separator().classes('my-2')
            with ui.item(on_click=lambda: (menu.close(), about())).props('clickable dense').classes('rounded'):
                with ui.item_section().props('avatar').classes('min-w-0 pr-2'):
                    ui.icon('info_outline', size='xs')
                ui.item_section('About')
    show()


def field_widget(f: Field, values: dict, labels: dict | None = None, only_when: dict | None = None):
    """One form widget bound to values[f.dest], with its help text.

    Args:
        labels (dict): Select labels, {dest: {choice: label}}.
        only_when (dict): {controlling dest: {dest: values it applies for}} (see argparse_form.hidden_dests()):
            the widget shows only for those values.
    """
    label = f'{f.flag or f.dest}{" *" if f.required else ""}'
    with ui.column().classes('w-full gap-0') as col:
        if f.kind == 'optional':
            # A switch for the flag, and its value while on
            ui.switch(label).bind_value(values, f.dest)
            ui.number('value', precision=0 if f.type is int else None).bind_value(values, f.value_key).bind_visibility_from(
                values, f.dest
            ).classes('w-full')
        elif f.kind == 'switch':
            ui.switch(label).bind_value(values, f.dest)
        elif f.kind == 'select':
            names = (labels or {}).get(f.dest, {})
            ui.select({c: names.get(c, c) for c in f.choices}, label=label).classes('w-full').bind_value(values, f.dest)
        elif f.kind == 'multiselect':
            ui.select(f.choices, label=label, multiple=True).props('use-chips').classes('w-full').bind_value(
                values, f.dest
            )
        elif f.kind == 'number':
            ui.number(label=label, precision=0 if f.type is int else None).classes('w-full').bind_value(values, f.dest)
        else:
            ui.input(label=label, placeholder='space-separated' if f.kind == 'list' else None).classes(
                'w-full'
            ).bind_value(values, f.dest)
        if f.help:
            ui.label(f.help).classes('text-xs text-grey-7')
    for ctrl, deps in (only_when or {}).items():
        if f.dest in deps and ctrl in values:
            col.bind_visibility_from(values, ctrl, backward=lambda v, allowed=deps[f.dest]: not v or v in allowed)


def options_form(fields: list[Field], values: dict, labels: dict | None = None, only_when: dict | None = None):
    """Form widgets of a script's options, grouped as in its parser (see field_widget())."""
    groups = {}
    for f in fields:
        groups.setdefault(f.group, []).append(f)
    for title, fs in groups.items():
        if title:
            ui.label(title).classes('eyebrow mt-3')
        for f in fs:
            field_widget(f, values, labels, only_when)


def mark_color(mark: str) -> str:
    """Quasar colour of a QA mark, as registered by theme() from its --color-qa-<mark> CSS variable."""
    return f'qa-{mark.replace("_", "-")}'


def mark_row(label: str, choices: dict[str, str], mark: dict, save, by_text: str = '', on_saved=None):
    """QA mark buttons and a note, passed to save(status, note, by) when either changes, once the reviewer has
    given their initials.

    Args:
        choices (dict): {mark: icon} of the buttons, coloured by mark_color().
        mark (dict): The current mark, {status, note}.
        by_text (str): Who marked it and when, e.g. 'by DP, 2 h ago'.
        on_saved: Called after each save.
    """
    status = [mark.get('status')]
    with ui.row().classes('w-full items-center no-wrap gap-2'):
        ui.label(label).classes('text-xs font-mono w-16')
        btns = {
            c: ui.button(c.replace('_', ' ').capitalize(), icon=icon, on_click=lambda c=c: pick(c)).props(
                'dense no-caps unelevated padding="2px 8px"'
            )
            for c, icon in choices.items()
        }
        note = ui.input(placeholder='Note', value=mark.get('note', '')).props('dense').classes('grow')
        by = ui.label(by_text).classes('text-xs text-grey-7 whitespace-nowrap')
    last = [(status[0], note.value)]

    async def pick(c: str):
        # A second click on the selected mark clears it
        status[0] = None if status[0] == c else c
        await on_change()

    def paint():
        for c, b in btns.items():
            on = c == status[0]
            b.props(f'color={mark_color(c) if on else "grey-2"} text-color={"primary" if on else "grey-8"}')

    async def on_change():
        if (status[0], note.value) != last[0]:
            if not await ask_reviewer():
                status[0], _ = last[0]  # Not saved without initials
                note.value = last[0][1]
                paint()
                return
            last[0] = (status[0], note.value)
            save(status[0], note.value, reviewer())
            by.set_text(f'by {reviewer()}, just now')
            if on_saved:
                on_saved()
        paint()

    paint()
    note.on('blur', on_change)


def tag_select(tags: list[str], all_tags: Callable[[], list[str]], save: Callable[[list[str]], list[str]], on_change=None):
    """Chips editor of tags, offering all_tags(). Saves on change with save(tags), which returns the tags as stored."""

    def changed(e):
        stored = save(e.value or [])
        if stored != sorted(e.value or []):
            # Show the stored form, e.g. 'dcp-night' for '#DCP night'. Chips are tracked by option index, so a tag
            # typed within a round trip of this swap is lost; normalise client-side if that bites
            sel.set_options(all_tags(), value=stored)
        if on_change:
            on_change()

    sel = ui.select(
        all_tags(), value=tags, label='Tags', multiple=True, with_input=True,
        new_value_mode='add-unique', on_change=changed,
    ).props('dense use-chips hide-dropdown-icon').classes('w-full')
    sel.tooltip('Type a tag, e.g. dcp-night-comparison, and press Enter')
    return sel


class LogView:
    """A run's command line (with a copy button), progress line and log. Build it where it should show."""

    def __init__(self, height: str = '70vh'):
        with ui.row().classes('w-full items-center no-wrap'):
            self.cmd = ui.label().classes('font-mono text-xs break-all grow')
            ui.button(icon='content_copy', on_click=lambda: ui.clipboard.write(self.cmd.text)).props(
                'flat dense'
            ).tooltip('Copy command')
        self.progress = ui.label().classes('font-mono text-xs')
        self.log = ui.log(max_lines=LOG_TAIL).classes(f'w-full h-[{height}]')
        self.run: Run | None = None
        self.n = 0  # Lines of the run shown

    def show(self, r: Run | None):
        """Show a run, or none."""
        self.run, self.n = r, 0
        self.log.clear()
        if r is None:
            set_text(self.cmd, '')
            set_text(self.progress, '')

    def tick(self, queue: JobQueue | None = None) -> Run | None:
        """Push the run's new lines, first switching to the run that a queue started in its folder since (a queued
        re-run). Returns the run shown."""
        r = self.run
        if r is None:
            return None
        if queue is not None and queue.runs.get(r.dir) not in (None, r):
            self.show(queue.runs[r.dir])
            r = self.run
        if lines := r.new_lines(self.n):
            self.log.push('\n'.join(lines))
        self.n = r.n_lines
        set_text(self.cmd, r.command)
        set_text(self.progress, r.progress)
        return r


def placeholder_run(job: Job) -> Run:
    """A run for a job still queued, for a LogView to show until the job starts."""
    return Run(job.dir, job.script, job.command_argv(), job.queued)


@dataclass
class QueueView:
    """One queue in the Queue menu.

    label(run or job) names it; show(run) shows a run's log; detail(job) is a line under a queued job.
    """

    queue: JobQueue
    title: str
    label: Callable
    show: Callable[[Run], None]
    detail: Callable[[Job], str] = lambda job: shlex.join(job.argv)
    tip: str = 'Run now, without waiting for a free slot'  # Of the run-now button
    idle: str = ''  # Under an empty queue


def max_jobs_key(queue: JobQueue) -> str:
    """Key of a queue's jobs-at-once setting in app.storage.general."""
    return f'max_jobs.{queue.name}'


def load_max_jobs(queues: list[JobQueue]):
    """Set the queues' jobs at once to those saved from the Queue menu, as the UI starts."""
    for q in queues:
        q.max_jobs = app.storage.general.get(max_jobs_key(q), q.max_jobs)


def set_max_jobs(queue: JobQueue, n):
    """Set and save a queue's jobs at once, then start whatever now fits."""
    if n is None:  # Box cleared mid-edit
        return
    queue.max_jobs = app.storage.general[max_jobs_key(queue)] = min(max(int(n), 1), MAX_JOBS)
    queue.start()


def queue_menu(views: list[QueueView], tooltip: str = 'Shows the running, queued and recently completed jobs'):
    """Header Queue button, the same on every page: a tab per queue, with its jobs at once, then running, queued and
    recently completed jobs, and a badge counting those running or queued."""
    live_rows = []  # (run, label) of each running job, updated by tick()
    state = [None]

    def show(v: QueueView, r: Run):
        menu.close()  # Else the menu covers the log it opened
        v.show(r)

    def by(x: Run | Job) -> str:
        return f' · {x.by}' if x.by else ''

    async def clear(v: QueueView):
        """Empty a queue, once asked: it may hold other people's jobs."""
        n = len(v.queue.jobs)
        if n and await confirm(
            f'Clear {n} queued job{"s" * (n != 1)}?', 'Clear', 'clear_all', color='negative',
            body='They leave the queue without running, whoever queued them. Running jobs carry on.',
        ):
            v.queue.clear()

    # One instance per tab; refresh() rebuilds each with its own view, keeping the tab picked
    @ui.refreshable
    def body(v: QueueView):
        q = v.queue.jobs
        with ui.row().classes('w-full items-center justify-end'):
            ui.number(
                'At once', value=v.queue.max_jobs, min=1, max=MAX_JOBS, precision=0,
                on_change=lambda e, v=v: set_max_jobs(v.queue, e.value),
            ).props('dense outlined').classes('w-24').tooltip(
                'Jobs of this queue run at once. Each uses its own memory: see Memory above.'
            )
        live = v.queue.live()
        ui.label('Running').classes('eyebrow')
        if not live:
            ui.label('Nothing running.').classes('text-xs text-grey-7')
        for r in live:
            with ui.row().classes('w-full items-center no-wrap'):
                ui.label(v.label(r) + by(r)).classes('grow')
                live_rows.append((r, ui.label().classes('text-xs text-grey-7')))
                ui.button(icon='visibility', on_click=lambda r=r, v=v: show(v, r)).props('flat dense').tooltip(
                    'Show log'
                )
                ui.button(icon='stop', color='negative', on_click=lambda r=r: cancel_run(r)).props(
                    'flat dense'
                ).tooltip('Cancel')
        with ui.row().classes('w-full items-center mt-2'):
            ui.label(f'Queued ({len(q)})').classes('eyebrow grow')
            ui.button('Clear', icon='clear_all', on_click=lambda v=v: clear(v)).props('flat dense').set_enabled(bool(q))
        if not q:
            ui.label(f'The queue is empty. {v.idle}').classes('text-xs text-grey-7')
        for i, x in enumerate(q):
            with ui.row().classes('w-full items-center no-wrap'):
                ui.label(f'{i + 1}.').classes('w-6')
                with ui.column().classes('grow gap-0'):
                    ui.label(v.label(x) + by(x))
                    ui.label(v.detail(x)).classes('text-xs text-grey-7 font-mono break-all')
                blocked = v.queue.blocked(x)
                ui.button(icon='play_arrow', color='positive', on_click=lambda x=x, v=v: v.queue.run_now(x)).props(
                    'flat dense'
                ).tooltip(blocked or v.tip).set_enabled(not blocked)
                for icon, step, tip in (
                    ('vertical_align_top', -len(q), 'Move to top'),
                    ('arrow_upward', -1, 'Move up'),
                    ('arrow_downward', 1, 'Move down'),
                ):
                    ui.button(icon=icon, on_click=lambda x=x, v=v, step=step: v.queue.move(x, step)).props(
                        'flat dense'
                    ).tooltip(tip)
                ui.button(icon='delete', color='negative', on_click=lambda x=x, v=v: v.queue.remove(x)).props(
                    'flat dense'
                ).tooltip('Remove from the queue')
        done = sorted(
            (r for r in v.queue.runs.values() if not r.live), key=lambda r: r.finished or r.started, reverse=True
        )
        ui.label('Recently completed').classes('eyebrow mt-2')
        if not done:
            ui.label('Nothing has finished since the UI started.').classes('text-xs text-grey-7')
        for r in done[:N_RECENT]:
            with ui.row().classes('w-full items-center no-wrap'):
                ui.label(v.label(r) + by(r)).classes('grow')
                ui.badge(r.status, color=STATUS_COLOR.get(r.status, 'negative')).props('rounded')
                peak = f', peak {gib(r.peak_rss)}' if r.peak_rss else ''
                ui.label(f'{r.elapsed}{peak}, {ago(r.finished or r.started)}').classes('text-xs text-grey-7')
                ui.button(icon='visibility', on_click=lambda r=r, v=v: show(v, r)).props('flat dense').tooltip(
                    'Show'
                )

    def tick():
        now = tuple(
            (v.queue.max_jobs, tuple(map(id, v.queue.jobs)), tuple((id(r), r.status) for r in v.queue.runs.values()))
            for v in views
        )
        if now != state[0]:
            state[0] = now
            live_rows.clear()
            body.refresh()
            n = sum(len(v.queue.jobs) + len(v.queue.live()) for v in views)
            badge.set_text(str(n))
            badge.set_visibility(n > 0)
        used, limit = memory_use()
        set_text(mem, f'Memory {gib(used)} of {gib(limit)}')
        for r, lbl in live_rows:
            set_text(lbl, f'{r.elapsed}, {gib(r.rss)} (peak {gib(r.peak_rss)})')

    with ui.button('Queue', icon='queue').props('flat no-caps color=white'):
        badge = ui.badge(color='accent').props('floating rounded')
        badge.set_visibility(False)
        ui.tooltip(tooltip)
        with ui.menu().classes('p-4').style('width: 640px; max-width: 95vw') as menu:
            with ui.row().classes('w-full justify-end'):
                mem = ui.label().classes('text-xs text-grey-7').tooltip(
                    'Shows the memory in use, as a share of the container limit if it has one, otherwise of the machine'
                )
            with ui.tabs().props('dense no-caps align=left').classes('w-full') as tabs:
                for v in views:
                    ui.tab(v.title)
            with ui.tab_panels(tabs, value=views[0].title).classes('w-full'):
                for v in views:
                    with ui.tab_panel(v.title).classes('p-0 pt-2'):
                        body(v)
    ui.timer(0.5, tick)

