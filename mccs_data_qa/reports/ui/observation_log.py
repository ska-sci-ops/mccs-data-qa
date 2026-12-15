"""observation_log.py: The Observation log page (`observations/`) of the report UI.

Every observation mccs-spider recorded in `<db>/latest.csv`, one row each, in a grid filtered like the Calibration
browser's: search, per-column filters, sort and CSV download. UTC start, Perth local time, Day/Night and LST come
first (mccs-analyse writes the local time and Day/Night into the CSV; they are worked out here for older CSVs).

From `<db>/calibration_sets.xlsx`:
- The Set column names the calibration set of an observation: click it to open the set on the Reports page if it is
  converted, else on Browse sets.
- Each correlator sweep has a Convert button: it converts that observation on its own, as a run
  (`mccs-convert-set <set> --obs <observation>`, into run_<date>_<LST>, with _<station> after when the set has other
  observations). The Run column links to the converted run.

Reloads when a database update rewrites the CSV or the workbook. Registered by report_ui.main().
"""

from pathlib import Path

import pandas as pd
from nicegui import app, run, ui

from mccs_data_qa.analyse import LOCAL_COLS
from mccs_data_qa.reports.ui import calsets
from mccs_data_qa.reports.ui.argparse_form import PARSERS, argv_error, build_argv, form_state, load_parser
from mccs_data_qa.reports.ui.calsets import (
    CONVERT,
    CONVERT_SET_ARGS,
    SET_YAML,
    STATE,
    TOOLS,
    _read_sets,
    convert_dir,
    nav,
    set_disk_state,
    set_of,
)
from mccs_data_qa.reports.ui.disk import WARM_EVERY, warm
from mccs_data_qa.reports.ui.jobs import Job, ago
from mccs_data_qa.reports.ui.report_ui import TITLE, header_nav, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, brand, confirm, options_form, reviewer

# First, after Observation ID: when it was taken
FRONT = ('Observation ID', 'Station ID', 'UTC Start', *LOCAL_COLS, 'LST start (hr)')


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


def convert_columns() -> list[dict]:
    """The Convert button of a sweep (report_ui.js's set-grid button), and the run it converted to, as a link."""
    return [
        {'field': '_action', 'headerName': '', 'pinned': 'left', 'width': 120, 'sortable': False, 'filter': False,
         ':cellRenderer': 'p => p.value ? reportUI.action(p) : ""',
         'headerTooltip': 'Convert a correlator sweep on its own, as a run (options: Convert options)'},
        {'field': '_run', 'headerName': 'Run', 'pinned': 'left', 'width': 190, 'cellClass': 'obs-set-link',
         'tooltipField': '_run', 'headerTooltip': 'The run the sweep was converted to: click to open it'},
    ]


def add_local_time(df: pd.DataFrame) -> pd.DataFrame:
    """Perth local time and Day/Night, worked out from UTC Start for a CSV written before mccs-analyse added them."""
    if all(c in df for c in LOCAL_COLS) or 'UTC Start' not in df:
        return df
    local = pd.to_datetime(df['UTC Start'], errors='coerce') + pd.Timedelta(hours=8)
    df = df.drop(columns=[c for c in LOCAL_COLS if c in df])
    at = df.columns.get_loc('UTC Start') + 1
    df.insert(at, LOCAL_COLS[0], local.dt.strftime('%Y-%m-%d %H:%M:%S'))
    df.insert(at + 1, LOCAL_COLS[1], ((local.dt.hour >= 6) & (local.dt.hour < 18)).map(
        {True: 'Day', False: 'Night'}).where(local.notna()))
    return df


def spider_grid(csv: Path, set_col: bool = False) -> tuple[list[dict], list[dict]]:
    """AG Grid (columns, rows) of a spider CSV, with a column per CSV column, whatever the spider version wrote; the
    FRONT columns first.

    With set_col, the Set column, Convert button and Run columns first, for add_sets() and run_state() to fill in.
    """
    df = add_local_time(pd.read_csv(csv, low_memory=False, dtype={'pb-id': str, 'pb_id': str}))
    df = df[[c for c in FRONT if c in df] + [c for c in df.columns if c not in FRONT]]
    cols = [set_column(), *convert_columns()] if set_col else []
    for name in df.columns:
        col = {'field': name, 'headerName': name, 'tooltipField': name, 'width': 130}
        s = df[name]
        if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            col['filter'] = 'agNumberColumnFilter'
        if name in ('UTC Start', LOCAL_COLS[0]):
            col |= {'filter': 'agDateColumnFilter', ':filterParams': 'reportUI.dateFilter()', 'width': 190}
        if name == 'UTC Start':
            col['sort'] = 'desc'
        if name == LOCAL_COLS[1]:
            col |= {'headerName': 'Day/Night', 'width': 110, ':cellRenderer': 'reportUI.day'}
        if name == 'Observation ID':
            col |= {'pinned': 'left', 'width': 210}
        cols.append(col)
    # NaN isn't valid JSON: blanks go to the grid as null
    rows = df.astype(object).where(df.notna(), None).to_dict('records')
    for i, r in enumerate(rows):
        r['_id'] = i
        if set_col:
            r |= {'_set': None, '_action': None, '_run': None, '_folder': None}
    return cols, rows


def is_sweep(r: dict) -> bool:
    return r.get('Mode') == 'correlator' and r.get('Sub-mode') == 'sweep'


def add_sets(rows: list[dict], sets: dict, info: dict | None = None, root: Path | None = None):
    """Fill in each row's Set column from obs_sets()'s map (None for an observation in no set); with the sets'
    `info` ({set ID: (date, observations)}) and the sets `root`, also the '_folder' a sweep converts to as a run."""
    from mccs_data_qa.convert_set import obs_folder

    for r in rows:
        oid = r.get('Observation ID')
        r['_set'] = sets.get((oid, str(r.get('Station ID')))) or sets.get(oid)
        if info and r['_set'] in info and is_sweep(r):
            date, n_obs = info[r['_set']]
            r['_folder'] = obs_folder(root, r['_set'], date, r.get('Station ID'), n_obs)


def run_state(r: dict, existing: frozenset) -> dict:
    """The Convert button ('_action', as on Browse sets) and converted run ('_run') of a sweep row.

    Args:
        existing: Names of the folders in the sets root, so runs never converted cost no disk reads.
    """
    if not r.get('_folder'):
        return {'_action': None, '_run': None}
    d = Path(r['_folder'])
    conv = convert_dir(d)
    job = TOOLS.runs.get(conv)
    st = {'_action': 'convert', '_run': None}
    if pos := TOOLS.position(conv):
        st['_action'] = f'queued {pos}'
    elif job is not None and job.live:
        st['_action'] = 'running'
    elif str(r.get('on_disk')).lower() == 'false':
        st['_action'] = 'missing'
    if d.name not in existing:
        return st
    disk = set_disk_state(d)
    rc = job.returncode if job is not None else disk['rc']
    if st['_action'] == 'convert' and rc not in (0, None):
        st['_action'] = 'failed'
    if disk['converted']:
        if st['_action'] == 'convert':
            st['_action'] = 'reconvert'
        st['_run'] = d.name
    return st


def set_index(xlsx: Path, root: Path) -> tuple[dict, dict[int, Path], dict[int, tuple]]:
    """(obs_sets() map, {set ID: the folder it converts to}, {set ID: (date, observations)}) from the workbook, read
    through the cache the Browse sets page shares."""
    from mccs_data_qa.convert_set import set_folder

    rows, details = _read_sets(xlsx, xlsx.stat().st_mtime)
    folders = {r['set_id']: set_folder(root, r['set_id'], r['date'], r.get('n_obs') == 1) for r in rows}
    info = {r['set_id']: (r['date'], int(r.get('n_obs') or 0)) for r in rows}
    return obs_sets(details), folders, info


@ui.page('/observations/')
async def observations_page():
    """Observation log: every row of latest.csv in a filterable, sortable grid; sweeps convert as runs."""
    csv, xlsx, root = STATE['db'] / 'latest.csv', STATE['db'] / 'calibration_sets.xlsx', STATE['root']
    view = {'mtime': None, 'cols': None, 'n': 0, 'folders': {}, 'info': {}, 'rows': []}
    want = nav().pop('obs_search', None)  # Search text, from the Coverage page
    if CONVERT not in PARSERS:
        load_parser(CONVERT)
    fields, values = form_state(CONVERT, CONVERT_SET_ARGS, app.storage.browser['id'])  # Shared with Browse sets

    def csv_text() -> str:
        if view['mtime']:
            return f'{csv.name}, updated {ago(view["mtime"][0])} · {view["n"]} observations'
        return f'{csv.name}, loading…' if csv.exists() else ''

    def open_dir(d: Path):
        nav().update(dir=d.parent, set=d)
        ui.navigate.to('../')

    def open_set(set_id: int):
        """Open a set on the Reports page if it is converted, else show it on Browse sets."""
        folder = view['folders'].get(set_id)
        if folder is not None and (Path(folder) / SET_YAML).exists():
            open_dir(Path(folder))
        elif view['info'].get(set_id, (None, 0))[1] == 1:
            ui.notify('This set has one observation: convert it with its Convert button, as a run')
        else:
            nav()['browse_set'] = set_id  # Browse sets filters to it
            ui.navigate.to('../sets/')

    def refresh_rows():
        """Push the sweep rows whose Convert button or run changed, keeping the grid's filters, sort and scroll."""
        existing = calsets.folder_names(root)
        # Only the rows that can have changed: a folder on disk, a job, or a state to clear
        # TOOLS holds a run's convert folder, <run>/reports/convert
        tracked = {str(d.parents[1]) for d in [*TOOLS.runs, *(j.dir for j in TOOLS.jobs)] if len(d.parents) > 1}
        changed = []
        for r in view['rows']:
            f = r.get('_folder')
            if f and (f.rsplit('/', 1)[-1] in existing or f in tracked or r['_action'] not in ('convert', 'missing')):
                st = run_state(r, existing)
                if any(r[k] != v for k, v in st.items()):
                    r.update(st)
                    changed.append(r)
        if changed:
            grid.run_grid_method('applyTransaction', {'update': changed})

    async def warm_rows():
        """Re-read the converted runs' state in a worker thread, so refresh_rows() finds it cached."""
        await run.io_bound(warm, calsets.warm_sets, root, [Path(r['_folder']) for r in view['rows']
                                                          if r.get('_folder')])

    async def convert(r: dict):
        d = Path(r['_folder'])
        action = r.get('_action') or ''
        if action == 'missing':
            ui.notify(f'{r["Observation ID"]} is no longer on the server, so there is nothing to convert')
            return
        if action == 'running' or action.startswith('queued'):
            ui.notify(f'{d.name} is {action}: its log is on the History page')
            return
        if (d / SET_YAML).exists() and not await confirm(
            f'Re-convert {d.name}?', 'Re-convert', 'replay',
            body=f'This rewrites the UVX file and {SET_YAML} in {d}. Its reports are kept.',
        ):
            return
        argv = [
            str(r['_set']), f'--xlsx={xlsx}', f'--daq-dir={STATE["daq_dir"]}', f'--out-dir={root}',
            f'--obs={r["Observation ID"]}', f'--station={r["Station ID"]}', *build_argv(fields, values),
        ]
        if err := argv_error(PARSERS[CONVERT], argv):
            ui.notify(f'Not converted: {err}', type='negative')
            return
        TOOLS.add(Job(convert_dir(d), CONVERT, argv, by=reviewer()))
        ui.notify(f'Converting {r["Observation ID"]} into {d.name}: its log is on the History page')
        refresh_rows()

    async def on_cell(e):
        a = e.args
        r = a.get('data') or {}
        col = a.get('colId')
        if col == '_set' and r.get('_set') is not None:
            open_set(r['_set'])
        elif col == '_action' and r.get('_folder'):
            # The row as the page holds it: the grid's copy may predate the last refresh
            await convert(view['rows'][r['_id']])
        elif col == '_run' and r.get('_run'):
            open_dir(Path(r['_folder']))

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
        view['rows'] = rows
        grid.run_grid_method('setGridOption', 'rowData', rows)
        view['n'] = len(rows)
        updated.set_text(csv_text())
        empty.set_visibility(False)
        if not first:
            ui.notify(f'Reloaded {len(rows)} observations')
        if has_sets:  # Then the Set and Convert columns, as the workbook can take several seconds to read the first time
            try:
                sets, view['folders'], view['info'] = await run.io_bound(set_index, xlsx, root)
            except Exception as err:  # noqa: BLE001  A workbook mid-rewrite: the log is still worth showing
                ui.notify(f'The Set column is missing because {xlsx.name} cannot be read: {err}', type='warning')
                return
            add_sets(rows, sets, view['info'], root)
            existing = calsets.folder_names(root)
            for r in rows:
                r.update(run_state(r, existing))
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
                ui.input(placeholder='Search all columns for an EB, station, mode, source…')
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
            with ui.button('Convert options', icon='tune').props('flat dense no-caps'):
                with ui.menu().classes('p-3 w-96'), ui.column().classes('w-full gap-1'):
                    ui.label('mccs-convert-set options').classes('eyebrow')
                    ui.label("Every sweep's Convert button uses these options, here and on Browse sets.").classes(
                        'text-xs text-grey-7')
                    options_form(fields, values)
        empty = ui.label(f'There is no {csv} yet: run Update database on the Browse sets page.').classes('text-orange-9')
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
    ui.timer(2.0, refresh_rows)
    ui.timer(WARM_EVERY, warm_rows)
    await ui.context.client.connected()
    await reload_if_new()
    if want:
        search.set_value(want)
