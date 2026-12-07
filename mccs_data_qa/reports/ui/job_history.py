"""job_history.py: The Job history page (`jobs/`) of the report UI.

Lists every finished report, conversion and database update, newest first, from jobs.HISTORY
(`<root>/.job_history.jsonl`), in a grid filtered like the Calibration browser's; click one to see its log. Runs from before the history file existed are added with
`python -m mccs_data_qa.reports.ui.jobs --backfill ROOT`. Registered by report_ui.main().
"""

from datetime import datetime
from pathlib import Path

from nicegui import ui

from mccs_data_qa.reports.ui import jobs
from mccs_data_qa.reports.ui.calsets import CONVERT, SPIDER, STATE, run_label, set_of, tool_label
from mccs_data_qa.reports.ui.jobs import Run, gib, history_run, read_history
from mccs_data_qa.reports.ui.report_ui import QUEUE_TIP, TITLE, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, LogView, brand, queue_menu, reviewer_chip, url

COLUMNS = [
    {'field': 'finished', 'headerName': 'Finished', 'width': 150, 'sort': 'desc'},  # 'YYYY-MM-DD HH:MM' sorts as text
    {'field': 'job', 'headerName': 'Job', 'width': 340, 'tooltipField': 'job'},
    {'field': 'status', 'headerName': 'Status', 'width': 130, ':cellRenderer': 'reportUI.jobStatus'},
    {'field': 'took', 'headerName': 'Took', 'width': 100},
    {'field': 'peak', 'headerName': 'Peak memory', 'width': 130},
    # One line per row: the whole command is above the job's log, and the search covers it
    {'field': 'command', 'headerName': 'Command', 'flex': 1, 'minWidth': 300, 'tooltipField': 'command',
     'cellClass': 'font-mono text-xs'},
]


def job_label(r: Run) -> str:
    """'Convert <set>' or 'Update database' for a tool, '<set> / <report>[/<run>]' for a report."""
    if r.script in (CONVERT, SPIDER):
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
        'id': i, 'finished': when, 'job': job_label(r), 'status': r.status, 'took': r.elapsed,
        'peak': gib(r.peak_rss) if r.peak_rss else '', 'command': r.command,
    }


@ui.page('/jobs/')
def jobs_page():
    """Job history: every finished job in a filterable grid; the one clicked opens its log in a dialog."""
    view = {'mtime': -1, 'records': [], 'report': None}  # -1: not read yet, so the first reload clears 'loading'

    def reload_if_new():
        """Reload the rows when a finished job is appended to the history file."""
        path = jobs.HISTORY
        mtime = path.stat().st_mtime if path and path.exists() else None
        if mtime == view['mtime']:
            return
        view['mtime'] = mtime
        view['records'] = read_history(path) if mtime else []
        rows = [history_row(i, rec) for i, rec in enumerate(view['records'])]
        grid.options.update(rowData=rows, loading=False)
        grid.update()
        count.set_text(f'{len(rows)} finished job{"s" * (len(rows) != 1)}')

    def pick(e):
        row = e.args.get('data') or {}
        if 'id' not in row:
            return
        rec = view['records'][row['id']]
        r = history_run(rec)
        on_disk = Run.load(r.dir)
        title.set_text(f'{job_label(r)}: {r.status}')
        view['report'] = r.dir / 'index.html'
        open_report.set_visibility(view['report'].exists())
        # A re-run in the same folder rewrites run.log, so an older entry's log is gone
        if on_disk is None or on_disk.started != r.started:
            note.set_text('Its log has gone: the folder has been re-run or deleted since.' if on_disk or r.dir.exists()
                          else 'Its folder has been deleted.')
            log.show(None)
        else:
            note.set_text('')
            log.show(on_disk)
            log.tick()
        dialog.open()

    report_theme()
    with ui.header().classes('items-center gap-2'):
        ui.button(icon='arrow_back', on_click=lambda: ui.navigate.to('../')).props('flat round color=white').tooltip(
            'Back to the reports'
        )
        brand(TITLE)
        ui.label('Job history').classes('text-subtitle1 opacity-80')
        ui.space()
        queue_menu(
            queue_views(
                lambda r: (STATE.update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (STATE.update(show_tool=r), ui.navigate.to('../sets/')),
            ),
            QUEUE_TIP,
        )
        reviewer_chip()

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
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
        ).classes('ui-grid w-full cursor-pointer').style('height: 78vh')
        grid.on('cellClicked', pick)
    with ui.dialog() as dialog, ui.card().style('width: min(1200px, 95vw); max-width: none'):
        with ui.row().classes('w-full items-center no-wrap'):
            title = ui.label().classes('text-subtitle1 grow')
            open_report = ui.button(
                'Open report', icon='open_in_new',
                on_click=lambda: ui.navigate.to(f'../{url(view["report"])}', new_tab=True),
            ).props('flat dense no-caps')
            ui.button(icon='close', on_click=dialog.close).props('flat dense round')
        note = ui.label().classes('text-orange-9')
        log = LogView('65vh')
    reload_if_new()
    ui.timer(5.0, reload_if_new)
