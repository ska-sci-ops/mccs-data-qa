"""observation_log.py: The Observation log page (`observations/`) of the report UI.

Every observation mccs-spider recorded in `<db>/latest.parquet`, one row each, in a grid filtered like the Calibration
browser's: search, per-column filters, sort and CSV download. The log has tens of thousands of rows, so the grid
pages it from the server (AG Grid's infinite row model): the browser asks for one block of rows at a time, and the
server sorts, filters and searches them (select()). UTC start, Perth local time, Day/Night and LST come
first (mccs-analyse writes the local time and Day/Night into the CSV; they are worked out here for older CSVs).

From `<db>/calibration_sets.parquet`:
- The Set column names the calibration set of an observation: click it to open the set on the Reports page if it is
  converted, else on Browse sets.
- Each correlator sweep has a Convert button: it converts that observation on its own, as a run
  (`mccs-convert-set <set> --obs <observation>`, into run_<date>_<LST>, with _<station> after when the set has other
  observations). The Run column links to the converted run.

Reloads when a database update rewrites the log or the workbook. Registered by report_ui.main().
"""

import json
import operator
import threading
from functools import reduce
from pathlib import Path

import pandas as pd
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from nicegui import app, run, ui

from mccs_data_qa import obslog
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
    sets_file,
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
        'headerTooltip': 'The calibration set of the observation (calibration_sets.parquet): click to open it',
    }


def convert_columns() -> list[dict]:
    """The Convert button of a sweep (report_ui.js's set-grid button), and the run it converted to, as a link."""
    return [
        {'field': '_action', 'headerName': '', 'pinned': 'left', 'width': 120, 'sortable': False, 'filter': False,
         ':cellRenderer': 'p => p.value ? reportUI.action(p) : ""',
         'headerTooltip': 'Convert a correlator sweep on its own, as a run (options: Convert options)'},
        {'field': '_run', 'headerName': 'Run', 'pinned': 'left', 'width': 190, 'cellClass': 'obs-set-link',
         'tooltipField': '_run', 'filter': False, 'sortable': False,  # Worked out per request: not filtered on the server
         'headerTooltip': 'The run the sweep was converted to: click to open it'},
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


def read_log(log: Path) -> pd.DataFrame:
    """The log, with a column per log column whatever the spider version wrote; the FRONT columns first. Its index is
    each row's position."""
    df = add_local_time(obslog.read(log)).reset_index(drop=True)
    return df[[c for c in FRONT if c in df] + [c for c in df.columns if c not in FRONT]]


def grid_columns(df: pd.DataFrame, set_col: bool = False) -> list[dict]:
    """AG Grid column definitions of the log. With set_col, the Set column, Convert button and Run columns first,
    for add_sets() and run_state() to fill in."""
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
    return cols


def grid_rows(df: pd.DataFrame, set_col: bool = False) -> list[dict]:
    """The log's rows as dicts, each with its position as '_id'; with set_col, the keys add_sets() and run_state()
    fill in."""
    # NaN isn't valid JSON: blanks go to the grid as null
    rows = df.astype(object).where(df.notna(), None).to_dict('records')
    for i, r in enumerate(rows):
        r['_id'] = i
        if set_col:
            r |= {'_set': None, '_action': None, '_run': None, '_folder': None}
    return rows


def spider_grid(log: Path, set_col: bool = False) -> tuple[list[dict], list[dict]]:
    """AG Grid (columns, rows) of the log."""
    df = read_log(log)
    return grid_columns(df, set_col), grid_rows(df, set_col)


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


def set_index(sets_path: Path, root: Path) -> tuple[dict, dict[int, Path], dict[int, tuple]]:
    """(obs_sets() map, {set ID: the folder it converts to}, {set ID: (date, observations)}) from the sets file, read
    through the cache the Browse sets page shares."""
    from mccs_data_qa.convert_set import set_folder

    rows, details = _read_sets(sets_path, sets_path.stat().st_mtime)
    folders = {r['set_id']: set_folder(root, r['set_id'], r['date'], r.get('n_obs') == 1) for r in rows}
    info = {r['set_id']: (r['date'], int(r.get('n_obs') or 0)) for r in rows}
    return obs_sets(details), folders, info


CMP = {'equals': operator.eq, 'notEqual': operator.ne, 'lessThan': operator.lt, 'lessThanOrEqual': operator.le,
       'greaterThan': operator.gt, 'greaterThanOrEqual': operator.ge}


def cond_mask(s: pd.Series, f: dict) -> pd.Series:
    """The rows of a column that match one AG Grid filter condition: {filterType: text|number|date, type, filter...}."""
    kind, op = f.get('filterType'), f.get('type')
    if op in ('blank', 'notBlank'):
        blank = s.isna() | (s.astype(str) == '')
        return blank if op == 'blank' else ~blank
    if kind == 'text':
        x, v = s.astype(str).where(s.notna(), '').str.lower(), str(f.get('filter') or '').lower()
        return {
            'contains': lambda: x.str.contains(v, regex=False), 'notContains': lambda: ~x.str.contains(v, regex=False),
            'equals': lambda: x == v, 'notEqual': lambda: x != v,
            'startsWith': lambda: x.str.startswith(v), 'endsWith': lambda: x.str.endswith(v),
        }[op]()
    if kind == 'date':  # By day, as the grid's date filter does
        x = pd.to_datetime(s, errors='coerce', format='mixed').dt.normalize()
        a, b = (pd.Timestamp(f[k]).normalize() if f.get(k) else None for k in ('dateFrom', 'dateTo'))
    else:
        x, a, b = pd.to_numeric(s, errors='coerce'), f.get('filter'), f.get('filterTo')
    return (x >= a) & (x <= b) if op == 'inRange' else CMP[op](x, a)


def col_mask(s: pd.Series, f: dict) -> pd.Series:
    """The rows of a column that match its filter: one condition, or two joined by AND / OR."""
    conds = f.get('conditions') or [c for c in (f.get('condition1'), f.get('condition2')) if c] or [f]
    return reduce(operator.or_ if f.get('operator') == 'OR' else operator.and_, [cond_mask(s, c) for c in conds])


def select(data: dict, q: dict) -> list[int]:
    """Positions of the rows a grid request asks for, in order: those matching the column filters (AG Grid's filter
    model) and every word of the search text, sorted by the sort model [{colId, sort: asc|desc}]."""
    df = data['df']
    mask = pd.Series(True, index=df.index)
    for col, f in (q.get('filter') or {}).items():
        if col in df:
            mask &= col_mask(df[col], f)
    for word in (q.get('quick') or '').lower().split():
        mask &= data['search'].str.contains(word, regex=False)
    df = df[mask]
    sort = [s for s in (q.get('sort') or []) if s['colId'] in df]
    if sort:
        df = df.sort_values([s['colId'] for s in sort], ascending=[s['sort'] == 'asc' for s in sort], na_position='last')
    return df.index.to_list()


def log_key(log: Path, sets_path: Path) -> tuple:
    """What changes when a database update rewrites the log or the sets file."""
    return log, log.stat().st_mtime, sets_path.stat().st_mtime if sets_path.exists() else None


LOG: dict = {'data': None}  # The log as the grid pages it (load_log()), shared by every browser
_LOAD = threading.Lock()


def load_log(log: Path, sets_path: Path, root: Path) -> dict:
    """The log read for paging, again only when a database update rewrites it or the workbook (blocking: run it in a
    worker thread).

    Returns:
        {key, cols (the grid's), df (to filter and sort), rows (one dict each, with its Set and run folder), search
        (each row's text, lower case), folders, info (as set_index()), error (why the Set column is missing)}
    """
    with _LOAD:
        key = log_key(log, sets_path)
        if LOG['data'] and LOG['data']['key'] == key:
            return LOG['data']
        has_sets = sets_path.exists()
        df = read_log(log)
        data = {'key': key, 'cols': grid_columns(df, has_sets), 'df': df, 'rows': grid_rows(df, has_sets),
                'folders': {}, 'info': {}, 'error': None}
        if has_sets:
            try:
                sets, data['folders'], data['info'] = set_index(sets_path, root)
                add_sets(data['rows'], sets, data['info'], root)
            except Exception as err:  # noqa: BLE001  A workbook mid-rewrite: the log is still worth showing
                data['error'] = f'The Set column is missing because {sets_path.name} cannot be read: {err}'
            df['_set'] = pd.array([r['_set'] for r in data['rows']], dtype='Int64')
        text = df.astype(object).where(df.notna(), '').astype(str)
        data['search'] = text.agg(' '.join, axis=1).str.lower()
        LOG['data'] = data
        return data


def log_paths() -> tuple[Path, Path, Path]:
    """The log (latest.parquet, or an old latest.csv until the next database update), the sets file (see
    calsets.sets_file()) and the sets root."""
    return obslog.latest(STATE['db']), sets_file(STATE['db']), STATE['root']


@app.post('/observations/page')
async def observations_block(request: Request):
    """One block of rows for the grid (report_ui.js's obsDatasource): {start, end, sort, filter, quick} in, {rows,
    last} out, last being how many rows match. A sweep's Convert button and run are worked out here, for these rows
    only."""
    q = await request.json()
    log, sets_path, root = log_paths()
    if not log.exists():
        raise HTTPException(404, f'There is no {log}')
    data = await run.io_bound(load_log, log, sets_path, root)
    pos = select(data, q)
    existing = calsets.folder_names(root)
    rows = [r | run_state(r, existing) for r in (data['rows'][i] for i in pos[q['start']:q['end']])]
    return JSONResponse({'rows': rows, 'last': len(pos)})


@ui.page('/observations/')
async def observations_page():
    """Observation log: every row of the log in a filterable, sortable, paged grid; sweeps convert as runs."""
    log, sets_path, root = log_paths()
    view = {'key': None, 'mtime': None, 'cols': None, 'n': 0, 'runs': None, 'quick': ''}
    want = nav().pop('obs_search', None)  # Search text, from the Coverage page
    if CONVERT not in PARSERS:
        load_parser(CONVERT)
    fields, values = form_state(CONVERT, CONVERT_SET_ARGS, app.storage.browser['id'])  # Shared with Browse sets

    def csv_text() -> str:
        if view['mtime']:
            return f'{log.name}, updated {ago(view["mtime"])} · {view["n"]} observations'
        return f'{log.name}, loading…' if log.exists() else ''

    def open_dir(d: Path):
        nav().update(dir=d.parent, set=d)
        ui.navigate.to('../')

    def open_set(set_id: int):
        """Open a set on the Reports page if it is converted, else show it on Browse sets."""
        data = LOG['data']
        folder = data['folders'].get(set_id)
        if folder is not None and (Path(folder) / SET_YAML).exists():
            open_dir(Path(folder))
        elif data['info'].get(set_id, (None, 0))[1] == 1:
            ui.notify('This set has one observation: convert it with its Convert button, as a run')
        else:
            nav()['browse_set'] = set_id  # Browse sets filters to it
            ui.navigate.to('../sets/')

    def run_state_key() -> tuple:
        """What the Convert buttons and Run links depend on: folders on disk, and the conversion jobs."""
        return (calsets.folder_names(root), tuple((d, r.live, r.returncode) for d, r in TOOLS.runs.items()),
                tuple(j.dir for j in TOOLS.jobs))

    def refresh_rows():
        """Ask the server again for the rows shown, keeping the grid's filters, sort and page."""
        view['runs'] = run_state_key()
        grid.run_grid_method('refreshInfiniteCache')

    def check_rows():
        """Refresh the rows shown when a sweep's Convert button or run changed."""
        if view['key'] is not None and run_state_key() != view['runs']:
            refresh_rows()

    def set_datasource():
        """Start the grid's paging from the first page, with the search text: the grid's context carries it to
        obsDatasource."""
        ui.run_javascript(
            f'const g = getElement({grid.id}).api; g.setGridOption("context", {{quick: {json.dumps(view["quick"])}}});'
            'g.setGridOption("datasource", reportUI.obsDatasource());'
        )

    async def warm_rows():
        """Re-read the converted runs' state in a worker thread, so the server finds it cached."""
        if data := LOG['data']:
            await run.io_bound(warm, calsets.warm_sets, root, [Path(r['_folder']) for r in data['rows']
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
            str(r['_set']), f'--xlsx={STATE["db"] / "calibration_sets.xlsx"}', f'--daq-dir={STATE["daq_dir"]}', f'--out-dir={root}',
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
            # The row as the server holds it, with its state now: the grid's copy may predate the last refresh
            row = LOG['data']['rows'][r['_id']]
            await convert(row | run_state(row, calsets.folder_names(root)))
        elif col == '_run' and r.get('_run'):
            open_dir(Path(r['_folder']))

    async def reload_if_new():
        """Reload the grid when the database update rewrites the log or the workbook, keeping its filters and
        sort."""
        nonlocal log
        log = obslog.latest(STATE['db'])
        if not log.exists():  # Gone mid-update: keep the rows shown
            return
        sets = sets_file(STATE['db'])  # The Parquet may have been written since the page opened
        key = log_key(log, sets)
        if key == view['key']:
            return
        first = view['key'] is None
        view['key'] = key
        try:
            data = await run.io_bound(load_log, log, sets, root)
        finally:
            grid.run_grid_method('setGridOption', 'loading', False)  # Don't leave the overlay up on a bad log
        if data['error']:
            ui.notify(data['error'], type='warning')
        if data['cols'] != view['cols']:  # New columns only when the spider's changed: resetting them would drop the sort
            view['cols'] = data['cols']
            grid.run_grid_method('setGridOption', 'columnDefs', data['cols'])
        view['n'], view['mtime'] = len(data['rows']), key[1]
        updated.set_text(csv_text())
        empty.set_visibility(False)
        if first:
            view['runs'] = run_state_key()
            set_datasource()
        else:
            refresh_rows()
            ui.notify(f'Reloaded {view["n"]} observations')

    def search_changed(e):
        view['quick'] = e.value or ''
        if view['key'] is not None:
            set_datasource()

    async def download():
        """The rows the grid is filtered, searched and sorted to, as a CSV."""
        data = LOG['data']
        if not data:
            return
        state = await grid.run_grid_method('getColumnState', timeout=10)
        q = {
            'filter': await grid.run_grid_method('getFilterModel', timeout=10), 'quick': view['quick'],
            'sort': [{'colId': c['colId'], 'sort': c['sort']}
                     for c in sorted((c for c in state if c.get('sort')), key=lambda c: c.get('sortIndex') or 0)],
        }
        out = data['df'].loc[select(data, q), [c['field'] for c in data['cols'] if not c['field'].startswith('_')]]
        ui.download.content(out.to_csv(index=False).encode(), 'latest.csv', 'text/csv')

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
                .props('dense outlined clearable debounce=300')
                .classes('w-96')
            )
            search.on_value_change(search_changed)
            ui.button(
                'Clear filters',
                icon='filter_alt_off',
                on_click=lambda: (search.set_value(''), grid.run_grid_method('setFilterModel', None)),
            ).props('flat dense no-caps')
            ui.button('CSV', icon='download', on_click=download).props('flat dense no-caps').tooltip(
                'Download the filtered rows')
            ui.space()
            updated = ui.label(csv_text()).classes('text-xs text-grey-7')
            with ui.button('Convert options', icon='tune').props('flat dense no-caps'):
                with ui.menu().classes('p-3 w-96'), ui.column().classes('w-full gap-1'):
                    ui.label('mccs-convert-set options').classes('eyebrow')
                    ui.label("Every sweep's Convert button uses these options, here and on Browse sets.").classes(
                        'text-xs text-grey-7')
                    options_form(fields, values)
        empty = ui.label(f'There is no {log} yet: run Update database on the Browse sets page.').classes('text-orange-9')
        empty.set_visibility(not log.exists())
        grid = ui.aggrid(
            {
                'columnDefs': [],
                # Paged from the server: the datasource is set with the columns, once the log is read
                'rowModelType': 'infinite',
                'cacheBlockSize': 100,
                'context': {'quick': ''},
                **GRID_OPTIONS,
                'loading': log.exists(),
                'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'filter': 'agTextColumnFilter', 'floatingFilter': True},
                'suppressFieldDotNotation': True,  # Fields are log headers, e.g. 'Duration (s)', not nested paths
                ':getRowId': 'p => String(p.data._id)',
                'pagination': True,
                'paginationPageSize': 50,
                'paginationPageSizeSelector': [25, 50, 100, 500],
            },
            auto_size_columns=False,
        ).classes('ui-grid w-full').style('height: 75vh')
        grid.on('cellClicked', on_cell)
    ui.timer(5.0, reload_if_new)
    ui.timer(2.0, check_rows)
    ui.timer(WARM_EVERY, warm_rows)
    await ui.context.client.connected()
    if want:
        search.set_value(want)  # Before the first load: the search is on the first request
    await reload_if_new()
