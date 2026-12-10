"""job_history.py: The Job history page (`jobs/`) of the report UI.

Lists every finished report, or every finished conversion and database update (a toggle swaps them), newest
first, from jobs.HISTORY (`<root>/.job_history.jsonl`), in a grid filtered like the Calibration browser's; click one
to see its log below. The log panel also follows a running or queued conversion or database update, picked from the
Queue menu or the Calibration browser. Runs from before the history file existed are added with
`python -m mccs_data_qa.reports.ui.jobs --backfill ROOT`. Registered by report_ui.main().
"""

from datetime import datetime
from pathlib import Path

from nicegui import ui

from mccs_data_qa.reports.ui import jobs
from mccs_data_qa.reports.ui.calsets import CONVERT, SPIDER, TOOLS, nav, run_label, set_of, tool_label
from mccs_data_qa.reports.ui.jobs import Run, gib, history_run, read_history
from mccs_data_qa.reports.ui.report_ui import QUEUE_TIP, TITLE, offer_resume, page_links, queue_views, report_theme, tool_status
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, LogView, brand, queue_menu, reviewer_chip, url

COLUMNS = [
    {'field': 'finished', 'headerName': 'Finished', 'width': 150, 'sort': 'desc'},  # 'YYYY-MM-DD HH:MM' sorts as text
    {'field': 'job', 'headerName': 'Job', 'width': 340, 'tooltipField': 'job'},
    {'field': 'status', 'headerName': 'Status', 'width': 130, ':cellRenderer': 'reportUI.jobStatus'},
    {'field': 'by', 'headerName': 'By', 'width': 80, 'headerTooltip': 'Who queued it (their reviewer initials)'},
    {'field': 'took', 'headerName': 'Took', 'width': 100},
    {'field': 'peak', 'headerName': 'Peak memory', 'width': 130},
    # One line per row: the whole command is above the job's log, and the search covers it
    {'field': 'command', 'headerName': 'Command', 'flex': 1, 'minWidth': 300, 'tooltipField': 'command',
     'cellClass': 'font-mono text-xs'},
]


KINDS = {'report': 'Reports', 'tool': 'Conversions & database'}  # The grid's toggle


def is_tool(r: Run) -> bool:
    """Whether a run is a conversion or database update, not a report."""
    return r.script in (CONVERT, SPIDER)


def job_label(r: Run) -> str:
    """'Convert <set>' or 'Update database' for a tool, '<set> / <report>[/<run>]' for a report."""
    if is_tool(r):
        return tool_label(r)
    try:
        return run_label(r.dir)
    except StopIteration:  # Not in a set's reports folder
        return str(r.dir)


def history_row(i: int, rec: dict) -> dict:
    """A table row of a history record."""
    r = history_run(rec)
    when = datetime.fromtimestamp(r.finished or r.started).strftime('%Y-%m-%d %H:%M')
    return {
        'id': i, 'kind': 'tool' if is_tool(r) else 'report', 'finished': when, 'job': job_label(r), 'status': r.status, 'by': r.by, 'took': r.elapsed,
        'peak': gib(r.peak_rss) if r.peak_rss else '', 'command': r.command,
    }


@ui.page('/jobs/')
def jobs_page():
    """Job history: finished reports, or conversions and database updates, in a filterable grid; the one clicked, or
    a conversion or database update picked from the Queue menu, shows its log below."""
    shown = nav().pop('show_tool', None)  # Picked in another page's Queue menu or the Calibration browser
    # mtime -1: not read yet, so the first reload clears 'loading'. live: the log follows TOOLS (a picked tool run)
    view = {'mtime': -1, 'records': [], 'rows': [], 'kind': 'tool' if shown else 'report', 'live': False}

    def show_rows():
        """Push the rows of the toggle's kind, keeping the grid's filters and sort."""
        rows = [r for r in view['rows'] if r['kind'] == view['kind']]
        grid.options.update(rowData=rows, loading=False)
        grid.update()
        noun = 'report' if view['kind'] == 'report' else 'conversion or database update'
        count.set_text(f'{len(rows)} finished {noun}{"s" * (len(rows) != 1)}')

    def reload_if_new():
        """Reload the rows when a finished job is appended to the history file."""
        path = jobs.HISTORY
        mtime = path.stat().st_mtime if path and path.exists() else None
        if mtime == view['mtime']:
            return
        view['mtime'] = mtime
        view['records'] = read_history(path) if mtime else []
        view['rows'] = [history_row(i, rec) for i, rec in enumerate(view['records'])]
        show_rows()

    def on_kind(e):
        view['kind'] = e.value
        show_rows()

    def show_report_button(d: Path):
        view['report'] = d / 'index.html'
        open_report.set_visibility(view['report'].exists())

    def show_live(r: Run):
        """Follow a running, queued or just-finished conversion or database update."""
        view['live'] = True
        if view['kind'] != 'tool':
            kind.set_value('tool')
        note.set_text('')
        show_report_button(r.dir)
        log.show(r)
        tick()

    def pick(e):
        row = e.args.get('data') or {}
        if 'id' not in row:
            return
        view['live'] = False
        r = history_run(view['records'][row['id']])
        on_disk = Run.load(r.dir)
        title.set_text(f'{job_label(r)}: {r.status}')
        show_report_button(r.dir)
        # A re-run in the same folder rewrites run.log, so an older entry's log is gone
        if on_disk is None or on_disk.started != r.started:
            note.set_text('Its log has gone: the folder has been re-run or deleted since.' if on_disk or r.dir.exists()
                          else 'Its folder has been deleted.')
            log.show(None)
        else:
            note.set_text('')
            log.show(on_disk)
            log.tick()

    def tick():
        if not view['live']:
            return
        r = log.tick(TOOLS)  # Switches to the run once a queued job starts
        if r is not None:
            status, _ = tool_status(r)
            took = f', {"running for" if r.live else "took"} {r.elapsed}' if r.elapsed else ''
            title.set_text(f'{job_label(r)}: {status}{took}')

    report_theme()
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Job history').classes('text-subtitle1 opacity-80')
        ui.space()
        queue_menu(
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                show_live,
            ),
            QUEUE_TIP,
        )
        page_links('jobs/')
        offer_resume()
        reviewer_chip()

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
            kind = ui.toggle(KINDS, value=view['kind'], on_change=on_kind).props('no-caps dense unelevated')
            search = (
                ui.input(placeholder='Search all columns: a set, report, status or option')
                .props('dense outlined clearable')
                .classes('w-96')
            )
            search.on_value_change(lambda e: grid.run_grid_method('setGridOption', 'quickFilterText', e.value or ''))
            ui.button(
                'Clear filters',
                icon='filter_alt_off',
                on_click=lambda: (search.set_value(''), grid.run_grid_method('setFilterModel', None)),
            ).props('flat dense no-caps')
            ui.button(
                'CSV',
                icon='download',
                on_click=lambda: grid.run_grid_method('exportDataAsCsv', {'fileName': 'job_history.csv'}),
            ).props('flat dense no-caps').tooltip('Download the filtered rows')
            ui.space()
            count = ui.label().classes('text-xs text-grey-7')
        grid = ui.aggrid(
            {
                'columnDefs': COLUMNS,
                'rowData': [],
                'loading': True,
                **GRID_OPTIONS,
                'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'filter': 'agTextColumnFilter', 'floatingFilter': True},
                ':getRowId': 'p => String(p.data.id)',
                'pagination': True,
                'paginationPageSize': 50,
                'paginationPageSizeSelector': [25, 50, 100, 500],
            },
            auto_size_columns=False,
        ).classes('ui-grid w-full cursor-pointer').style('height: 45vh')
        grid.on('cellClicked', pick)
        with ui.card().props('flat bordered').classes('w-full'):
            with ui.row().classes('w-full items-center no-wrap'):
                ui.label('Job log').classes('eyebrow grow')
                open_report = ui.button(
                    'Open report', icon='open_in_new',
                    on_click=lambda: ui.navigate.to(f'../{url(view["report"])}', new_tab=True),
                ).props('flat dense no-caps')
                open_report.set_visibility(False)
            title = ui.label('Click a job, or pick a running one from Queue, to see its log.').classes('text-subtitle1')
            note = ui.label().classes('text-orange-9')
            log = LogView('35vh')
    reload_if_new()
    if shown:
        show_live(shown)
    ui.timer(1.0, tick)
    ui.timer(5.0, reload_if_new)
