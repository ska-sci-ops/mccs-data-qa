"""observation_log.py: The Observation log page (`observations/`) of the report UI.

Every observation mccs-spider recorded in `<db>/latest.csv`, one row each, in a grid filtered like the Calibration
browser's: search, per-column filters, sort and CSV download. Reloads when a database update rewrites the CSV.
Registered by report_ui.main().
"""

from pathlib import Path

import pandas as pd
from nicegui import run, ui

from mccs_data_qa.reports.ui.calsets import STATE, nav, set_of
from mccs_data_qa.reports.ui.jobs import ago
from mccs_data_qa.reports.ui.report_ui import QUEUE_TIP, TITLE, offer_resume, page_links, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, brand, queue_menu, reviewer_chip


def spider_grid(csv: Path) -> tuple[list[dict], list[dict]]:
    """AG Grid (columns, rows) of a spider CSV, with a column per CSV column, whatever the spider version wrote."""
    df = pd.read_csv(csv, low_memory=False, dtype={'pb-id': str, 'pb_id': str})
    cols = []
    for name in df.columns:
        col = {'field': name, 'headerName': name, 'tooltipField': name, 'width': 130}
        s = df[name]
        if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            col['filter'] = 'agNumberColumnFilter'
        if name == 'UTC Start':
            col |= {'filter': 'agDateColumnFilter', ':filterParams': 'reportUI.dateFilter()', 'sort': 'desc',
                    'width': 190}
        if name == 'Observation ID':
            col |= {'pinned': 'left', 'width': 210}
        cols.append(col)
    # NaN isn't valid JSON: blanks go to the grid as null
    rows = df.astype(object).where(df.notna(), None).to_dict('records')
    for i, r in enumerate(rows):
        r['_id'] = i
    return cols, rows


@ui.page('/observations/')
async def observations_page():
    """Observation log: every row of latest.csv in a filterable, sortable grid."""
    csv = STATE['db'] / 'latest.csv'
    view = {'mtime': None, 'cols': None, 'n': 0}

    def csv_text() -> str:
        if view['mtime']:
            return f'{csv.name}, updated {ago(view["mtime"])} · {view["n"]} observations'
        return f'{csv.name}, loading…' if csv.exists() else ''

    async def reload_if_new():
        """Reload the grid when the database update rewrites latest.csv, keeping its filters and sort."""
        mtime = csv.stat().st_mtime if csv.exists() else None
        if mtime is None or mtime == view['mtime']:  # Gone mid-update: keep the rows shown
            return
        first = view['mtime'] is None
        view['mtime'] = mtime
        try:
            cols, rows = await run.io_bound(spider_grid, csv)
        finally:
            grid.run_grid_method('setGridOption', 'loading', False)  # Don't leave the overlay up on a bad CSV
        if cols != view['cols']:  # New columns only when the spider's changed: resetting them would drop the sort
            view['cols'] = cols
            grid.run_grid_method('setGridOption', 'columnDefs', cols)
        grid.run_grid_method('setGridOption', 'rowData', rows)
        view['n'] = len(rows)
        updated.set_text(csv_text())
        empty.set_visibility(False)
        if not first:
            ui.notify(f'Reloaded {len(rows)} observations')

    report_theme()
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Observation log').classes('text-subtitle1 opacity-80')
        ui.space()
        queue_menu(
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (nav().update(show_tool=r), ui.navigate.to('../jobs/')),
            ),
            QUEUE_TIP,
        )
        page_links('observations/')
        offer_resume()
        reviewer_chip()

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
            search = (
                ui.input(placeholder='Search all columns: an EB, station, mode, source...')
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
                on_click=lambda: grid.run_grid_method('exportDataAsCsv', {'fileName': 'latest.csv'}),
            ).props('flat dense no-caps').tooltip('Download the filtered rows')
            ui.space()
            updated = ui.label(csv_text()).classes('text-xs text-grey-7')
        empty = ui.label(f'No {csv} yet: run Update database on the Calibration browser.').classes('text-orange-9')
        empty.set_visibility(not csv.exists())
        grid = ui.aggrid(
            {
                'columnDefs': [],
                'rowData': [],
                'loading': csv.exists(),
                **GRID_OPTIONS,
                'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'filter': 'agTextColumnFilter', 'floatingFilter': True},
                'suppressFieldDotNotation': True,  # Fields are CSV headers, e.g. 'Duration (s)', not nested paths
                ':getRowId': 'p => String(p.data._id)',
                'pagination': True,
                'paginationPageSize': 50,
                'paginationPageSizeSelector': [25, 50, 100, 500],
            },
            auto_size_columns=False,
        ).classes('ui-grid w-full').style('height: 75vh')
    ui.timer(5.0, reload_if_new)
    await ui.context.client.connected()
    await reload_if_new()
