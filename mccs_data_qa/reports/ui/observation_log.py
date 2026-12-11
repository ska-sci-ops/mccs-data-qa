"""observation_log.py: The Observation log page (`observations/`) of the report UI.

Every observation mccs-spider recorded in `<db>/latest.csv`, one row each, in a grid filtered like the Calibration
browser's: search, per-column filters, sort and CSV download. The Set column, from `<db>/calibration_sets.xlsx`,
names the calibration set an observation belongs to: click it to open the set on the Reports page if it is converted,
else on Browse sets. Reloads when a database update rewrites the CSV or the workbook. Registered by report_ui.main().
"""

from pathlib import Path

import pandas as pd
from nicegui import run, ui

from mccs_data_qa.reports.ui.calsets import SET_YAML, STATE, _read_sets, nav, set_of
from mccs_data_qa.reports.ui.jobs import ago
from mccs_data_qa.reports.ui.report_ui import TITLE, header_nav, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, brand


def obs_sets(details: dict[int, list[dict]]) -> dict:
    """Set ID of each observation, from the workbook's Set Details ({set ID: observation rows}, as load_sets()
    gives them), keyed by (Observation ID, Station ID) and by Observation ID alone where that names one set."""
    out, by_obs = {}, {}
    for set_id, obs in details.items():
        for o in obs:
            oid = o.get('Observation ID')
            if oid is None:
                continue
            out[(oid, str(o.get('Station ID')))] = set_id
            by_obs.setdefault(oid, set()).add(set_id)
    out |= {oid: next(iter(ids)) for oid, ids in by_obs.items() if len(ids) == 1}
    return out


def set_column() -> dict:
    """The Set column: an observation's set, drawn as a link."""
    return {
        'field': '_set', 'headerName': 'Set', 'pinned': 'left', 'width': 125, 'filter': 'agNumberColumnFilter',
        'cellClass': 'obs-set-link',
        'headerTooltip': 'The calibration set of the observation (calibration_sets.xlsx): click to open it',
    }


def spider_grid(csv: Path, set_col: bool = False) -> tuple[list[dict], list[dict]]:
    """AG Grid (columns, rows) of a spider CSV, with a column per CSV column, whatever the spider version wrote.

    With set_col, a Set column first, for add_sets() to fill in.
    """
    df = pd.read_csv(csv, low_memory=False, dtype={'pb-id': str, 'pb_id': str})
    cols = [set_column()] if set_col else []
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
        if set_col:
            r['_set'] = None
    return cols, rows


def add_sets(rows: list[dict], sets: dict):
    """Fill in each row's Set column from obs_sets()'s map (None for an observation in no set)."""
    for r in rows:
        oid = r.get('Observation ID')
        r['_set'] = sets.get((oid, str(r.get('Station ID')))) or sets.get(oid)


def set_index(xlsx: Path, root: Path) -> tuple[dict, dict[int, Path]]:
    """(obs_sets() map, {set ID: the folder it converts to}) from the workbook, read through the cache the Browse
    sets page shares."""
    from mccs_data_qa.convert_set import set_folder

    rows, details = _read_sets(xlsx, xlsx.stat().st_mtime)
    folders = {r['set_id']: set_folder(root, r['set_id'], r['date'], r.get('n_obs') == 1) for r in rows}
    return obs_sets(details), folders


@ui.page('/observations/')
async def observations_page():
    """Observation log: every row of latest.csv in a filterable, sortable grid."""
    csv, xlsx = STATE['db'] / 'latest.csv', STATE['db'] / 'calibration_sets.xlsx'
    view = {'mtime': None, 'cols': None, 'n': 0, 'folders': {}}

    def csv_text() -> str:
        if view['mtime']:
            return f'{csv.name}, updated {ago(view["mtime"][0])} · {view["n"]} observations'
        return f'{csv.name}, loading…' if csv.exists() else ''

    def open_set(set_id: int):
        """Open a set on the Reports page if it is converted, else show it on Browse sets."""
        folder = view['folders'].get(set_id)
        if folder is not None and (Path(folder) / SET_YAML).exists():
            d = Path(folder)
            nav().update(dir=d.parent, set=d)
            ui.navigate.to('../')
        else:
            nav()['browse_set'] = set_id  # Browse sets filters to it
            ui.navigate.to('../sets/')

    def on_cell(e):
        a = e.args
        if a.get('colId') == '_set' and (a.get('data') or {}).get('_set') is not None:
            open_set(a['data']['_set'])

    async def reload_if_new():
        """Reload the grid when the database update rewrites latest.csv or the workbook, keeping its filters and
        sort."""
        mtime = csv.stat().st_mtime if csv.exists() else None
        if mtime is None:  # Gone mid-update: keep the rows shown
            return
        mtime = (mtime, xlsx.stat().st_mtime if xlsx.exists() else None)
        if mtime == view['mtime']:
            return
        first = view['mtime'] is None
        view['mtime'] = mtime
        has_sets = xlsx.exists()
        try:
            cols, rows = await run.io_bound(spider_grid, csv, has_sets)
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
        if has_sets:  # Then the Set column, as the workbook can take several seconds to read the first time
            try:
                sets, view['folders'] = await run.io_bound(set_index, xlsx, STATE['root'])
            except Exception as err:  # noqa: BLE001  A workbook mid-rewrite: the log is still worth showing
                ui.notify(f'No Set column: cannot read {xlsx.name}: {err}', type='warning')
                return
            add_sets(rows, sets)
            grid.run_grid_method('setGridOption', 'rowData', rows)


    report_theme()
    ui.add_css('.ui-grid .obs-set-link { color: var(--q-primary); text-decoration: underline; cursor: pointer; }')
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Observation log').classes('text-subtitle1 opacity-80')
        ui.space()
        header_nav(
            'observations/',
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (nav().update(show_tool=r), ui.navigate.to('../jobs/')),
            ),
        )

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
        empty = ui.label(f'No {csv} yet: run Update database on the Browse sets page.').classes('text-orange-9')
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
        grid.on('cellClicked', on_cell)
    ui.timer(5.0, reload_if_new)
    await ui.context.client.connected()
    await reload_if_new()
