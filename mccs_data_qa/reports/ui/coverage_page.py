"""coverage_page.py: The Coverage page (`coverage/`) of the report UI: which sweeps we have, and which to convert.

From `<db>/latest.csv` (mccs_data_qa/coverage.py), between a start and an end date, for the stations picked:
- Every set at its UTC date and LST: converted, not converted, or failed QA. Click one to open it.
- Successful sweeps per LST hour, by day and night (AWST), and failed ones.
- Successful sweeps per month and station.
- Sets still on the server but not converted here, oldest first.
- Data volume by mode.

Reloads when a database update rewrites the CSV. Registered by report_ui.main().
"""

from pathlib import Path

import pandas as pd
from nicegui import run, ui

from mccs_data_qa import analyse, coverage
from mccs_data_qa.reports.ui import events_overlay as eo
from mccs_data_qa.reports.ui.calsets import SET_YAML, STATE, nav, set_of
from mccs_data_qa.reports.ui.jobs import ago
from mccs_data_qa.reports.ui.report_ui import HERE, TITLE, header_nav, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, KIT_CSS, brand, theme_colors

_CACHE: dict = {'mtime': None, 'df': None}  # latest.csv with derived columns, shared by every browser


def read_log(csv: Path) -> pd.DataFrame:
    """latest.csv with analyse.py's derived columns, read again only when it changes."""
    mtime = csv.stat().st_mtime
    if mtime != _CACHE['mtime']:
        _CACHE.update(df=coverage.read_log(csv), mtime=mtime)
    return _CACHE['df']


def build(csv: Path, root: Path, start, end, stations, runs: bool) -> dict:
    """Everything the page shows, for a date range and stations (in a worker thread)."""
    df = read_log(csv)
    sw = coverage.sweeps(df, start, end, stations)
    sets = coverage.set_table(sw, root)
    t = pd.to_datetime(df['UTC Start'], errors='coerce')
    keep = t.notna()
    if start:
        keep &= t >= pd.Timestamp(start).normalize()
    if end:
        keep &= t < pd.Timestamp(end).normalize() + pd.Timedelta(days=1)
    vol = analyse.volume_summary(df[keep]) if keep.any() else pd.DataFrame()
    return {
        'n_sweeps': len(sw),
        'sets': sets if runs else sets[sets['Observations'] > 1],
        'n_sets': int((sets['Observations'] > 1).sum()),
        'n_runs': int((sets['Observations'] == 1).sum()),
        'hist': coverage.lst_hist(sw),
        'monthly': coverage.monthly(sw),
        'todo': coverage.not_converted(sets),
        'volume': vol,
        'stations': coverage.stations(df),
    }


def records(df: pd.DataFrame) -> list[dict]:
    """JSON-safe grid rows: NaN as null, times as 'yyyy-mm-dd hh:mm'."""
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[c]):
            out[c] = out[c].dt.strftime('%Y-%m-%d %H:%M')
    return out.astype(object).where(out.notna(), None).to_dict('records')


def set_map_options(sets: pd.DataFrame, colors: dict) -> dict:
    """ECharts scatter of the sets: UTC date across, LST up, coloured by state, sized by stations."""
    state = pd.Series('Not converted', index=sets.index)
    state[sets['Status'] == 'FAILED'] = 'Failed QA'
    state[sets['converted']] = 'Converted'
    series = []
    for name, color in (('Converted', colors['qa_pass']), ('Not converted', '#7a9cc6'), ('Failed QA', colors['qa_fail'])):
        s = sets[state == name]
        series.append({
            'type': 'scatter', 'name': name, 'itemStyle': {'color': color, 'opacity': 0.8},
            'symbolSize': 6,
            'data': [{'value': [pd.Timestamp(r['UTC Time']).isoformat(), float(r['LST (hr)']),
                                int(r['Observations'])],
                      'name': str(r['Set ID'])}
                     for _, r in s.iterrows() if pd.notna(r['UTC Time'])],
        })
    return {
        'animation': False,
        'grid': {'left': 50, 'right': 20, 'top': 40, 'bottom': 70},
        'legend': {'top': 0},
        'tooltip': {'trigger': 'item', ':formatter': 'p => `${p.name}<br>${p.value[0].slice(0, 16)} UTC<br>'
                                                     'LST ${p.value[1]} h, ${p.value[2]} obs`'},
        'xAxis': {'type': 'time'},
        'yAxis': {'type': 'value', 'name': 'LST (h)', 'min': 0, 'max': 24, 'interval': 3},
        'dataZoom': [{'type': 'slider', 'xAxisIndex': 0, 'bottom': 10}, {'type': 'inside', 'xAxisIndex': 0}],
        'series': series,
    }


def hist_options(h: pd.DataFrame, colors: dict) -> dict:
    """ECharts stacked bars of sweeps per LST hour: Night, Day, Failed."""
    return {
        'animation': False,
        'grid': {'left': 50, 'right': 20, 'top': 40, 'bottom': 40},
        'legend': {'top': 0},
        'tooltip': {'trigger': 'axis'},
        'xAxis': {'type': 'category', 'data': [str(i) for i in h.index], 'name': 'LST hour', 'nameLocation': 'middle',
                  'nameGap': 25},
        'yAxis': {'type': 'value', 'name': 'Sweeps'},
        'series': [{'type': 'bar', 'stack': 'all', 'name': k, 'data': [int(v) for v in h[k]],
                    'itemStyle': {'color': c}}
                   for k, c in (('Night', '#3b5b92'), ('Day', '#e3b448'), ('Failed', colors['qa_fail']))],
    }


@ui.page('/coverage/')
async def coverage_page():
    """Coverage: sweeps by date, LST and station, and what is left to convert."""
    csv, root = STATE['db'] / 'latest.csv', STATE['root']
    c = theme_colors(KIT_CSS, HERE / 'report_ui.css')
    colors = {'qa_pass': c['qa_pass'], 'qa_fail': c['qa_fail']}
    view = {'mtime': None, 'start': None, 'end': None, 'stations': [], 'runs': False, 'data': None, 'busy': False,
            'again': False}

    def open_set(set_id: int):
        """Open a set on Reports if it is converted; else a set on Browse sets, or a run on the Observation log,
        where it can be converted."""
        sets = view['data']['sets'] if view['data'] else pd.DataFrame()
        row = sets[sets['Set ID'] == set_id]
        if row.empty:
            return
        r = row.iloc[0]
        d = Path(r['folder'])
        if (d / SET_YAML).exists():
            nav().update(dir=d.parent, set=d)
            ui.navigate.to('../')
        elif r['Observations'] > 1:
            nav()['browse_set'] = int(set_id)
            ui.navigate.to('../sets/')
        else:
            nav()['obs_search'] = str(set_id)
            ui.navigate.to('../observations/')

    async def refresh(force: bool = False):
        """Rebuild everything for the current filters; reload when the CSV changes."""
        if not csv.exists():
            return
        mtime = csv.stat().st_mtime
        if mtime == view['mtime'] and not force:
            return
        if view['busy']:
            view['again'] = True
            return
        view['busy'] = True
        spinner.set_visibility(True)
        try:
            data = await run.io_bound(build, csv, root, view['start'], view['end'], view['stations'], view['runs'])
        finally:
            view['busy'] = False
            spinner.set_visibility(False)
        view['mtime'], view['data'] = mtime, data
        station_pick.set_options(data['stations'], value=view['stations'])
        summary.set_text(
            f'{csv.name}, updated {ago(mtime)} · {data["n_sweeps"]} sweeps in {data["n_sets"]} sets and '
            f'{data["n_runs"]} single-station runs'
        )
        charts.refresh()
        todo = data['todo'][['Set ID', 'UTC Time', 'LST (hr)', 'Day/Night (AWST)', 'Observations', 'Stations', 'Status',
                             'On disk']]
        # Through the grid's API: replacing grid.options and calling update() doesn't reliably reach the browser
        todo_grid.run_grid_method('setGridOption', 'rowData', records(todo))
        todo_label.set_text(f'{len(data["todo"])} sets')
        tables.refresh()
        if view['again']:
            view['again'] = False
            await refresh(force=True)

    async def set_filter(**kw):
        start, end = kw.get('start', view['start']), kw.get('end', view['end'])
        if start and end and start > end:
            ui.notify('The start date is after the end date', type='warning')
            return
        view.update(kw)
        await refresh(force=True)

    @ui.refreshable
    def charts():
        data = view['data']
        if data is None:
            return
        with ui.row().classes('w-full no-wrap gap-4'):
            with ui.card().classes('w-3/5'):
                ui.label('Sets by date and LST').classes('text-subtitle1')
                ui.label('Click a set to open it: on Reports if converted, otherwise where it can be converted').classes(
                    'text-xs text-grey-7')
                sets = data['sets']
                marks = eo.time_series(eo.station_events(STATE['db'], view['stations'] or None),
                                       sets['UTC Time'].min() if len(sets) else None,
                                       sets['UTC Time'].max() if len(sets) else None)
                ui.echart(eo.add(set_map_options(sets, colors), marks),
                          on_point_click=lambda e: None if eo.is_event(e) else open_set(int(e.name))).classes(
                    'w-full').style('height: 420px')
            with ui.card().classes('grow'):
                ui.label('Sweeps per LST hour').classes('text-subtitle1')
                ui.label('Shows the successful sweeps by day and night (AWST), and the failed ones').classes(
                    'text-xs text-grey-7')
                ui.echart(hist_options(data['hist'], colors)).classes('w-full').style('height: 420px')

    @ui.refreshable
    def tables():
        data = view['data']
        if data is None:
            return
        with ui.row().classes('w-full no-wrap items-start gap-4'):
            with ui.card().classes('w-1/2'):
                ui.label('Successful sweeps per month').classes('text-subtitle1')
                m = data['monthly'].reset_index()
                cols = [{'field': 'Month', 'headerName': 'Month', 'pinned': 'left', 'width': 95, 'sort': 'desc'}]
                cols += [{'field': k, 'headerName': k, 'width': 78 if k != 'Total' else 85,
                          'type': 'numericColumn'} for k in m.columns if k != 'Month']
                ui.aggrid({'columnDefs': cols, 'rowData': records(m), **GRID_OPTIONS,
                           'suppressFieldDotNotation': True},
                          auto_size_columns=False).classes('ui-grid w-full').style('height: 320px')
            with ui.card().classes('grow'):
                ui.label('Data volume by mode').classes('text-subtitle1')
                v = data['volume']
                cols = [
                    {'field': 'Mode', 'headerName': 'Mode', 'width': 150},
                    {'field': 'Sub-mode', 'headerName': 'Sub-mode', 'width': 120},
                    {'field': 'Observation Count', 'headerName': 'Observations', 'width': 120,
                     'type': 'numericColumn'},
                    {'field': 'Total Size (MB)', 'headerName': 'Size (GB)', 'width': 110, 'type': 'numericColumn',
                     ':valueFormatter': 'p => p.value == null ? "" : (p.value / 1024).toFixed(1)'},
                    {'field': 'Share of Total', 'headerName': 'Share', 'width': 90, 'type': 'numericColumn',
                     ':valueFormatter': 'p => p.value == null ? "" : (100 * p.value).toFixed(1) + "%"'},
                    {'field': 'QA Failed Count', 'headerName': 'QA failed', 'width': 100, 'type': 'numericColumn'},
                ]
                ui.aggrid({'columnDefs': cols, 'rowData': records(v) if len(v) else [], **GRID_OPTIONS,
                           'suppressFieldDotNotation': True},
                          auto_size_columns=False).classes('ui-grid w-full').style('height: 320px')

    report_theme()
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Coverage').classes('text-subtitle1 opacity-80')
        ui.space()
        header_nav(
            'coverage/',
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (nav().update(show_tool=r), ui.navigate.to('../jobs/')),
            ),
        )

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
            tip = 'Limits the sweeps to these UTC dates, both ends included; leave it blank for no limit'
            ui.input('From', on_change=lambda e: set_filter(start=e.value or None)).props(
                'type=date dense outlined clearable stack-label').classes('w-40').tooltip(tip)
            ui.input('To', on_change=lambda e: set_filter(end=e.value or None)).props(
                'type=date dense outlined clearable stack-label').classes('w-40').tooltip(tip)
            station_pick = ui.select([], label='Stations (all if none)', multiple=True, clearable=True,
                                     on_change=lambda e: set_filter(stations=list(e.value or []))).props(
                'dense outlined options-dense use-chips').classes('min-w-[220px] max-w-[520px]')
            ui.switch('Single-station runs', on_change=lambda e: set_filter(runs=e.value)).tooltip(
                'Show sets of one observation (runs) on the set map')
            ui.space()
            spinner = ui.spinner(size='sm')
            summary = ui.label('Loading…' if csv.exists() else '').classes('text-xs text-grey-7')
        if not csv.exists():
            ui.label(f'There is no {csv} yet: run Update database on the Browse sets page.').classes('text-orange-9')
        charts()
        with ui.card().classes('w-full'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label('On the server, not converted').classes('text-subtitle1')
                todo_label = ui.label().classes('text-xs text-grey-7')
                ui.label('oldest first: convert them before the server deletes them. Click one to open it on '
                         'Browse sets.').classes('text-xs text-grey-7')
                ui.space()
                ui.button(icon='download', on_click=lambda: todo_grid.run_grid_method(
                    'exportDataAsCsv', {'fileName': 'not_converted.csv'})).props('flat dense').tooltip(
                    'Download the table as CSV')
            todo_grid = ui.aggrid({
                'columnDefs': [
                    {'field': 'Set ID', 'headerName': 'Set ID', 'width': 125, 'cellClass': 'obs-set-link'},
                    {'field': 'UTC Time', 'headerName': 'UTC start', 'width': 150},
                    {'field': 'LST (hr)', 'headerName': 'LST (h)', 'width': 90, 'type': 'numericColumn'},
                    {'field': 'Day/Night (AWST)', 'headerName': 'Day/Night', 'width': 105},
                    {'field': 'Observations', 'headerName': 'Obs', 'width': 75, 'type': 'numericColumn'},
                    {'field': 'On disk', 'headerName': 'On disk', 'width': 90, 'type': 'numericColumn'},
                    {'field': 'Status', 'headerName': 'Status', 'width': 95},
                    {'field': 'Stations', 'headerName': 'Stations', 'flex': 1, 'minWidth': 200,
                     'tooltipField': 'Stations'},
                ],
                'rowData': [], **GRID_OPTIONS, 'suppressFieldDotNotation': True,
                'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'sortable': True, 'filter': True},
            }, auto_size_columns=False).classes('ui-grid w-full').style('height: 300px')
            todo_grid.on('cellClicked', lambda e: open_set(int(e.args['data']['Set ID'])))
        tables()
    ui.add_css('.ui-grid .obs-set-link { color: var(--q-primary); text-decoration: underline; cursor: pointer; }')
    spinner.set_visibility(False)
    ui.timer(10.0, refresh)
    await ui.context.client.connected()
    await refresh(force=True)
