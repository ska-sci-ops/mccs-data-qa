"""job_history.py: The Job history page (`jobs/`) of the report UI.

Lists every finished report, conversion and database update, newest first, from jobs.HISTORY
(`<root>/.job_history.jsonl`); click one to see its log. Runs from before the history file existed are added with
`python -m mccs_data_qa.reports.ui.jobs --backfill ROOT`. Registered by report_ui.main().
"""

from datetime import datetime
from pathlib import Path

from nicegui import ui

from mccs_data_qa.reports.ui import jobs
from mccs_data_qa.reports.ui.calsets import CONVERT, SPIDER, STATE, run_label, set_of, tool_label
from mccs_data_qa.reports.ui.jobs import Run, gib, history_run, read_history
from mccs_data_qa.reports.ui.report_ui import QUEUE_TIP, TITLE, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import LogView, brand, queue_menu, reviewer_chip, search_input, url

COLUMNS = [
    {'name': 'finished', 'label': 'Finished', 'field': 'finished', 'align': 'left', 'sortable': True},
    {'name': 'job', 'label': 'Job', 'field': 'job', 'align': 'left', 'sortable': True},
    {'name': 'status', 'label': 'Status', 'field': 'status', 'align': 'left', 'sortable': True},
    {'name': 'took', 'label': 'Took', 'field': 'took', 'align': 'left'},
    {'name': 'peak', 'label': 'Peak memory', 'field': 'peak', 'align': 'left'},
    {'name': 'command', 'label': 'Command', 'field': 'command', 'align': 'left',
     # One line per row: the whole command is above the log of the job clicked, and the search covers it
     'classes': 'font-mono text-xs', 'style': 'max-width: 40rem; overflow: hidden; text-overflow: ellipsis'},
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
    """Job history: every finished job in a searchable table, and the log of the one clicked."""
    view = {'mtime': None, 'records': [], 'report': None}

    def reload_if_new():
        """Reload the rows when a finished job is appended to the history file."""
        path = jobs.HISTORY
        mtime = path.stat().st_mtime if path and path.exists() else None
        if mtime == view['mtime']:
            return
        view['mtime'] = mtime
        view['records'] = read_history(path) if mtime else []
        table.rows = [history_row(i, rec) for i, rec in enumerate(view['records'])]
        count.set_text(f'{len(table.rows)} finished job{"s" * (len(table.rows) != 1)}')

    def pick(e):
        rec = view['records'][e.args[1]['id']]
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
            box = search_input('Search: a set, report, status or option').classes('w-96')
            ui.space()
            count = ui.label().classes('text-xs text-grey-7')
        table = (
            ui.table(columns=COLUMNS, rows=[], pagination={'rowsPerPage': 50, 'sortBy': 'finished', 'descending': True})
            .props('dense flat bordered')
            .classes('w-full')
            .bind_filter_from(box, 'value')
        )
        table.on('rowClick', pick)
        with ui.card().props('flat bordered').classes('w-full'):
            with ui.row().classes('w-full items-center'):
                title = ui.label('Click a job to see its log').classes('text-subtitle1 grow')
                open_report = ui.button(
                    'Open report', icon='open_in_new',
                    on_click=lambda: ui.navigate.to(f'../{url(view["report"])}', new_tab=True),
                ).props('flat dense no-caps')
                open_report.set_visibility(False)
            note = ui.label().classes('text-orange-9')
            log = LogView('40vh')
    reload_if_new()
    ui.timer(5.0, reload_if_new)
