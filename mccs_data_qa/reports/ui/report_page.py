"""report_page: Page template for running report scripts on items (folders) and reviewing their output.

A ReportPage subclass says what an item is, where each task's runs go and what they need, through the hook methods
below; the template lays out the page:

- header: drawer and task toggles, brand and title, the selected item, then header_end(): the Queue menu and
  the reviewer chip;
- left drawer: a folder browser listing items with their state, searchable, and a table of the folder's items;
- task cards, one per Task: status, why it can't run, runs to read, Report/Log/Options/Batch/Run, or a custom body;
- the run shown: a picker of the item's runs, and Item, Log, Report and Files tabs.

Make one instance per page load: `@ui.page('/') def index(): MyPage().build()`.
"""

import asyncio
import itertools
import re
import shlex
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from nicegui import context, run, ui

from mccs_data_qa.reports.ui.argparse_form import PARSER_ERRORS, PARSERS, Field, default_values, missing_required
from mccs_data_qa.reports.ui.disk import WARM_EVERY, refresh_sets, warm
from mccs_data_qa.reports.ui.jobs import RUNNING_ELSEWHERE, Job, JobQueue, Run, ago, cancel_run, gib, module_of
from mccs_data_qa.reports.ui.ui_kit import (
    GRID_OPTIONS,
    STATUS_COLOR,
    LogView,
    QueueView,
    brand,
    confirm,
    download_zip,
    matches,
    options_form,
    queue_menu,
    reviewer,
    reviewer_chip,
    search_input,
    set_text,
    set_tip,
    theme,
    url,
)


DATE = re.compile(r'(\d{4})-(\d{2})-(\d{2})')
GROUP_MIN = 1  # Folders a year, month or day needs to get its own section: 1, so every dated folder is in one


def date_key(name: str, level: int) -> str | None:
    """Name up to the year (level 0), month (1) or day (2) of its first date, e.g. 'set_2025-04'; None if undated."""
    m = DATE.search(name)
    return m and name[: m.start()] + '-'.join(m.groups()[: level + 1])


def date_groups(paths: list[Path], level: int = 0) -> list:
    """Nest sorted folders into (label, count, children) sections by year, then month, then day of their name.

    Every group of GROUP_MIN or more folders becomes a section; smaller ones, and undated folders, stay in place.
    A section holding just one section is replaced by it, so a year all in one month shows only the month.
    """
    out = []
    for key, group in itertools.groupby(paths, lambda p: date_key(p.name, level)):
        group = list(group)
        if key is None or len(group) < GROUP_MIN:
            out += group
            continue
        inner = date_groups(group, level + 1) if level < 2 else group
        out += inner if len(inner) == 1 and isinstance(inner[0], tuple) else [(key, len(group), inner)]
    return out


def flatten(groups: list):
    """The folders of date_groups() output, in order."""
    for g in groups:
        yield from flatten(g[2]) if isinstance(g, tuple) else [g]


@dataclass(frozen=True)
class RunButton:
    """A card button that runs its task on a fixed set of runs, named for picked_dirs(), instead of the picked one."""

    label: str
    icon: str
    names: tuple[str, ...]
    tip: str
    ask: bool = True  # Confirm before overwriting an existing report, as Run does
    batch_default: bool = False  # A batch reads this button's runs on each item unless told otherwise


@dataclass
class Task:
    """A report script on the page, with its card.

    Args:
        picks: Runs the task reads, picked on its card: '' none, 'one', 'optional' (one or none) or 'many'.
        pick_label: Label of that picker.
        indent: Card shown indented under the one before.
        compare: Opens on its comparison page: its Report button reads 'Compare'.
        compare_tip: Tooltip of that button.
        rerun_warn: Warning when a re-run overwrites a report.
        buttons: Run buttons beside Run, each reading its own runs (e.g. delay fit's Fit new and Refit all). A batch
            can read a button's runs on each item instead of the picked ones.
        card: Builds a custom card body instead of the default buttons: card(task, c), where c is the card's
            widgets dict; it must add 'reason', 'run' and 'batch' (see ReportPage.reports()).
    """

    name: str
    script: str
    icon: str
    title: str
    desc: str
    picks: str = ''
    pick_label: str = ''
    indent: bool = False
    compare: bool = False
    compare_tip: str = ''
    rerun_warn: str = ''
    buttons: tuple[RunButton, ...] = ()
    card: Callable | None = None

    @property
    def module(self) -> str:
        return module_of(self.script)


@dataclass(frozen=True)
class ItemState:
    """How an item shows in the folder list: icon colour and tooltip, name tooltip, search text, tasks done."""

    color: str
    icon_tip: str
    label_tip: str
    text: str
    done: tuple[str, ...]


class ReportPage:
    """Template of a report page. Subclasses set the attributes and implement the hooks."""

    title = 'Reports'
    item_tab = 'Item'  # Tab of the selected item
    summary_tab: str | None = None  # Tab of the item's report results (summary_panel()), if a subclass names one
    item_icon = 'dataset'
    items_noun = 'items'  # What the items are called, e.g. 'sets'
    search_placeholder = 'Search: a name'
    no_item_text = 'Select an item from the folder panel.'
    no_tasks_text = 'Select an item to run reports on it.'
    queue_tip = 'Shows the running, queued and recently completed jobs'  # Of the Queue menu button
    labels: dict = {}  # Select labels of the forms, {dest: {choice: label}}
    only_when: dict = {}  # Form fields that apply only for some values of another (argparse_form.hidden_dests())

    def __init__(self, state: dict, queue: JobQueue, tasks: list[Task]):
        """
        Args:
            state (dict): Kept across page loads: 'dir' browsed, 'set' item selected, 'filter' of the folder list,
                and 'show_run', a run to show once (popped).
            queue (JobQueue): Where the tasks run.
            tasks (list): In card order.
        """
        self.state, self.queue = state, queue
        self.tasks = {t.name: t for t in tasks}
        # A run picked on another page, else the latest
        self.view = {'run': state.pop('show_run', None) or queue.latest(), 'state': None, 'loading': False}
        self.cards = {}  # Task name: dict of the card's live widgets
        self.runs = {}  # Run folder: last run on disk, read when first needed by a card
        self.formed = set()  # Cards whose options form is built (on first showing it)
        self.folder_items = {}  # Folder in the folder list: {'item', 'text'}; an item also has its widgets and state
        self.folder_ui = {}  # The folder list's search box ('query') and 'No folders match' label ('none')
        self.folder_groups = {}  # Date section label: {'exp': its expansion, 'paths': every folder under it}
        state.setdefault('open', set())  # Labels of the date sections the user opened, kept across page loads

    # --- Hooks: items ------------------------------------------------------------------------------------------

    def is_item(self, p: Path) -> bool:
        """Whether a folder is an item."""
        raise NotImplementedError

    def item_state(self, p: Path) -> ItemState | None:
        """How a folder shows in the folder list, or None if it isn't an item. Called every tick: cache disk reads."""
        raise NotImplementedError

    def sort_key(self, p: Path):
        """Order of folders in the folder list and batch dialog."""
        return p.name

    def item_panel(self, item: Path):
        """Content of the Item tab."""

    def summary_panel(self, item: Path):
        """Content of the summary tab (see summary_tab)."""

    def table_columns(self) -> list[dict] | None:
        """AG Grid columns of the folder's item table, or None for no table. Rows need a 'folder' field."""
        return None

    def table_row(self, p: Path) -> dict:
        """Table row of an item (called in a worker thread)."""
        raise NotImplementedError

    def save_table_cell(self, p: Path, field: str, value) -> dict:
        """Save an edit of an item's cell in a column marked 'editable', and return the row's fields as stored
        (e.g. cleaned), to show in place of what was typed."""
        raise NotImplementedError

    # Items in the table can be ticked, and its Analyse button passes them to analyse_items()
    can_analyse = False
    analyse_tip = 'Analyse the ticked items'

    async def analyse_items(self, items: list[Path]):
        """Analyse several items ticked in the folder's item table (with can_analyse)."""

    # --- Hooks: tasks and runs ---------------------------------------------------------------------------------

    def form(self, task: Task) -> tuple[list[Field], dict]:
        """Form fields of a task whose parser is loaded (in PARSERS), and their values."""
        raise NotImplementedError

    def form_argv(self, fields: list[Field], values: dict) -> list[str]:
        """A task form's argv."""
        raise NotImplementedError

    def run_dir(self, item: Path, task: Task, values: dict | None) -> Path:
        """Run folder of a task on an item with these form values (None before its form is loaded)."""
        raise NotImplementedError

    def run_for(self, d: Path) -> Run | None:
        """The run in a folder: live, or the last on disk."""
        raise NotImplementedError

    def runs_of(self, item: Path) -> list[Path]:
        """Run folders of an item, for the run picker."""
        return []

    def task_runs(self, item: Path, task: Task) -> list[Path]:
        """Run folders of a task on an item, newest first, for a task whose options choose among several folders
        (e.g. Sun holography's --eep). Empty for a task with one folder."""
        return []

    def run_name(self, d: Path) -> str:
        """Name of a run folder in the run picker, e.g. '<task>/<run>'."""
        return d.name

    def item_of(self, d: Path) -> Path:
        """Item of a run folder."""
        raise NotImplementedError

    def same_run(self, item: Path, r: Run) -> Run | None:
        """The run of another item that matches a run, to keep showing the same report when the item changes."""
        return None

    def has_report(self, d: Path) -> bool:
        return (d / 'index.html').exists()

    def report_mtime(self, d: Path) -> float | None:
        p = d / 'index.html'
        return p.stat().st_mtime if p.exists() else None

    def run_mark(self, task: Task, d: Path) -> tuple[str, str] | None:
        """(chip text, colour) of a task's run's review mark, shown on its card, or None for none."""
        return None

    def unavailable(self, item: Path, task: Task, values: dict) -> str:
        """Why a task can't run on an item with these form values, or ''."""
        return ''

    def warning(self, item: Path, task: Task, values: dict) -> str:
        """A warning about form values that can run but probably shouldn't, or ''."""
        return ''

    def pick_options(self, item: Path, task: Task) -> list[str]:
        """Runs a task can read on an item, by name, for its picker."""
        return []

    def picked_dirs(self, item: Path, names: list[str]) -> list[Path]:
        """Folders of the runs picked by name."""
        return []

    def make_job(self, item: Path, task: Task, argv: list[str], d: Path, picked: list[Path]) -> Job:
        raise NotImplementedError

    def form_error(self, item: Path, task: Task, argv: list[str], picked: list[Path]) -> str:
        """Why the task's argv won't parse, or ''."""
        return ''

    def batch_state(self, item: Path, task: Task, values: dict, names: list[str]) -> tuple[str, bool, str]:
        """(why the task can't be queued on an item in a batch, or ''; whether it overwrites a report there; why
        its report there needs redoing, e.g. the status of its last run if that didn't finish, else '')."""
        return '', self.has_report(self.run_dir(item, task, values)), ''

    def label(self, d: Path) -> str:
        """A run folder, in notifications."""
        return str(d)

    def card_status(self, item: Path, task: Task, d: Path, status: str, color: str) -> tuple[str, str]:
        """Override a card's status badge."""
        return status, color

    def card_extra(self, item: Path, task: Task, c: dict, d: Path):
        """Update a custom card's own widgets, when its state changes."""

    def report_notice(self, r: Run) -> str:
        """A notice above a run's report, or ''."""
        return ''

    def report_toolbar(self, r: Run):
        """Widgets beside a run's report's Open button, e.g. its review mark."""

    def theme(self):
        """Load the page's styles, scripts and colours (see ui_kit.theme())."""
        theme()

    def header_end(self):
        """End of the header, after the selected item: by default the Queue menu and the Reviewer menu."""
        queue_menu(self.queue_views(), self.queue_tip)
        reviewer_chip()

    def queue_views(self) -> list[QueueView]:
        """Queues in the Queue menu."""
        return [QueueView(self.queue, 'Reports', lambda x: self.label(x.dir), self.show)]

    def tick_extra(self):
        """Called every tick, for a subclass's own live widgets."""

    def warm_reads(self, item: Path | None, dirs: list[Path], picked: list[Path], folders: list[Path], shown: Path | None):
        """What tick() reads from disk, read in a worker thread so tick() finds it cached (see disk.warm())."""
        for p in folders:
            self.item_state(p)

    # --- Template --------------------------------------------------------------------------------------------

    @property
    def item(self) -> Path | None:
        return self.state['set']

    def build(self):
        """Lay out the page and start its timers."""
        self.theme()
        with ui.header().classes('items-center gap-2'):
            ui.button(icon='menu', on_click=lambda: drawer.toggle()).props('flat round color=white').tooltip(
                'Show or hide the folder panel'
            )
            ui.button(icon='view_sidebar', on_click=self.toggle_tasks).props('flat round color=white').tooltip(
                'Show or hide the report tasks'
            )
            brand(self.title)
            self.item_title = ui.label().classes('text-subtitle1 opacity-80')
            ui.space()
            self.header_end()
        columns = self.table_columns()
        if columns:
            with ui.dialog() as self.table_dialog, ui.card().style('width: min(1200px, 95vw); max-width: none'):
                with ui.row().classes('w-full items-center no-wrap'):
                    self.table_title = ui.label().classes('text-subtitle1 grow')
                    search_input(self.search_placeholder).classes('w-72').on_value_change(
                        lambda e: self.table.run_grid_method('setGridOption', 'quickFilterText', e.value or '')
                    )
                    if self.can_analyse:
                        self.analyse_btn = ui.button('Analyse', icon='science', on_click=self.analyse_ticked)
                        self.analyse_btn.props('unelevated dense no-caps').tooltip(self.analyse_tip)
                        self.analyse_btn.set_enabled(False)
                    ui.button(icon='close', on_click=self.table_dialog.close).props('flat dense round')
                options = {**GRID_OPTIONS, 'columnDefs': columns, 'rowData': [], ':getRowId': 'p => p.data.folder'}
                if self.can_analyse:
                    # Tick boxes for Analyse; a click elsewhere on the row still opens the item
                    options |= {
                        'rowSelection': {'mode': 'multiRow', 'checkboxes': True, 'headerCheckbox': True,
                                         'selectAll': 'filtered', 'enableClickSelection': False},
                        'selectionColumnDef': {'pinned': 'left', 'width': 50},
                    }
                self.table = ui.aggrid(options, auto_size_columns=False).classes('ui-grid w-full').style(
                    'height: 70vh'
                )
                self.table.on('cellClicked', self.open_from_table)
                self.table.on('cellValueChanged', self.on_table_edit)
                if self.can_analyse:
                    self.table.on('selectionChanged', self.on_table_selection)
        with ui.left_drawer(value=True, bordered=True).props('width=400') as drawer:
            self.folder()
        with ui.splitter(value=34).classes('w-full ui-main') as self.splitter:
            with self.splitter.before, ui.column().classes('w-full pr-4 gap-2') as self.tasks_col:
                with ui.row().classes('w-full items-center no-wrap'):
                    ui.label('Reports').classes('eyebrow grow')
                    ui.button(icon='chevron_left', on_click=self.toggle_tasks).props('flat dense').tooltip(
                        'Hide the report tasks (show again from the header)'
                    )
                self.reports()
            with self.splitter.after, ui.column().classes('w-full pl-4'):
                with ui.row().classes('w-full items-center no-wrap gap-1'):
                    self.run_item = ui.label().classes('text-subtitle1')
                    self.run_pick = (
                        ui.select({}, on_change=lambda e: self.pick_run(e.value))
                        .props('dense borderless options-dense')
                        .classes('text-subtitle1')
                        .on('popup-show', lambda: self.pick_options_update())
                    )
                    self.status_label = ui.label('No run selected').classes('text-subtitle1 text-grey-7 grow ml-2')
                    self.cancel_btn = ui.button(
                        'Cancel', icon='stop', color='negative', on_click=lambda: cancel_run(self.view['run'])
                    ).props('outline dense')
                with ui.tabs(on_change=lambda: self.on_tab_change()).props(
                    'active-color=primary indicator-color=secondary'
                ) as self.tabs:
                    self.t_item = ui.tab(self.item_tab)
                    self.t_summary = ui.tab(self.summary_tab) if self.summary_tab else None
                    self.t_log = ui.tab('Log')
                    self.t_report = ui.tab('Reports')
                    self.t_files = ui.tab('Files')
                with ui.tab_panels(self.tabs, value=self.t_item).classes('w-full'):
                    with ui.tab_panel(self.t_item):
                        self.item_info()
                    if self.t_summary is not None:
                        with ui.tab_panel(self.t_summary):
                            self.item_summary()
                    with ui.tab_panel(self.t_log):
                        self.log = LogView('70vh')
                    with ui.tab_panel(self.t_report):
                        self.report()
                    with ui.tab_panel(self.t_files):
                        self.files()
        self.pick_options_update()
        ui.timer(0.3, self.tick)
        ui.timer(WARM_EVERY, self.warm_tick)
        if self.view['run']:
            self.show(self.view['run'])

    def toggle_tasks(self):
        if self.tasks_col.visible:
            self.view['tasks_width'] = self.splitter.value
        self.tasks_col.set_visibility(not self.tasks_col.visible)
        self.splitter.set_value(self.view.get('tasks_width', 34) if self.tasks_col.visible else 0)

    def refresh_all(self):
        """Rebuild the item panel, the cards and the folder list, after files changed under them."""
        self.item_info.refresh()
        self.refresh_summary()
        self.reports.refresh()
        self.folder.refresh()

    def refresh_summary(self):
        if self.t_summary is not None:
            self.item_summary.refresh()

    # --- Folder browser --------------------------------------------------------------------------------------

    def browse(self, d: Path):
        old = self.item
        same = d in self.folder_items and d.parent == self.state['dir']  # An item in the listed folder: the list stays
        self.state['dir'] = d
        if self.is_item(d):
            # Stay in the parent folder, so the other items are still listed
            self.state['dir'], self.state['set'] = d.parent, d
            self.item_info.refresh()
            self.refresh_summary()
            self.reports.refresh()
            self.follow_item(d)
            # Stay on the summary tab, to step through the items' summaries
            self.tabs.set_value(self.t_summary if self.on_summary_tab() else self.t_item)
            self.pick_options_update()
        if same and self.state['dir'] == d.parent:
            # Move the highlight rather than rebuild the whole list
            if old in self.folder_items:
                self.folder_items[old]['item'].classes(remove='skao-selected')
            self.folder_items[d]['item'].classes(add='skao-selected')
        else:
            self.folder.refresh()

    def open_report(self, item: Path, task: Task):
        self.browse(item)
        # The folder list's icon is shown for any run of the task, not just the one its default options name
        self.show(self.run_for(self.shown_dir(item, task, self.run_dir(item, task, None))), self.t_report)

    async def refresh_folder(self):
        """Read the listed folder's items again (in a thread), then list it again, with any new items."""
        items = list(self.folder_items)
        # Notify through the client captured now: the button that triggered this lives in the folder list, which
        # folder.refresh() rebuilds, so ui.notify() afterwards would find its slot's parent deleted
        client = context.client
        await run.io_bound(refresh_sets, items)
        self.folder.refresh()
        client.notify(f'Read {len(items)} {self.items_noun} again')

    async def show_table(self):
        """Open the folder's item table, its rows read fresh (slow for many items, so in a thread)."""
        d = self.state['dir']
        self.table_title.set_text(f'{self.items_noun.capitalize()} in {d.name or d}')
        self.table.options.update(rowData=[], loading=True)
        self.table.update()
        self.table_dialog.open()
        items = [p for p in d.iterdir() if self.is_item(p)] if d.is_dir() else []
        rows = await run.io_bound(lambda: [self.table_row(p) for p in items])
        self.table.options.update(rowData=rows, loading=False)
        self.table.update()

    async def on_table_selection(self):
        n = len(await self.table.get_selected_rows())
        self.analyse_btn.set_text(f'Analyse ({n})' if n else 'Analyse')
        self.analyse_btn.set_enabled(n > 0)

    async def analyse_ticked(self):
        rows = await self.table.get_selected_rows()
        items = sorted((Path(r['folder']) for r in rows if r.get('folder')), key=self.sort_key)
        if items:
            await self.analyse_items(items)

    def open_from_table(self, e):
        row = e.args.get('data') or {}
        col = e.args.get('colId')
        if col == 'ag-Grid-SelectionColumn' or col in self.table_editable:
            return  # A tick box selects, and an editable cell edits: they don't open the item
        if row.get('folder'):
            self.table_dialog.close()
            self.browse(Path(row['folder']))

    @property
    def table_editable(self) -> set[str]:
        """Fields of the table's editable columns."""
        return {c['field'] for c in self.table_columns() or [] if c.get('editable')}

    def on_table_edit(self, e):
        """Save an edited cell, show the stored value in the row, and update the folder list and item panel."""
        row, field = e.args.get('data') or {}, e.args.get('colId')
        if field not in self.table_editable or not row.get('folder'):
            return
        p = Path(row['folder'])
        try:
            stored = self.save_table_cell(p, field, e.args.get('newValue'))
        except OSError as err:
            ui.notify(f'Not saved: {err}', type='negative')
            stored = {field: e.args.get('oldValue')}  # Put back what is on disk
        self.table.run_grid_method('applyTransaction', {'update': [row | stored]})
        self.paint_folder()
        if p == self.item:
            self.item_info.refresh()

    @ui.refreshable_method
    def folder(self):
        d = self.state['dir']
        self.folder_items.clear()
        self.folder_ui.clear()
        self.folder_groups.clear()
        with ui.row().classes('w-full items-center no-wrap'):
            ui.button(icon='arrow_upward', on_click=lambda: self.browse(d.parent)).props('flat dense').tooltip('Up')
            ui.input('Folder', value=str(d)).classes('grow').on(
                'keydown.enter', lambda e: self.browse(Path(e.sender.value).expanduser())
            )
            ui.button(icon='refresh', on_click=self.refresh_folder).props('flat dense').tooltip(
                f'Read the {self.items_noun} in this folder again, for changes this page has not picked up'
            )
            if self.table_columns():
                ui.button(icon='table_view', on_click=self.show_table).props('flat dense').tooltip(
                    f'Show the {self.items_noun} in this folder as a table'
                )
        # Kept in the state, so refreshing the list or browsing keeps the search
        self.folder_ui['query'] = search_input(self.search_placeholder, self.state['filter']).classes('w-full')
        if not d.is_dir():
            ui.label('Not a folder').classes('text-negative')
            return
        subdirs = sorted((p for p in d.iterdir() if p.is_dir() and not p.name.startswith('.')), key=self.sort_key)
        # Built bare, then filled by paint_folder(), which also updates it in place on state changes.
        # Native title tooltips: hundreds of ui.tooltip components make the drawer slow to draw.
        with ui.list().props('dense separator').classes('w-full'):
            self.folder_rows(date_groups(subdirs))
        self.folder_ui['none'] = ui.label('No folders match').classes('text-xs text-grey-7 q-pa-sm')
        self.folder_ui['query'].on_value_change(self.folder_search)
        self.paint_folder()

    def folder_rows(self, rows: list):
        """Folder list rows, from date_groups(): an item per folder and an expansion per date section."""
        for p in rows:
            if isinstance(p, tuple):
                label, n, children = p
                paths = list(flatten(children))
                if self.item in paths:  # The selected item's sections open, as if the user had opened them
                    self.state['open'].add(label)
                exp = (
                    ui.expansion(f'{label} ({n})', icon='event', value=label in self.state['open'])
                    .props('dense expand-separator')
                    .classes('w-full folder-group')
                    .on_value_change(lambda e, k=label: self.remember_open(k, e.value))
                )
                self.folder_groups[label] = {'exp': exp, 'paths': paths}
                with exp, ui.list().props('dense separator').classes('w-full pl-2'):
                    self.folder_rows(children)
                continue
            is_item = self.item_state(p) is not None
            with ui.item(on_click=lambda p=p: self.browse(p)).classes(
                'skao-selected' if p == self.item else ''
            ) as item:
                w = self.folder_items[p] = {'item': item, 'text': p.name}
                # Quasar's 56px avatar column leaves too little room for the name beside the task icons
                with ui.item_section().props('avatar').style('min-width: 36px'):
                    icon = ui.icon(self.item_icon if is_item else 'folder', color='grey')
                with ui.item_section():
                    # Truncate rather than run under the task icons
                    label = ui.label(p.name).classes('ellipsis w-full')  # Full width, else it keeps its text's width
                if is_item:
                    with ui.item_section().props('side') as side, ui.row().classes('gap-1 no-wrap') as icons:
                        pass
                    w |= {'icon': icon, 'label': label, 'side': side, 'reports': icons, 'state': None}

    def remember_open(self, label: str, value: bool):
        """Keep the sections the user opens or closes, but not those a search opened."""
        if not self.state['filter']:
            (self.state['open'].add if value else self.state['open'].discard)(label)

    def paint_folder(self):
        """Update the folder list's item icons, tooltips and task icons in place, sending only what changed."""
        for p, w in self.folder_items.items():
            st = self.item_state(p) if 'icon' in w else None
            if st is None or st == w['state']:  # Not an item, deleted since (the next browse rebuilds), or unchanged
                continue
            w['state'] = st
            w['icon'].props['color'] = st.color
            set_tip(w['icon'], st.icon_tip)
            set_tip(w['label'], st.label_tip)
            w['text'] = st.text
            w['side'].set_visibility(bool(st.done))
            w['reports'].clear()
            with w['reports']:
                for n in st.done:
                    t = self.tasks[n]
                    i = ui.icon(t.icon, size='xs', color='grey-7').classes('cursor-pointer hover:text-primary')
                    set_tip(i, f'Open the {t.title} report')
                    i.on('click.stop', lambda p=p, t=t: self.open_report(p, t))
        self.folder_search()

    def folder_search(self):
        """Show the folders with every word of the search box. Hides rather than refreshes, so the box keeps its focus."""
        if 'none' not in self.folder_ui:
            return
        self.state['filter'] = self.folder_ui['query'].value or ''
        shown = 0
        for w in self.folder_items.values():
            w['item'].set_visibility(matches(self.state['filter'], w['text']))
            shown += w['item'].visible
        # A section shows while a folder in it does; a search opens it, and clearing the search restores it
        for label, g in self.folder_groups.items():
            g['exp'].set_visibility(any(self.folder_items[p]['item'].visible for p in g['paths']))
            g['exp'].set_value(bool(self.state['filter']) or label in self.state['open'])
        self.folder_ui['none'].set_visibility(bool(self.folder_items) and not shown)

    @ui.refreshable_method
    def item_info(self):
        s = self.item
        self.item_title.set_text(s.name if s else '')
        if s is None:
            ui.label(self.no_item_text)
            return
        self.item_panel(s)

    @ui.refreshable_method
    def item_summary(self):
        if self.item is None:
            ui.label(self.no_item_text)
            return
        self.summary_panel(self.item)

    # --- Task cards ------------------------------------------------------------------------------------------

    def card_dir(self, task: Task) -> Path:
        """Run folder of a card's task with its current options."""
        return self.run_dir(self.item, task, self.form(task)[1] if task.module in PARSERS else None)

    def shown_dir(self, item: Path, task: Task, d: Path) -> Path:
        """Run folder that a task's Report and Log buttons open: `d`, the one its options name, or if that was
        never run, the item's newest other run of the task (e.g. a Sun holography run with another --eep)."""
        if d in self.queue.runs or self.has_report(d) or (d / 'run.json').exists():
            return d
        return next(iter(self.task_runs(item, task)), d)

    def show_task(self, task: Task, tab):
        """Show the card's task's run (see shown_dir()) in a tab."""
        self.show(self.run_for(self.shown_dir(self.item, task, self.card_dir(task))), tab)

    def ensure_form(self, task: Task, box):
        """Build a card's options form the first time it is shown: building them all on every item click is slow."""
        if task.name in self.formed:
            return
        self.formed.add(task.name)
        with box:
            if task.module in PARSERS:
                options_form(*self.form(task), self.labels, self.only_when)
            elif task.module in PARSER_ERRORS:  # E.g. a custom task's script that doesn't import
                ui.label(f'Cannot load the options: {PARSER_ERRORS[task.module]}').classes('text-xs text-negative')
            else:
                ui.label('Loading options...').classes('text-xs')
                self.view['loading'] = True  # tick() rebuilds the cards once the parsers are in

    def options_dialog(self, task: Task, c: dict, title: str):
        """A card's dialog: its options form, why it can't run, and Cancel, Batch and Run; returns its opener."""
        with ui.dialog() as dlg, ui.card().classes('w-[34rem] max-w-full'):
            ui.label(title).classes('text-h6')
            c['run_label'] = ui.label().classes('text-xs font-mono')
            opts = ui.column().classes('w-full gap-1')
            c['reasons'].append(ui.label().classes('text-xs text-orange-9'))
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=dlg.close).props('flat no-caps')
                c['batch'] = ui.button(
                    'Batch', icon='library_add', on_click=lambda: (dlg.close(), self.batch_dialog(task))[1]
                ).props('flat no-caps').tooltip(f'Queue with these options on several {self.items_noun}')
                c['runs'].append(
                    ui.button(on_click=lambda: (dlg.close(), self.on_run(task))[1]).props('unelevated no-caps')
                )
        return lambda: (self.ensure_form(task, opts), dlg.open())

    def picked(self, item: Path, c: dict) -> list[Path]:
        """Folders of the runs picked on a card, or []."""
        sel = c.get('pick')
        if sel is None or not sel.value:
            return []
        return self.picked_dirs(item, sel.value if sel.multiple else [sel.value])

    @ui.refreshable_method
    def reports(self):
        self.cards.clear()
        self.runs.clear()
        self.formed.clear()
        self.view['loading'] = False
        if self.item is None:
            ui.label(self.no_tasks_text).classes('text-grey-7')
            return
        for task in self.tasks.values():
            with ui.card().classes('w-full' + ' ui-indent' * task.indent).props('flat bordered'):
                with ui.row().classes('w-full items-center no-wrap gap-3'):
                    ui.icon(task.icon, size='md', color='primary')
                    with ui.column().classes('grow gap-0'):
                        with ui.row().classes('items-center gap-2'):
                            ui.label(task.title).classes('text-subtitle1')
                            badge = ui.badge().props('rounded')
                            mark = ui.badge().props('rounded text-color=primary')
                        ui.label(task.desc).classes('text-xs text-grey-7')
                c = self.cards[task.name] = {
                    'badge': badge, 'mark': mark, 'pick': None, 'report': None, 'log': None, 'opts': None,
                    'runs': [], 'reasons': [],
                }
                if task.picks:
                    multi = task.picks == 'many'
                    sel = c['pick'] = ui.select([], label=task.pick_label, multiple=multi).classes('w-full')
                    sel.props('use-chips' if multi else 'clearable' if task.picks == 'optional' else '')
                if task.card:
                    task.card(task, c)
                else:
                    self.default_card(task, c)

    def default_card(self, task: Task, c: dict):
        """Report and Log buttons, Options (a dialog with the form, Batch and Run) and Run."""
        open_opts = self.options_dialog(task, c, f'{task.title} options')
        c['reasons'].append(ui.label().classes('text-xs text-orange-9'))
        with ui.row().classes('w-full items-center gap-1'):
            # A task reading several runs opens on its comparison page
            c['report'] = ui.button(
                'Compare' if task.compare else 'Report',
                icon='compare' if task.compare else 'article',
                on_click=lambda: self.show_task(task, self.t_report),
            ).props('flat dense no-caps')
            if task.compare_tip:
                c['report'].tooltip(task.compare_tip)
            c['log'] = ui.button('Log', icon='terminal', on_click=lambda: self.show_task(task, self.t_log)).props(
                'flat dense no-caps'
            )
        with ui.row().classes('w-full items-center gap-1'):
            c['opts'] = ui.button('Options', icon='settings', on_click=open_opts).props(
                'flat dense no-caps color=grey-8'
            )
            ui.space()
            c['runs'].append(ui.button(on_click=lambda: self.on_run(task)).props('unelevated dense no-caps'))
        if task.buttons:
            with ui.row().classes('w-full items-center justify-end gap-1'):
                c['buttons'] = [
                    ui.button(b.label, icon=b.icon, on_click=lambda b=b: self.on_run(task, b))
                    .props('outline dense no-caps').tooltip(b.tip)
                    for b in task.buttons
                ]

    def status_of(self, d: Path) -> tuple:
        """(run, status text, badge colour, busy) of the run in a folder."""
        if d not in self.runs:
            self.runs[d] = Run.load(d, with_log=False)
        r = self.queue.runs.get(d) or self.runs[d]
        pos = self.queue.position(d)
        busy = bool(pos) or (r is not None and (r.live or r.status == RUNNING_ELSEWHERE))
        if pos:
            return r, f'queued #{pos}', STATUS_COLOR['queued'], busy
        if r is not None:
            return r, f'{r.status}, {ago(r.started)}', STATUS_COLOR.get(r.status, 'negative'), busy
        if self.has_report(d):
            return r, 'done', STATUS_COLOR['done'], busy
        return r, 'not run', 'grey-5', busy

    def update_pick(self, item: Path, task: Task, sel):
        """Refresh a card's run picker: runs done, newest first, then those going or queued."""
        options = self.pick_options(item, task)
        if options != sel.options:
            if sel.multiple:
                kept = [v for v in sel.value or [] if v in options]
                sel.set_options(options, value=kept or options)
            else:
                sel.set_options(options, value=sel.value if sel.value in options else None)
        if not sel.multiple and sel.value is None and options and task.picks != 'optional':
            sel.set_value(options[0])

    def update_card(self, item: Path, task: Task, c: dict):
        d = self.card_dir(task)
        r, status, color, busy = self.status_of(d)
        status, color = self.card_status(item, task, d, status, color)
        done = self.has_report(d)
        # Report and Log open another run of the task when the options' own folder was never run
        shown = self.shown_dir(item, task, d)
        if shown != d:
            status, color = f'not run; showing {shown.name}', 'grey-7'
        fields, values = self.form(task) if task.module in PARSERS else ([], {})
        error = PARSER_ERRORS.get(task.module) if task.module not in PARSERS else None
        reason = f'Cannot load its options: {error}' if error else self.unavailable(item, task, values)
        note = reason or self.warning(item, task, values)
        if c['pick']:
            self.update_pick(item, task, c['pick'])
        picked = self.picked(item, c)
        start_now = self.queue.can_start(self.make_job(item, task, [], d, picked))
        # A batch checks each item itself, so it needs only the options and picked runs
        batch_ok = (
            task.module in PARSERS
            and not missing_required(fields, values)
            and (not task.picks or task.picks == 'optional' or bool(picked) or bool(task.buttons))
        )
        enabled = batch_ok and not busy and not reason
        changed = sum(values[f.dest] != v for f, v in zip(fields, default_values(fields).values(), strict=True))
        mark = self.run_mark(task, d) if done and not busy else None
        # A run button is enabled as Run is, without the picked run, when it finds runs to read
        can = task.module in PARSERS and not missing_required(fields, values) and not busy and not reason
        buttons = tuple(can and bool(self.picked_dirs(item, list(b.names))) for b in task.buttons)
        state = (status, color, note, start_now, enabled, batch_ok, done, r is not None, changed, d, mark, buttons, shown)
        if state == c.get('state'):
            return
        c['state'] = state
        c['mark'].set_visibility(mark is not None)
        if mark:
            c['mark'].set_text(mark[0])
            c['mark'].props(f'color={mark[1]}')
        c['badge'].set_text(status)
        c['badge'].props(f'color={color}')
        c['run_label'].set_text(f'Run: {d.name}')
        for label in c['reasons']:
            label.set_text(note)
            label.set_visibility(bool(note))
        for btn in c['runs']:
            if start_now:
                btn.set_text('Re-run' if done else 'Run')
                btn.props(f'icon={"replay" if done else "play_arrow"}')
            else:
                btn.set_text('Queue re-run' if done else 'Queue')
                btn.props('icon=playlist_add')
            btn.set_enabled(enabled)
        c['batch'].set_enabled(batch_ok)
        for btn, on in zip(c.get('buttons', ()), buttons, strict=False):
            btn.set_enabled(on)
        if c['opts']:
            c['report'].set_enabled(self.has_report(shown))
            c['log'].set_enabled(r is not None or shown != d)
            c['opts'].set_text(f'Options ({changed} changed)' if changed else 'Options')
        self.card_extra(item, task, c, d)

    async def confirm_rerun(self, item: Path, task: Task, d: Path) -> bool:
        """Ask before a run overwrites an existing report."""
        return await confirm(
            f'Re-run {task.title} on {item.name}?', 'Re-run', 'replay',
            body=f'This overwrites the existing report in {d.relative_to(item)}/.', warn=task.rerun_warn,
        )

    async def on_run(self, task: Task, button: RunButton | None = None):
        """Queue the card's task on the picked runs, or on a run button's."""
        s = self.item
        d = self.card_dir(task)
        fields, values = self.form(task)
        argv = self.form_argv(fields, values)
        picked = self.picked_dirs(s, list(button.names)) if button else self.picked(s, self.cards[task.name])
        if err := self.form_error(s, task, argv, picked):
            ui.notify(f'Not queued: {err}', type='negative')
            return
        if (button is None or button.ask) and self.has_report(d) and not await self.confirm_rerun(s, task, d):
            return
        job = self.make_job(s, task, argv, d, picked)
        job.by = reviewer()
        r = self.queue.add(job)
        if r:
            self.show(r)
        else:
            ui.notify(f'Queued {self.label(d)} at position {self.queue.position(d)}')

    async def batch_dialog(self, task: Task):
        """Queue a task with the card's options on several items of the selected item's folder, reading runs of the
        picked names, or a run button's runs (e.g. every calibration run), found on each item."""
        s = self.item
        fields, values = self.form(task)
        values = dict(values)  # The options as they are now
        argv = self.form_argv(fields, values)
        sel = self.cards[task.name]['pick']
        picked = [] if sel is None or not sel.value else sel.value if sel.multiple else [sel.value]
        # What each item reads, by radio value: (label, names for picked_dirs())
        modes = {f'button{i}': (f'{b.label}: {b.tip}', list(b.names)) for i, b in enumerate(task.buttons)}
        if picked:
            modes = {'picked': (f'{task.pick_label}: {" ".join(picked)}', picked)} | modes
        default = next((f'button{i}' for i, b in enumerate(task.buttons) if b.batch_default), next(iter(modes), ''))
        names = modes[default][1] if modes else []
        if not task.buttons and (err := self.form_error(s, task, argv, [Path(n) for n in names])):
            ui.notify(f'Not queued: {err}', type='negative')
            return
        items = sorted((p for p in s.parent.iterdir() if self.is_item(p)), key=self.sort_key)
        boxes = {}
        filling = None  # The task reading the items for the runs picked
        with ui.dialog() as dialog, ui.card().classes('w-[40rem] max-w-full'):
            ui.label(f'Batch {task.title}').classes('text-h6')
            d = self.run_dir(s, task, values)
            if d != self.run_dir(s, task, None):  # Named from its options
                ui.label(f'Run: {d.name}').classes('text-xs font-mono')
            ui.label(f'Options on every {self.items_noun.removesuffix("s")}: {shlex.join(argv) or "defaults"}').classes('text-xs font-mono break-all')
            if len(modes) > 1:
                ui.radio({k: label for k, (label, _) in modes.items()}, value=default,
                                on_change=lambda e: start_fill(modes[e.value][1])).props('dense').classes('text-xs')
            elif names:
                ui.label(modes[default][0]).classes('text-xs font-mono')
            with ui.row().classes('w-full items-center gap-1'):
                ui.label(f'{self.items_noun.capitalize()} in {s.parent.name}/').classes('eyebrow grow')
                ui.button('All', on_click=lambda: tick_all(True)).props('flat dense no-caps')
                ui.button('None', on_click=lambda: tick_all(False)).props('flat dense no-caps')
            # Tall list with tight rows, so many items fit on screen at once
            with ui.scroll_area().classes('w-full h-[65vh] border rounded'):
                # Shown at once: the dialog opens before the items' files are read
                with ui.row().classes('items-center gap-2 q-pa-md') as loading:
                    ui.spinner(size='sm')
                    ui.label(f'Reading {len(items)} {self.items_noun}...').classes('text-grey-7')
                listing = ui.column().classes('w-full gap-0')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=lambda: dialog.submit(False)).props('flat no-caps')
                go = ui.button('Queue', icon='playlist_add', on_click=lambda: dialog.submit(True)).props('unelevated no-caps')
                go.set_enabled(False)

        def tick_all(on: bool):
            for b in boxes.values():
                b.value = on

        def count():
            n = sum(b.value for b in boxes.values())
            go.set_text(f'Queue {n} run{"s" * (n != 1)}')
            go.set_enabled(n > 0)

        def read_all(run_names: list[str]) -> list:
            # Latency of the disk, not the CPU, so the items are read side by side
            with ThreadPoolExecutor(max_workers=8) as pool:
                return list(pool.map(lambda p: self.batch_state(p, task, values, run_names), items))

        async def fill(new_names: list[str]):
            """List the items with what a batch reading these runs would do on each."""
            nonlocal names
            names = new_names
            boxes.clear()
            listing.clear()
            loading.set_visibility(True)
            go.set_enabled(False)
            try:
                states = await run.io_bound(read_all, new_names)
            except Exception as err:
                with listing:  # A task has no slot of its own
                    ui.notify(f'Cannot read the {self.items_noun}: {err!r}', type='negative')
                dialog.submit(False)
                return
            loading.set_visibility(False)
            with listing:
                for p, (reason, overwrites, redo) in zip(items, states, strict=True):
                    with ui.row().classes('w-full items-center no-wrap gap-2'):
                        # Ticked if never run, or its report needs redoing; a finished report is kept unless ticked
                        box = ui.checkbox(p.name, value=not reason and (not overwrites or bool(redo)), on_change=lambda: count())
                        box.props('dense').set_enabled(not reason)
                        if not reason:
                            boxes[p] = box
                        note = reason or (f'{redo}: redo' if redo else 're-run (overwrites)' if overwrites else '')
                        # A report needing redoing stands out from a routine re-run
                        tone = 'text-orange-9' if reason else 'text-negative text-weight-bold' if redo else 'text-grey-7'
                        ui.label(note).classes(f'text-xs {tone}')
            count()

        def start_fill(new_names: list[str]):
            """Read the items for these runs, dropping a read still under way for other runs."""
            nonlocal filling
            if filling is not None:
                filling.cancel()
            filling = asyncio.create_task(fill(new_names))

        start_fill(names)
        ok = await dialog
        filling.cancel()  # Cancelled while still reading: the result is dropped
        dialog.delete()
        if not ok:
            return
        n, errors = 0, []
        for p, b in boxes.items():
            # Re-checked, as the queue may have changed while the dialog was open
            if not b.value or self.batch_state(p, task, values, names)[0]:
                continue
            dirs = self.picked_dirs(p, names)
            if err := self.form_error(p, task, argv, dirs):
                errors.append(f'{p.name}: {err}')
                continue
            job = self.make_job(p, task, argv, self.run_dir(p, task, values), dirs)
            job.by = reviewer()
            self.queue.add(job)
            n += 1
        ui.notify(f'Queued {n} {task.title} run{"s" * (n != 1)}')
        if errors:
            ui.notify(f'Not queued: {"; ".join(errors)}', type='negative', multi_line=True)

    # --- The run shown ---------------------------------------------------------------------------------------

    @ui.refreshable_method
    def report(self):
        r = self.view['run']
        path = r.report() if r else None
        if path is None:
            noun = self.items_noun.removesuffix('s')
            ui.label('This run has no report (index.html) yet.' if r else f'There are no reports for this {noun} yet.')
            return
        if notice := self.report_notice(r):
            ui.label(notice).classes('text-xs text-orange-9')
        with ui.row().classes('w-full items-center no-wrap'):
            self.report_toolbar(r)
            ui.space()
            ui.button(icon='open_in_new', on_click=lambda: ui.navigate.to(url(path), new_tab=True)).props(
                'flat dense'
            ).tooltip('Open in a new tab')
        ui.element('iframe').props(f'src="{url(path)}"').classes('w-full').style('height: 78vh; border: 0')

    @ui.refreshable_method
    def files(self):
        r = self.view['run']
        if r and r.dir.is_dir():
            from mccs_data_qa.compress_reports import RUN_EXCLUDE_EXT

            item = self.item_of(r.dir)
            name = f'{item.name}_{self.run_name(r.dir).replace("/", "_")}'
            ui.button(
                'Download run', icon='folder_zip',
                on_click=lambda: download_zip(r.dir, name, item.parent, RUN_EXCLUDE_EXT, self.run_name(r.dir)),
            ).props('flat dense no-caps').tooltip(
                f'Downloads every file below as a zip, less the large data files ({", ".join(RUN_EXCLUDE_EXT)})'
            )
        for p in sorted(r.dir.rglob('*')) if r else []:
            if p.is_file():
                ui.link(p.relative_to(r.dir).as_posix(), url(p), new_tab=True)

    def on_tab_change(self):
        # Opening Reports with no run picked yet shows the item's first report (the calibration summary on a set
        # that has one), rather than an empty tab
        if self.tabs.value in (self.t_report, self.t_report.props['name']) and self.view['run'] is None:
            if self.item is not None and (r := self.default_run(self.item)):
                self.set_run(r)
        self.pick_options_update()

    def default_run(self, item: Path) -> Run | None:
        """The run the Reports tab opens on when none is picked: the first of runs_of() with a report."""
        return next((self.run_for(d) for d in self.runs_of(item) if self.has_report(d)), None)

    def on_summary_tab(self) -> bool:
        return self.t_summary is not None and self.tabs.value in (self.t_summary, self.summary_tab)

    def on_item_tab(self) -> bool:
        """On the item's own tabs (item or summary), rather than a run's."""
        return self.tabs.value in (self.t_item, self.item_tab) or self.on_summary_tab()

    def pick_options_update(self):
        """List the item's summary (the Item tab) and its runs in the run picker."""
        r = self.view['run']
        s = self.item_of(r.dir) if r and not self.on_item_tab() else self.item
        self.run_pick.set_visibility(s is not None)
        self.run_item.set_visibility(s is not None)  # Else it still names an item just deleted
        if s is None:
            return
        self.run_item.set_text(f'{s.name} /')
        runs = [*self.runs_of(s), *([r.dir] if r and self.item_of(r.dir) == s else [])]
        options = {str(s): 'summary'} | {str(d): self.run_name(d) for d in dict.fromkeys(runs)}
        value = str(s) if self.on_item_tab() else (str(r.dir) if r else None)
        # Setting options re-renders the select, which closes its open menu
        if (options, value) != (self.run_pick.options, self.run_pick.value):
            self.run_pick.set_options(options, value=value)

    def pick_run(self, value: str | None):
        if not value:
            return
        d = Path(value)
        if self.is_item(d):
            if not self.on_item_tab():
                self.browse(d)
        elif self.on_item_tab() or self.view['run'] is None or d != self.view['run'].dir:
            self.show(self.run_for(d), None if self.on_item_tab() else self.tabs.value)

    def show(self, r: Run | None, tab=None):
        if r is None:
            ui.notify('It has not been run from the UI yet')
            return
        self.set_run(r)
        self.tabs.set_value(tab or (self.t_report if r.status == 'done' else self.t_log))

    def set_run(self, r: Run | None):
        """Show a run, or none, in the Log, Report and Files tabs."""
        self.view.update(run=r, state=None)
        self.log.show(r)
        if r is None:  # tick() redraws the tabs only while a run is shown
            self.pick_options_update()
            self.report.refresh()
            self.files.refresh()

    def follow_item(self, d: Path):
        """Show the same report of a newly selected item, or none if it has no such report."""
        r = self.view['run']
        if r is None or self.item_of(r.dir) == d:
            return
        self.set_run(self.same_run(d, r))

    def forget(self, gone: Callable[[Path], bool]):
        """Drop the runs in folders whose files were deleted, and stop showing one."""
        for d in [d for d in [*self.queue.runs, *self.runs] if gone(d)]:
            self.queue.runs.pop(d, None)
            self.runs.pop(d, None)
        if self.view['run'] and gone(self.view['run'].dir):
            self.set_run(None)

    # --- Timers ----------------------------------------------------------------------------------------------

    def tick(self):
        s = self.item
        if self.view['loading'] and all(t.module in PARSERS or t.module in PARSER_ERRORS for t in self.tasks.values()):
            self.reports.refresh()
        for name, c in self.cards.items():
            self.update_card(s, self.tasks[name], c)
        self.tick_extra()
        r = self.log.tick(self.queue)  # Switches to a queued re-run of the shown folder once it starts
        if r is not self.view['run']:
            self.view.update(run=r, state=None)
        self.cancel_btn.set_visibility(bool(r and r.live) and not self.on_item_tab())
        self.status_label.set_visibility(not self.on_item_tab())
        if r is None:
            return
        took = f', {"running for" if r.live else "took"} {r.elapsed}' if r.elapsed else ''
        mem = f', {gib(r.rss)} memory' if r.live else ''
        mem += f' (peak {gib(r.peak_rss)})' if r.peak_rss else ''
        set_text(self.status_label, f'{r.status}{took}{mem}')
        # Also watch the report file, as runs started by another process or before a restart
        # never change status here
        state = (r.status, self.report_mtime(r.dir))
        if state != self.view['state']:
            self.view['state'] = state
            self.pick_options_update()
            self.report.refresh()
            self.files.refresh()
            self.paint_folder()

    async def warm_tick(self):
        """Re-read what tick() shows in a worker thread, so tick() finds it cached; then show other processes' changes."""
        s, r = self.item, self.view['run']
        dirs = [self.card_dir(t) for t in self.tasks.values() if t.name in self.cards] if s else []
        picked = [x for c in self.cards.values() for x in self.picked(s, c)] if s else []
        await run.io_bound(warm, self.warm_reads, s, dirs, picked, list(self.folder_items), r.dir if r else None)
        self.paint_folder()
