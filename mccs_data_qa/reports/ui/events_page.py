"""events_page.py: The Events page (`events/`) of the report UI: what happened on site, to explain the QA pages.

Events (mccs_data_qa/events.py, kept in `<db>/events.json`) are station construction and handover, maintenance,
faults and repairs, software and configuration changes, outages, RFI, solar activity and weather. The page shows them
on a timeline (a row per station, and one for the whole site) and in a table; Add event, or a click on a bar or a
row, opens the form to add or edit one. Station health, Trends and Coverage draw them on their charts
(events_overlay.py). Registered by report_ui.main().
"""

from pathlib import Path

import pandas as pd
from nicegui import run, ui

from mccs_data_qa import events, obslog
from mccs_data_qa.calset import station_key
from mccs_data_qa.reports.ui.calsets import STATE, nav, set_of
from mccs_data_qa.reports.ui.report_ui import TITLE, header_nav, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, ask_reviewer, brand, confirm, reviewer

SITE = 'Whole site'
_STATIONS: dict = {'mtime': None, 'names': []}


def known_stations(db: Path) -> list[str]:
    """Stations in the observation log, lower case, for the form's picker (read again when the log changes)."""
    log = obslog.latest(db)
    try:
        mtime = log.stat().st_mtime
    except OSError:
        return []
    if mtime != _STATIONS['mtime']:
        ids = obslog.read(log, columns=['Station ID'], dtype=str)['Station ID'].dropna()
        _STATIONS.update(mtime=mtime, names=events.names(ids))
    return _STATIONS['names']


def local_input(t: str | None) -> str:
    """A stored time as a datetime-local input's value ('yyyy-mm-ddThh:mm'), still UTC."""
    ts = events.utc(t)
    return ts.strftime('%Y-%m-%dT%H:%M') if ts is not None else ''


# A duck's silhouette, facing right, in a 24 x 20 box: tail, body, neck, head and beak
DUCK = ('M1 8 L5 11.5 C4.5 16 8 19 13 19 C18 19 21.5 16 20.5 12 C20 10.5 18.5 9.8 17 9.6 C18.6 8.6 19.6 7.4 19.7 5.9 '
        'L23.6 5.6 L23.2 4.3 L19.6 3.9 C19.2 1.6 17.2 0.4 15 0.8 C12.6 1.3 11.8 4.3 13.3 6.9 C14.3 8.5 12.8 9.6 10.8 9.6 '
        'C7.8 9.6 5.8 10.2 4.6 10.6 Z')


def timeline_options(evs: list[dict]) -> dict:
    """ECharts timeline: a row per station (and one for the whole site), a duck per event in its type's colour."""
    rows = [SITE, *sorted({s for e in evs for s in e['stations']}, key=station_key)]
    data = []
    for e in evs:
        a, b = events.interval(e)
        for s in e['stations'] or [SITE]:
            data.append({
                'name': e['id'],
                'value': [rows.index(s), a.isoformat(), b.isoformat(), e['title'], events.TYPES[e['type']][0],
                          events.SEVERITIES[e['severity']][0]],
                'itemStyle': {'color': events.TYPES[e['type']][2],
                              'opacity': 0.55 if e['severity'] in ('info', 'minor') else 0.9},
            })
    return {
        'animation': False,
        'grid': {'left': 90, 'right': 30, 'top': 10, 'bottom': 60},
        'tooltip': {'trigger': 'item', ':formatter': 'p => `<b>${p.name}</b> ${p.value[3]}<br>${p.value[4]}, '
                                                     '${p.value[5]}<br>${p.value[1].slice(0, 16)} to '
                                                     '${p.value[2].slice(0, 16)} UTC`'},
        'xAxis': {'type': 'time'},
        'yAxis': {'type': 'category', 'data': rows, 'inverse': True, 'axisLabel': {'fontSize': 11}},
        'dataZoom': [{'type': 'slider', 'xAxisIndex': 0, 'bottom': 10}, {'type': 'inside', 'xAxisIndex': 0}],
        'series': [{
            'type': 'custom', 'encode': {'x': [1, 2], 'y': 0}, 'data': data,
            # A duck at the start, facing forward in time; an event with a duration trails a wake to its end
            ':renderItem': '''(params, api) => {
                const y = api.value(0), a = api.coord([api.value(1), y]), b = api.coord([api.value(2), y]);
                const h = api.size([0, 1])[1] * 0.75, w = h * 1.2, top = a[1] - h / 2, style = api.style();
                const children = [];
                if (b[0] - a[0] > w)
                    children.push({type: 'rect', style, shape: {x: a[0], y: top + h * 0.8, width: b[0] - a[0],
                                                                height: Math.max(h * 0.12, 1.5)}});
                children.push(
                    // Placed and scaled by the element's transform: ECharts lays out shape.x/y/width/height only
                    // when it first draws a path, so ducks reused on zoom would keep their old place
                    {type: 'path', style, x: a[0], y: top, scaleX: w / 24, scaleY: h / 20, shape: {pathData: DUCK}},
                    {type: 'circle', style: {fill: '#fff'}, silent: true,
                     shape: {cx: a[0] + w * 0.67, cy: top + h * 0.17, r: Math.max(h * 0.06, 1)}});
                return {type: 'group', children};
            }'''.replace('DUCK', repr(DUCK)),
        }],
    }


async def edit_dialog(db: Path, ev: dict | None, stations: list[str]) -> bool:
    """The form to add an event (ev None) or edit one; True if it saved or deleted."""
    ev = dict(ev or {'type': 'other', 'severity': 'info', 'stations': [], 'antennas': [], 'ongoing': False,
                     'start': events.iso(pd.Timestamp.now(tz='UTC').floor('min').tz_localize(None))})
    new = not ev.get('id')
    with ui.dialog() as dialog, ui.card().classes('w-[720px] max-w-[95vw]'):
        ui.label('Add an event' if new else f'Edit {ev["id"]}').classes('text-h6')
        if not new:
            ui.label(f'Added by {ev["created_by"] or "?"} on {ev["created"][:16].replace("T", " ")}; last changed by '
                     f'{ev["updated_by"] or "?"} on {ev["updated"][:16].replace("T", " ")} UTC').classes(
                'text-xs text-grey-7')
        title = ui.input('Title', value=ev.get('title', '')).props('outlined dense autofocus').classes('w-full')
        with ui.row().classes('w-full gap-3 no-wrap'):
            kind = ui.select({k: v[0] for k, v in events.TYPES.items()}, value=ev['type'], label='Type').props(
                'outlined dense options-dense').classes('w-1/2')
            sev = ui.select({k: f'{v[0]}: {v[2]}' for k, v in events.SEVERITIES.items()}, value=ev['severity'],
                            label='Severity').props('outlined dense options-dense').classes('w-1/2')
        kind_tip = ui.label().classes('text-xs text-grey-7 -mt-2')
        kind.on_value_change(lambda e: kind_tip.set_text(events.TYPES[e.value][3]))
        kind_tip.set_text(events.TYPES[ev['type']][3])
        with ui.row().classes('w-full gap-3 items-center no-wrap'):
            start = ui.input('Start (UTC)', value=local_input(ev.get('start'))).props(
                'type=datetime-local outlined dense stack-label').classes('w-2/5')
            end = ui.input('End (UTC)', value=local_input(ev.get('end'))).props(
                'type=datetime-local outlined dense stack-label clearable').classes('w-2/5').tooltip(
                'Leave blank for a moment, e.g. a handover')
            ongoing = ui.checkbox('Ongoing', value=ev['ongoing']).tooltip('Not over yet: it runs to now')
            end.bind_enabled_from(ongoing, 'value', backward=lambda v: not v)
        options = sorted({*stations, *ev['stations']}, key=station_key)
        st = ui.select(options, value=ev['stations'], label='Stations (none for the whole site)', multiple=True,
                       new_value_mode='add-unique').props('outlined dense use-chips use-input options-dense').classes(
            'w-full')
        ants = ui.input('Antennas (optional, e.g. sb01-09 sb02-03)', value=' '.join(ev['antennas'])).props(
            'outlined dense').classes('w-full')
        ref = ui.input('Reference (ticket or link)', value=ev.get('reference', '')).props('outlined dense').classes(
            'w-full')
        desc = ui.textarea('Description', value=ev.get('description', '')).props('outlined dense autogrow').classes(
            'w-full')
        err = ui.label().classes('text-negative text-sm')

        def values() -> dict:
            return ev | {'title': title.value, 'type': kind.value, 'severity': sev.value, 'start': start.value,
                         'end': None if ongoing.value else end.value or None, 'ongoing': ongoing.value,
                         'stations': st.value or [], 'antennas': ants.value, 'reference': ref.value,
                         'description': desc.value}

        async def save():
            v = values()
            if errs := events.problems(v):
                err.set_text(' '.join(errs))
                return
            if not await ask_reviewer():
                return
            saved = await run.io_bound(events.save, db, v, reviewer())
            ui.notify(f'Saved {saved["id"]}', type='positive')
            dialog.submit(True)

        async def remove():
            if await confirm(f'Delete {ev["id"]}?', 'Delete', 'delete', color='negative',
                             body=f'{ev["title"]}. This cannot be undone.'):
                await run.io_bound(events.delete, db, ev['id'])
                ui.notify(f'Deleted {ev["id"]}')
                dialog.submit(True)

        with ui.row().classes('w-full gap-2'):
            if not new:
                ui.button('Delete', icon='delete', color='negative', on_click=remove).props('flat no-caps')
            ui.space()
            ui.button('Cancel', on_click=lambda: dialog.submit(False)).props('flat no-caps')
            ui.button('Save', icon='save', on_click=save).props('unelevated no-caps')
    done = await dialog
    dialog.delete()
    return bool(done)


def rows_of(evs: list[dict]) -> list[dict]:
    out = []
    for e in evs:
        a, b = events.interval(e)
        out.append(e | {
            'type_label': events.TYPES[e['type']][0], 'severity_label': events.SEVERITIES[e['severity']][0],
            'start_text': a.strftime('%Y-%m-%d %H:%M'),
            'end_text': 'ongoing' if e['ongoing'] else b.strftime('%Y-%m-%d %H:%M') if b > a else '',
            'stations_text': ', '.join(e['stations']) or SITE, 'tickets': events.tickets(e),
        })
    return out


@ui.page('/events/')
async def events_page():
    """Events: what happened on site, on a timeline and in a table, to add and edit."""
    db = STATE['db']
    view = {'sig': 'unread', 'events': []}

    async def reload(force: bool = False):
        sig = events.signature(db)
        if sig == view['sig'] and not force:
            return
        view['sig'] = sig
        view['events'] = await run.io_bound(events.load, db)
        # Into the options, not a grid method: the table's tab may not be mounted yet, and would miss the call
        grid.options['rowData'] = rows_of(view['events'])
        grid.update()
        timeline.refresh()
        count.set_text(f'{len(view["events"])} events in {events.events_path(db)}')

    async def edit(event_id: str | None):
        ev = next((e for e in view['events'] if e['id'] == event_id), None)
        stations = await run.io_bound(known_stations, db)
        if await edit_dialog(db, ev, stations):
            await reload(force=True)

    @ui.refreshable
    def timeline():
        evs = view['events']
        if not evs:
            ui.label('No events yet: add one with Add event.').classes('text-grey-7 q-pa-md')
            return
        n_rows = 1 + len({s for e in evs for s in e['stations']})
        ui.echart(timeline_options(evs), on_point_click=lambda e: edit(e.name)).classes('w-full').style(
            f'height: {min(120 + 28 * n_rows, 520)}px')

    report_theme()
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Events').classes('text-subtitle1 opacity-80')
        ui.space()
        header_nav(
            'events/',
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (nav().update(show_tool=r), ui.navigate.to('../jobs/')),
            ),
        )

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
            ui.button('Add event', icon='add', on_click=lambda: edit(None)).props('unelevated no-caps')
            search = ui.input(placeholder='Search for a station, type, title…').props(
                'dense outlined clearable').classes('w-80')
            search.on_value_change(lambda e: grid.run_grid_method('setGridOption', 'quickFilterText', e.value or ''))
            ui.button(icon='download', on_click=lambda: grid.run_grid_method(
                'exportDataAsCsv', {'fileName': 'events.csv'})).props('flat dense').tooltip(
                'Download the events shown as CSV')
            ui.space()
            count = ui.label().classes('text-xs text-grey-7')
        ui.label(
            'What happened on site: construction, handovers, maintenance, faults, outages, RFI, solar activity. '
            'Station health, Trends and Coverage draw these on their charts (deployments only when picked in the '
            "chart's legend). Click a duck or a row to edit it."
        ).classes('text-xs text-grey-7')
        # The timeline and the table don't both fit on a screen: one at a time
        with ui.tabs().props('dense no-caps align=left').classes('text-primary') as tabs:
            timeline_tab = ui.tab('Timeline', icon='view_timeline')
            table_tab = ui.tab('Table', icon='table_rows')
        panels = ui.tab_panels(tabs, value=timeline_tab).classes('w-full bg-transparent')
        with panels, ui.tab_panel(timeline_tab).classes('p-0'), ui.card().classes('w-full'):
            timeline()
        sev_style = ('p => ({background: ' + str({k: v[1] for k, v in events.SEVERITIES.items()}).replace("'", '"')
                     + '[p.data.severity], color: "white"})')
        with panels, ui.tab_panel(table_tab).classes('p-0'):
            grid = ui.aggrid({
                'columnDefs': [
                    {'field': 'id', 'headerName': 'ID', 'width': 125, 'pinned': 'left', 'sort': 'desc'},
                    {'field': 'start_text', 'headerName': 'Start (UTC)', 'width': 150},
                    {'field': 'end_text', 'headerName': 'End (UTC)', 'width': 150},
                    {'field': 'type_label', 'headerName': 'Type', 'width': 150},
                    {'field': 'severity_label', 'headerName': 'Severity', 'width': 105, ':cellStyle': sev_style},
                    {'field': 'stations_text', 'headerName': 'Stations', 'width': 160, 'tooltipField': 'stations_text'},
                    {'field': 'title', 'headerName': 'Title', 'flex': 1, 'minWidth': 220, 'tooltipField': 'title'},
                    {'field': 'tickets', 'headerName': 'Tickets', 'width': 160, ':cellRenderer': 'reportUI.tickets',
                     ':tooltipValueGetter': 'p => (p.value || []).join(", ")'},
                    {'field': 'reference', 'headerName': 'Reference', 'width': 200, 'tooltipField': 'reference',
                     ':cellRenderer': 'reportUI.reference'},
                    {'field': 'description', 'headerName': 'Description', 'width': 220, 'tooltipField': 'description'},
                    {'field': 'updated_by', 'headerName': 'By', 'width': 70},
                ],
                'rowData': [], **GRID_OPTIONS,
                'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'sortable': True, 'filter': True, 'floatingFilter': True},
                ':getRowId': 'p => p.data.id',
            }, auto_size_columns=False).classes('ui-grid w-full').style('height: calc(100vh - 330px); min-height: 300px')

        def clicked(e):
            if e.args.get('colId') not in ('tickets', 'reference'):  # Their links open Jira or GitLab, not the editor
                return edit((e.args.get('data') or {}).get('id'))

        grid.on('cellClicked', clicked)
    ui.timer(5.0, reload)
    await ui.context.client.connected()
    await reload(force=True)
