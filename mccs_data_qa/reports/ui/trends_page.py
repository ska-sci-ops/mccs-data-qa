"""trends_page.py: The Trends page (`trends/`) of the report UI: report results across sets. Delay fits for now.

For one station and pol, from every set's delay fit (mccs_data_qa/trends.py), between a start and an end date:
- Per antenna: sets fitted and flagged, the spread of its delay over the sets and its largest change, as a grid.
- A heatmap of antennas against sets of the delay change, delay, coherence or residual.
- One antenna's value against time; click a point to open that set's delay fit report.

Delays are relative to each set's median, as the reference antenna can differ between sets. Reads a station's files
when it is picked, and again when a delay fit is added or rewritten. Registered by report_ui.main().
"""

import numpy as np
import pandas as pd
from nicegui import run, ui

from mccs_data_qa import trends
from mccs_data_qa.reports.ui import events_overlay as eo
from mccs_data_qa.reports.ui.calsets import SET_YAML, STATE, nav, report_dir, set_of
from mccs_data_qa.reports.ui.jobs import Run
from mccs_data_qa.reports.ui.report_ui import TITLE, header_nav, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, brand

DIVERGING = ['#2166ac', '#92c5de', '#f7f7f7', '#f4a582', '#b2182b']
SEQUENTIAL = ['#b2182b', '#f4a582', '#f7f7f7', '#92c5de', '#2166ac']  # Coherence: low (bad) is red
RESIDUAL = list(reversed(SEQUENTIAL))  # Residual: high (bad) is red


def open_delay_fit(set_name: str):
    """Open a set's delay fit report on the Reports page."""
    d = STATE['root'] / set_name
    if not (d / SET_YAML).exists():
        ui.notify(f'{set_name} is not in {STATE["root"]}', type='warning')
        return
    nav().update(dir=d.parent, set=d, show_run=Run.load(report_dir(d, 'delay_fit')))
    ui.navigate.to('../')


def color_range(z: np.ndarray, value: str) -> tuple[float, float, list[str]]:
    """(min, max, colours) of the heatmap's scale: symmetric about zero for delays, clipped to the 98th percentile
    so one bad set doesn't wash out the rest."""
    v = z[np.isfinite(z)]
    if value in ('dev', 'delay_rel', 'phase_rel'):
        m = float(np.percentile(np.abs(v), 98)) if v.size else 1.0
        m = min(m, 180.0) if value == 'phase_rel' else m
        return -max(m, 1e-3), max(m, 1e-3), DIVERGING
    lo, hi = (float(np.percentile(v, 2)), float(np.percentile(v, 98))) if v.size else (0.0, 1.0)
    if value == 'coherence':
        hi = min(hi, 1.0)  # 1 is a perfect fit
    return lo, max(hi, lo + 1e-6), SEQUENTIAL if value == 'coherence' else RESIDUAL


def precision(lo: float, hi: float) -> int:
    """Decimal places that tell a scale's ends apart, e.g. 2 for 0.80 to 1.00 (ECharts' default is none)."""
    span = hi - lo
    return int(min(max(0, np.ceil(-np.log10(span)) + 1), 4)) if span > 0 else 2


def heatmap_options(sets: list[str], antennas: list[str], z: np.ndarray, value: str) -> dict:
    """ECharts heatmap of a value per (antenna, set), sets across, antennas down; blank where flagged."""
    data = [[j, i, round(float(z[i, j]), 4)] for i in range(len(antennas)) for j in range(len(sets))
            if np.isfinite(z[i, j])]
    lo, hi, colors = color_range(z, value)
    return {
        'animation': False,
        'grid': {'left': 70, 'right': 90, 'top': 10, 'bottom': 110},
        'tooltip': {'position': 'top'},
        'xAxis': {'type': 'category', 'data': [s.removeprefix('set_') for s in sets],
                  'axisLabel': {'rotate': 60, 'fontSize': 10}},
        'yAxis': {'type': 'category', 'data': antennas, 'inverse': True, 'axisLabel': {'fontSize': 10}},
        'visualMap': {'type': 'continuous', 'min': round(lo, 4), 'max': round(hi, 4), 'calculable': True,
                      'precision': precision(lo, hi),
                      'orient': 'vertical', 'right': 30, 'top': 'middle', 'dimension': 2,
                      'inRange': {'color': colors}, 'text': [trends.DELAY_VALUES[value][0], '']},
        'dataZoom': [{'type': 'slider', 'yAxisIndex': 0, 'right': 0, 'width': 16, 'startValue': 0,
                      'endValue': min(len(antennas), 64) - 1},
                     {'type': 'inside', 'yAxisIndex': 0}],
        'series': [{'type': 'heatmap', 'data': data, 'itemStyle': {'borderColor': '#fff', 'borderWidth': 0.3}}],
    }


def history_options(h: pd.DataFrame, value: str) -> dict:
    """ECharts line of one antenna-pol's value against time; flagged sets as grey crosses on the axis."""
    good = h[~h['flagged']]
    points = [{'value': [pd.Timestamp(r.obs_utc_start).isoformat(), round(float(getattr(r, value)), 4)],
               'name': r.set} for r in good.itertuples(index=False) if pd.notna(getattr(r, value))]
    flagged = [{'value': [pd.Timestamp(r.obs_utc_start).isoformat(), 0], 'name': f'{r.set} (flagged)'}
               for r in h[h['flagged']].itertuples(index=False)]
    series = [{'type': 'line', 'name': trends.DELAY_VALUES[value][0], 'data': points, 'symbolSize': 7,
               'lineStyle': {'color': '#9aa0a6'}, 'itemStyle': {'color': '#2166ac'}}]
    if value in ('dev', 'delay_rel'):  # The fit's 1 sigma error, as a band
        err = {r.set: float(r.delay_err_ns) for r in good.itertuples(index=False)}
        series.append({'type': 'scatter', 'name': '±1σ fit error', 'symbol': 'rect', 'symbolSize': [2, 2],
                       'itemStyle': {'color': '#2166ac', 'opacity': 0.4},
                       'data': [{'value': [p['value'][0], round(p['value'][1] + s * err[p['name']], 4)],
                                 'name': p['name']} for p in points for s in (-1, 1)]})
    if flagged:
        series.append({'type': 'scatter', 'name': 'flagged', 'symbol': 'path://M0,0L10,10M10,0L0,10',
                       'symbolSize': 8, 'itemStyle': {'color': '#9aa0a6'}, 'data': flagged})
    return {
        'animation': False,
        'grid': {'left': 70, 'right': 30, 'top': 30, 'bottom': 40},
        'legend': {'top': 0},
        'tooltip': {'trigger': 'item'},
        'xAxis': {'type': 'time'},
        'yAxis': {'type': 'value', 'name': trends.DELAY_VALUES[value][0], 'scale': True},
        'series': series,
    }


@ui.page('/trends/')
async def trends_page():
    """Trends: one station's delay fits across sets, per antenna."""
    root = STATE['root']
    view = {'files': None, 'sig': None, 'station': None, 'run': trends.NEWEST, 'pol': 'X', 'value': 'dev',
            'start': None, 'end': None, 'df': None, 'antenna': None, 'sets': [], 'antennas': [], 'busy': False,
            'load': 0}

    async def reload_if_new(force: bool = False):
        """Index the delay fits again; read the station again if its files changed."""
        if view['busy']:
            return
        files = await run.io_bound(trends.delay_files, root)
        sig = tuple(sorted(zip(files['path'], files['mtime'], strict=True)))
        if sig == view['sig'] and not force:
            return
        view.update(files=files, sig=sig)
        names = trends.stations(files)
        empty.set_visibility(not names)
        body.set_visibility(bool(names))
        station.set_options(names)
        if view['station'] not in names:
            view['station'] = names[0] if names else None
            station.set_value(view['station'])
        await load_station()

    async def load_station():
        st = view['station']
        if st is None:
            return
        files = view['files']
        runs = trends.runs(files, st)
        options = {trends.NEWEST: f"Each set's newest ({files[files['station'] == st]['set'].nunique()} sets)"}
        options |= {r: f'{r} ({n} sets)' for r, n in runs}
        if view['run'] not in options:
            view['run'] = trends.NEWEST
        run_pick.set_options(options, value=view['run'])
        view['load'] += 1
        load = view['load']
        view['busy'] = True
        status.set_text(f'Reading the delay fits of {st}…')
        spinner.set_visibility(True)
        try:
            df = await run.io_bound(trends.station_delays, files, st, view['run'], view['start'], view['end'])
        finally:
            if load == view['load']:
                view['busy'] = False
                spinner.set_visibility(False)
        if load != view['load']:  # Another station, run or date range picked meanwhile: its read shows instead
            return
        view['df'] = df
        n = df['set'].nunique()
        status.set_text(f'{st}: {n} sets' + (f', {df["obs_utc_start"].min():%Y-%m-%d} to '
                                             f'{df["obs_utc_start"].max():%Y-%m-%d}' if n else ''))
        show()

    def show():
        """Redraw the antenna grid, heatmap and history from the station's rows."""
        df = view['df']
        if df is None:
            return
        stats = trends.antenna_stats(df, view['pol'])
        rows = stats.astype(object).where(stats.notna(), None).to_dict('records')
        # Through the grid's API: replacing grid.options and calling update() doesn't reliably reach the browser
        grid.run_grid_method('setGridOption', 'rowData', rows)
        if view['antenna'] not in set(stats['antenna']):
            view['antenna'] = rows[0]['antenna'] if rows else None
        heatmap_view.refresh()
        antenna_view.refresh()

    async def pick_station(value):
        if value and value != view['station']:
            view.update(station=value, antenna=None, run=trends.NEWEST, df=None)
            await load_station()

    async def pick_run(value):
        if value is not None and value != view['run']:
            view['run'] = value
            await load_station()

    async def set_range(start, end):
        start, end = start or None, end or None
        if start and end and start > end:
            ui.notify('The start date is after the end date', type='warning')
            return
        if (start, end) != (view['start'], view['end']):
            view.update(start=start, end=end)
            await load_station()

    def pick(**kw):
        changed = {k: v for k, v in kw.items() if v is not None and v != view[k]}
        if changed:
            view.update(changed)
            show() if 'pol' in changed else (heatmap_view.refresh(), antenna_view.refresh())

    def on_cell(e):
        if eo.is_event(e):
            return
        _, y, _ = e.value
        if 0 <= y < len(view['antennas']):
            view['antenna'] = view['antennas'][y]
            antenna_view.refresh()

    @ui.refreshable
    def heatmap_view():
        df = view['df']
        if df is None:
            return
        sets, antennas, z = trends.matrix(df, view['pol'], view['value'])
        view['sets'], view['antennas'] = sets, antennas
        if not sets:
            ui.label('There are no delay fits in this range.').classes('text-grey-7')
            return
        ui.label(f'{trends.DELAY_VALUES[view["value"]][1]}. A blank cell is flagged, the reference antenna, or not fitted. '
                 'Click a cell for that antenna.').classes('text-xs text-grey-7')
        times = df.groupby('set')['obs_utc_start'].first().reindex(sets)
        marks = eo.category_series(eo.station_events(STATE['db'], [view['station']]),
                                   [s.removeprefix('set_') for s in sets], list(times))
        ui.echart(eo.add(heatmap_options(sets, antennas, z, view['value']), marks), on_point_click=on_cell).classes(
            'w-full').style('height: 65vh')

    @ui.refreshable
    def antenna_view():
        df, ant, pol = view['df'], view['antenna'], view['pol']
        if df is None or ant is None:
            ui.label('Pick an antenna: click a row of the table or a cell of the heatmap.').classes('text-grey-7')
            return
        h = trends.history(df, ant, pol)
        with ui.row().classes('w-full items-center gap-3'):
            ui.label(f'{view["station"]} {ant} {pol}').classes('text-h6')
            ui.label(f'{int(h["flagged"].sum())} of {len(h)} sets are flagged; click a point to open its delay fit').classes(
                'text-grey-7')
        marks = eo.time_series(eo.station_events(STATE['db'], [view['station']]), h['obs_utc_start'].min(),
                               h['obs_utc_start'].max())
        ui.echart(eo.add(history_options(h, view['value']), marks),
                  on_point_click=lambda e: None if eo.is_event(e) else open_delay_fit(
                      e.name.removesuffix(' (flagged)'))).classes('w-full').style('height: 260px')

    report_theme()
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Trends').classes('text-subtitle1 opacity-80')
        ui.space()
        header_nav(
            'trends/',
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (nav().update(show_tool=r), ui.navigate.to('../jobs/')),
            ),
        )

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
            ui.label('Delay fits across sets').classes('text-subtitle1')
            ui.space()
            station = ui.select([], label='Station', on_change=lambda e: pick_station(e.value)).props(
                'dense outlined options-dense').classes('w-32')
            run_pick = ui.select({}, label='Calibration run', on_change=lambda e: pick_run(e.value)).props(
                'dense outlined options-dense').classes('w-80').tooltip(
                'Picks which calibration run\'s delay fit to read in each set. Runs with other solvers or beams can '
                'differ a little.')
            ui.toggle(['X', 'Y'], value='X', on_change=lambda e: pick(pol=e.value)).props('dense no-caps')
            ui.select({k: v[0] for k, v in trends.DELAY_VALUES.items()}, value='dev', label='Value',
                      on_change=lambda e: pick(value=e.value)).props('dense outlined options-dense').classes('w-48')
            tip = 'Limits the sets read to these UTC observation dates, both ends included; leave it blank for no limit'
            start_in = ui.input('From', on_change=lambda e: set_range(e.value, end_in.value)).props(
                'type=date dense outlined clearable stack-label').classes('w-40').tooltip(tip)
            end_in = ui.input('To', on_change=lambda e: set_range(start_in.value, e.value)).props(
                'type=date dense outlined clearable stack-label').classes('w-40').tooltip(tip)
        with ui.row().classes('items-center gap-2'):
            spinner = ui.spinner(size='sm')
            status = ui.label('Looking for delay fits…').classes('text-xs text-grey-7')
        empty = ui.label(f'There are no delay fits under {root} yet: run Delay fit on a set from the Reports page.').classes(
            'text-orange-9')
        empty.set_visibility(False)
        with ui.row().classes('w-full no-wrap items-start gap-4') as body:
            with ui.card().classes('w-5/12 min-w-[420px]'):
                with ui.row().classes('w-full items-center gap-2'):
                    ui.label('Antennas').classes('text-subtitle1')
                    ui.label('most variable first').classes('text-xs text-grey-7')
                    ui.space()
                    ui.button(icon='download', on_click=lambda: grid.run_grid_method(
                        'exportDataAsCsv', {'fileName': f'delay_trends_{view["station"]}_{view["pol"]}.csv'})).props(
                        'flat dense').tooltip('Download the table as CSV')
                num = {'filter': 'agNumberColumnFilter', 'type': 'numericColumn'}
                fmt = {':valueFormatter': 'p => p.value == null ? "" : Number(p.value).toFixed(3)'}
                grid = ui.aggrid({
                    'columnDefs': [
                        {'field': 'antenna', 'headerName': 'Antenna', 'width': 105, 'pinned': 'left'},
                        {'field': 'spread_ns', 'headerName': 'Spread ns', 'width': 105, **num, **fmt,
                         'headerTooltip': "Gives the robust standard deviation (1.4826 MAD) of the antenna's delay over the "
                                          'sets, in ns'},
                        {'field': 'max_dev_ns', 'headerName': 'Max change ns', 'width': 125, **num, **fmt,
                         'headerTooltip': 'Gives the largest |delay change| from its median, in ns'},
                        {'field': 'max_dev_set', 'headerName': 'In set', 'width': 170},
                        {'field': 'median_ns', 'headerName': 'Median ns', 'width': 105, **num, **fmt,
                         'headerTooltip': "Gives the median delay less the set's median, in ns"},
                        {'field': 'n_sets', 'headerName': 'Sets', 'width': 75, **num},
                        {'field': 'n_flagged', 'headerName': 'Flagged', 'width': 90, **num},
                    ],
                    'rowData': [], **GRID_OPTIONS,
                    'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'sortable': True},
                    'rowSelection': {'mode': 'singleRow', 'checkboxes': False},
                }, auto_size_columns=False).classes('ui-grid w-full').style('height: 65vh')
                grid.on('cellClicked', lambda e: (view.update(antenna=e.args['data']['antenna']),
                                                  antenna_view.refresh()))
            with ui.card().classes('grow'):
                heatmap_view()
        with ui.card().classes('w-full') as history_card:
            antenna_view()
        history_card.bind_visibility_from(body, 'visible')
    body.set_visibility(False)
    ui.timer(30.0, reload_if_new)
    await ui.context.client.connected()
    await reload_if_new(force=True)
