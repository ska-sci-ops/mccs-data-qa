"""health.py: The Station health page (`health/`) of the report UI.

Diagnose's per-set antenna tables in `<db>/diagnose/antennas/` (see mccs_data_qa/health.py), across every set it
checked:
- Failing now: the antenna-pols failing in each station's newest set, new or persistent and since when, and those
  that recovered, for every station, with CSV download.
- A heatmap of one station and pol: its antennas against the sets, coloured by worst grade, between a start and an
  end date (blank for every set).
- One antenna-pol's history: a measured value against time, and every set's grades, with a link to the set's Diagnose
  report.

Clicking a row of Failing now or a cell of the heatmap picks the antenna. The page reloads when Diagnose adds or
replaces a table. Registered by report_ui.main().
"""

from pathlib import Path

import pandas as pd
from nicegui import run, ui

from mccs_data_qa import health
from mccs_data_qa.reports.ui import events_overlay as eo
from mccs_data_qa.reports.ui.calsets import SET_YAML, STATE, nav, report_dir, set_of
from mccs_data_qa.reports.ui.jobs import Run, ago
from mccs_data_qa.reports.ui.report_ui import (
    HERE,
    TITLE,
    header_nav,
    queue_views,
    report_theme,
)
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, KIT_CSS, brand, theme_colors

GRADE_TEXT = {health.NOT_GRADED: 'not graded', health.PASS: 'pass', health.WARN: 'warn', health.FAIL: 'fail'}
STATUS_TIP = {
    'new': 'Fails now, after passing or warning in the station\'s set before',
    'persistent': 'Failed in the set before too',
    'first': 'Fails in the only set that graded it: with no history, it could be new or old',
    'recovered': 'Failed in the set before, and passes or warns now',
}
_CACHE: dict = {'sig': None, 'df': None, 'failures': None}  # Shared by every browser: the tables change rarely


def grade_colors() -> dict[int, str]:
    """Hex colour of each grade, the QA marks' colours from the UI's CSS (fail red, warn yellow, pass green)."""
    c = theme_colors(KIT_CSS, HERE / 'report_ui.css')
    return {health.NOT_GRADED: c['qa_unreviewed'], health.PASS: c['qa_pass'], health.WARN: c['qa_degraded'],
            health.FAIL: c['qa_fail']}


def load(db: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(antenna table, failures) of the database folder, read again only when a table is added or replaced."""
    sig = health.signature(db)
    if sig != _CACHE['sig']:
        df = health.load(db)
        _CACHE.update(sig=sig, df=df, failures=health.failures(df))
    return _CACHE['df'], _CACHE['failures']


def failure_rows(f: pd.DataFrame) -> list[dict]:
    """Rows of the Failing now grid: JSON-safe, times as 'yyyy-mm-dd hh:mm'."""
    out = f.astype(object).where(f.notna(), None)
    for c in ('since', 'obs_utc_start'):
        out[c] = [None if v is None else pd.Timestamp(v).strftime('%Y-%m-%d %H:%M') for v in out[c]]
    rows = out.to_dict('records')
    for i, r in enumerate(rows):
        r['_id'] = i
    return rows


def heatmap_options(sets: list[str], antennas: list[str], z, colors: dict[int, str]) -> dict:
    """ECharts heatmap of worst grade per (antenna, set): sets across, antennas down, a slider to zoom."""
    data = [[j, i, int(z[i, j])] for i in range(len(antennas)) for j in range(len(sets))]
    pieces = [{'value': g, 'label': GRADE_TEXT[g], 'color': colors[g]} for g in sorted(GRADE_TEXT)]
    return {
        'animation': False,
        'grid': {'left': 70, 'right': 40, 'top': 30, 'bottom': 110},
        'tooltip': {'position': 'top'},
        # Set names less 'set_', to fit more of them in
        'xAxis': {'type': 'category', 'data': [s.removeprefix('set_') for s in sets],
                  'axisLabel': {'rotate': 60, 'fontSize': 10}, 'splitArea': {'show': True}},
        'yAxis': {'type': 'category', 'data': antennas, 'inverse': True, 'axisLabel': {'fontSize': 10}},
        'visualMap': {'type': 'piecewise', 'pieces': pieces, 'orient': 'horizontal', 'left': 'center', 'top': 0,
                      'dimension': 2},
        'dataZoom': [{'type': 'slider', 'yAxisIndex': 0, 'right': 0, 'width': 16, 'startValue': 0,
                      'endValue': min(len(antennas), 64) - 1},
                     {'type': 'inside', 'yAxisIndex': 0}],
        'series': [{'type': 'heatmap', 'data': data, 'itemStyle': {'borderColor': '#fff', 'borderWidth': 0.5}}],
    }


def history_options(h: pd.DataFrame, value: str, colors: dict[int, str]) -> dict:
    """ECharts line of one measured value against observation time, each point coloured by the set's worst grade."""
    points = []
    for r in h.itertuples(index=False):
        v = getattr(r, value)
        g = health.NOT_GRADED if pd.isna(r.worst) else int(r.worst)
        points.append({
            'value': [pd.Timestamp(r.obs_utc_start).isoformat(), None if pd.isna(v) else float(v)],
            'name': r.set,
            'itemStyle': {'color': colors[g]},
            'symbolSize': 9,
        })
    return {
        'animation': False,
        'grid': {'left': 70, 'right': 30, 'top': 20, 'bottom': 40},
        'tooltip': {'trigger': 'item'},
        'xAxis': {'type': 'time'},
        'yAxis': {'type': 'value', 'name': value, 'scale': True},
        'series': [{'type': 'line', 'data': points, 'connectNulls': False, 'lineStyle': {'color': '#9aa0a6'}}],
    }


def open_diagnose(set_name: str):
    """Open a set's Diagnose run on the Reports page, if the set is in --root."""
    d = STATE['root'] / set_name
    if not (d / SET_YAML).exists():
        ui.notify(f'{set_name} is not in {STATE["root"]}', type='warning')
        return
    nav().update(dir=d.parent, set=d, show_run=Run.load(report_dir(d, 'diagnose')))
    ui.navigate.to('../')


@ui.page('/health/')
async def health_page():
    """Station health: antennas failing now, a station's grades across sets, and one antenna's history."""
    db = STATE['db']
    colors = grade_colors()
    view = {'sig': None, 'df': None, 'station': None, 'pol': 'X', 'antenna': None, 'value': None, 'start': None,
            'end': None}

    def summary_text() -> str:
        df = view['df']
        if df is None:
            return 'Loading…' if health.signature(db) else ''
        newest = df['diagnosed_utc'].max() if 'diagnosed_utc' in df and len(df) else None
        when = f' · newest Diagnose run {ago(pd.Timestamp(newest).timestamp())}' if newest is not None else ''
        return f'{df["set"].nunique()} sets, {df["station"].nunique()} stations{when}'

    async def reload_if_new():
        """Read the tables again when Diagnose adds or replaces one, keeping the grid's filters and sort."""
        sig = await run.io_bound(health.signature, db)
        if sig == view['sig']:
            return
        first = view['sig'] is None
        view['sig'] = sig
        try:
            df, f = await run.io_bound(load, db)
        finally:
            grid.run_grid_method('setGridOption', 'loading', False)
        view['df'] = df
        grid.run_grid_method('setGridOption', 'rowData', failure_rows(f))
        empty.set_visibility(df.empty)
        body.set_visibility(not df.empty)
        names = health.stations(df)
        station.set_options(names)
        if view['station'] not in names:
            pick(names[0] if names else None, view['pol'], None)
        else:
            station_view.refresh()
            antenna_view.refresh()
        summary.set_text(summary_text())
        if not first:
            ui.notify('Reloaded the Diagnose tables')

    def pick(st: str | None, pol: str, antenna: str | None):
        """Show a station and pol in the heatmap, and an antenna's history."""
        view.update(station=st, pol=pol, antenna=antenna)
        station.set_value(st)
        pol_pick.set_value(pol)
        station_view.refresh()
        antenna_view.refresh()

    async def on_failure_click(e):
        r = e.args.get('data') or {}
        if r.get('station'):
            pick(r['station'], r['pol'], r['antenna'])

    def set_range(start: str | None, end: str | None):
        """Limit the heatmap to sets observed from start to end (yyyy-mm-dd, UTC, both included)."""
        start, end = start or None, end or None
        if start and end and start > end:
            ui.notify('The start date is after the end date', type='warning')
            return
        if (start, end) != (view['start'], view['end']):
            view.update(start=start, end=end)
            station_view.refresh()

    def on_cell(e):
        if eo.is_event(e):
            return
        x, y, _ = e.value
        sets, antennas = view['sets'], view['antennas']
        if 0 <= y < len(antennas):
            view['antenna'] = antennas[y]
            view['clicked_set'] = sets[x] if 0 <= x < len(sets) else None
            antenna_view.refresh()

    @ui.refreshable
    def station_view():
        df, st, pol = view['df'], view['station'], view['pol']
        if df is None or st is None:
            return
        start, end = view['start'], view['end']
        sets, antennas, z = health.grade_matrix(health.between(df, start, end), st, pol)
        view['sets'], view['antennas'] = sets, antennas
        when = f' from {start or "the first set"} to {end or "the newest"}' if start or end else ''
        if not antennas:
            ui.label(f'No {pol} rows for {st}{when}.').classes('text-grey-7')
            return
        n_fail = int((z[:, -1] == health.FAIL).sum()) if len(sets) else 0
        ui.label(
            f'{st} {pol}: {len(antennas)} antennas in {len(sets)} sets{when}, and {n_fail} of them fail in the newest. '
            'Click a cell for that antenna\'s history.'
        ).classes('text-xs text-grey-7')
        times = health.station_sets(df, st).set_index('set')['obs_utc_start'].reindex(sets)
        marks = eo.category_series(eo.station_events(db, [st]), [s.removeprefix('set_') for s in sets], list(times))
        ui.echart(eo.add(heatmap_options(sets, antennas, z, colors), marks), on_point_click=on_cell).classes(
            'w-full').style('height: 70vh')

    @ui.refreshable
    def antenna_view():
        df, st, pol, ant = view['df'], view['station'], view['pol'], view['antenna']
        if df is None or st is None:
            return
        if ant is None:
            ui.label('Pick an antenna: click a row of Failing now or a cell of the heatmap.').classes('text-grey-7')
            return
        h = health.history(df, st, ant, pol)
        values = [c for c in health.measured(df) if c in h and h[c].notna().any()]
        if view['value'] not in values:  # The value measured in the most sets
            view['value'] = max(values, key=lambda c: h[c].notna().sum()) if values else None
        with ui.row().classes('w-full items-center gap-3'):
            ui.label(f'{st} {ant} {pol}').classes('text-h6')
            ui.label(f'{len(h)} sets, {int((h["worst"] == health.FAIL).sum())} failing').classes('text-grey-7')
            ui.space()
            if values:
                ui.select(values, value=view['value'], label='Value',
                          on_change=lambda e: (view.update(value=e.value), antenna_view.refresh())).props(
                    'dense outlined options-dense'
                ).classes('w-48')
        if view['value']:
            marks = eo.time_series(eo.station_events(db, [st]), h['obs_utc_start'].min(), h['obs_utc_start'].max())
            ui.echart(eo.add(history_options(h, view['value'], colors), marks)).classes('w-full').style(
                'height: 240px')
        grades = [c for c in h.columns if c.startswith('grade_')]
        cols = [
            {'field': 'set', 'headerName': 'Set', 'width': 190, 'pinned': 'left'},
            {'field': 'obs_utc_start', 'headerName': 'UTC start', 'width': 150},
            {'field': 'lst_start_hr', 'headerName': 'LST (h)', 'width': 90,
             ':valueFormatter': 'p => p.value == null ? "" : p.value.toFixed(2)'},
            {'field': 'flagged', 'headerName': 'Flagged', 'width': 95},
            *({'field': g, 'headerName': g.removeprefix('grade_'), 'width': 110,
               ':valueFormatter': 'p => ({0: "pass", 1: "warn", 2: "fail"})[p.value] ?? ""',
               'cellClassRules': {'grade-fail': 'x == 2', 'grade-warn': 'x == 1'}} for g in grades),
            *({'field': v, 'headerName': v, 'width': 120,
               ':valueFormatter': 'p => p.value == null ? "" : Number(p.value).toPrecision(4)'} for v in values),
        ]
        rows = h.astype(object).where(h.notna(), None)
        rows['obs_utc_start'] = [pd.Timestamp(t).strftime('%Y-%m-%d %H:%M') for t in h['obs_utc_start']]
        rows = rows.to_dict('records')
        sel = view.get('clicked_set')
        ui.label('Lists every set that checked the station; click a row to open its Diagnose report').classes(
            'text-xs text-grey-7'
        )
        g = ui.aggrid(
            {'columnDefs': cols, 'rowData': rows, **GRID_OPTIONS, 'rowSelection': {'mode': 'singleRow',
                                                                                    'checkboxes': False}},
            auto_size_columns=False,
        ).classes('ui-grid w-full').style(f'height: {min(60 + 42 * len(rows), 460)}px')
        g.on('cellClicked', lambda e: open_diagnose(e.args['data']['set']))
        if sel:
            g.run_grid_method('forEachNode', f'n => n.setSelected(n.data.set === {sel!r})')

    report_theme()
    ui.add_css('.ui-grid .grade-fail { background: #FFD9DA; } .ui-grid .grade-warn { background: #FBF8C7; }')
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Station health').classes('text-subtitle1 opacity-80')
        ui.space()
        header_nav(
            'health/',
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (nav().update(show_tool=r), ui.navigate.to('../jobs/')),
            ),
        )

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
            ui.label('Shows each antenna-pol\'s worst grade over the checks of the Diagnose runs').classes('text-grey-8')
            ui.space()
            summary = ui.label(summary_text()).classes('text-xs text-grey-7')
        empty = ui.label(
            f'No Diagnose tables in {health.tables_dir(db)} yet: run Diagnose on a set from the Reports page.'
        ).classes('text-orange-9')
        empty.set_visibility(not health.signature(db))
        with ui.row().classes('w-full no-wrap items-start gap-4') as body:
            with ui.card().classes('w-5/12 min-w-[420px]'):
                with ui.row().classes('w-full items-center gap-2'):
                    ui.label('Failing now').classes('text-subtitle1')
                    ui.label('in each station\'s newest set').classes('text-xs text-grey-7')
                    ui.space()
                    search = ui.input(placeholder='Search').props('dense outlined clearable').classes('w-36')
                    search.on_value_change(
                        lambda e: grid.run_grid_method('setGridOption', 'quickFilterText', e.value or '')
                    )
                    ui.button(
                        icon='download',
                        on_click=lambda: grid.run_grid_method('exportDataAsCsv', {'fileName': 'failing_antennas.csv'}),
                    ).props('flat dense').tooltip('Download the filtered rows as CSV')
                status_tip = ' '.join(f'{k}: {v}.' for k, v in STATUS_TIP.items())
                grid = ui.aggrid(
                    {
                        'columnDefs': [
                            {'field': 'status', 'headerName': 'Status', 'width': 115, 'headerTooltip': status_tip,
                             'cellClassRules': {'grade-fail': 'x == "new"', 'grade-warn': 'x == "persistent"'}},
                            {'field': 'station', 'headerName': 'Station', 'width': 95},
                            {'field': 'antenna', 'headerName': 'Antenna', 'width': 105},
                            {'field': 'pol', 'headerName': 'Pol', 'width': 70},
                            {'field': 'checks', 'headerName': 'Failing checks', 'width': 190, 'tooltipField': 'checks'},
                            {'field': 'since', 'headerName': 'Failing since (UTC)', 'width': 160},
                            {'field': 'n_sets', 'headerName': 'Sets', 'width': 80, 'filter': 'agNumberColumnFilter',
                             'headerTooltip': 'Counts the sets in the run of failures up to the newest'},
                            {'field': 'set', 'headerName': 'Newest set', 'width': 180},
                            {'field': 'previous', 'headerName': 'Set before', 'width': 180},
                        ],
                        'rowData': [],
                        'loading': bool(health.signature(db)),
                        **GRID_OPTIONS,
                        'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'filter': 'agTextColumnFilter',
                                                                          'floatingFilter': True},
                        ':getRowId': 'p => String(p.data._id)',
                    },
                    auto_size_columns=False,
                ).classes('ui-grid w-full').style('height: 70vh')
                grid.on('cellClicked', on_failure_click)
            with ui.card().classes('grow'):
                with ui.row().classes('w-full items-center gap-2'):
                    ui.label('Grades across sets').classes('text-subtitle1')
                    ui.space()
                    station = ui.select([], label='Station',
                                        on_change=lambda e: e.value != view['station'] and pick(e.value, view['pol'],
                                                                                                None)).props(
                        'dense outlined options-dense'
                    ).classes('w-36')
                    tip = (
                              'Limits the sets shown to these UTC observation dates, both ends included; leave it '
                              'blank for no limit'
                          )
                    start_in = ui.input('From', on_change=lambda e: set_range(e.value, end_in.value)).props(
                        'type=date dense outlined clearable stack-label'
                    ).classes('w-40').tooltip(tip)
                    end_in = ui.input('To', on_change=lambda e: set_range(start_in.value, e.value)).props(
                        'type=date dense outlined clearable stack-label'
                    ).classes('w-40').tooltip(tip)
                    pol_pick = ui.toggle(['X', 'Y'], value='X',
                                         on_change=lambda e: e.value != view['pol'] and pick(view['station'], e.value,
                                                                                             view['antenna'])).props(
                        'dense no-caps'
                    )
                station_view()
        with ui.card().classes('w-full') as history_card:
            antenna_view()
        history_card.bind_visibility_from(body, 'visible')
    body.set_visibility(False)
    ui.timer(10.0, reload_if_new)
    await ui.context.client.connected()
    await reload_if_new()
