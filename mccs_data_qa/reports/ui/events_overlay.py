"""events_overlay.py: Site events (mccs_data_qa/events.py) drawn on the QA pages' ECharts charts.

An event with a duration is a shaded band in its type's colour, a moment a dashed line; hover one for its details.
Each is an 'Events' series, so the chart's legend shows or hides them:
- time_series(): for a time x axis (antenna histories, the Coverage set map).
- category_series(): for an x axis of sets (the heatmaps): an event covers the sets observed during it, and a moment
  marks the first set after it.
"""

from __future__ import annotations

import pandas as pd

from mccs_data_qa import events

SERIES = 'Events'
_CACHE: dict = {'sig': None, 'events': []}  # The events file, read again when it changes; shared by every browser


def load(db) -> list[dict]:
    sig = events.signature(db)
    if sig != _CACHE['sig']:
        _CACHE.update(sig=sig, events=events.load(db))
    return _CACHE['events']


def label(ev: dict) -> str:
    """One line for a tooltip: ID, title, type, severity, when and where."""
    a, b = events.interval(ev)
    when = a.strftime('%Y-%m-%d %H:%M') + ('' if b == a else f' to {b:%Y-%m-%d %H:%M}' + ' (ongoing)' * ev['ongoing'])
    where = ', '.join(ev['stations']) or 'whole site'
    return (f'{ev["id"]}: {ev["title"]} · {events.TYPES[ev["type"]][0]}, {events.SEVERITIES[ev["severity"]][0]} · '
            f'{when} UTC · {where}')


def _band(ev: dict, a, b) -> list[dict]:
    color = events.TYPES[ev['type']][2]
    style = {'color': color, 'opacity': 0.18, 'borderColor': color, 'borderWidth': 1, 'borderType': 'dashed'}
    return [{'name': label(ev), 'xAxis': a, 'itemStyle': style,
             'label': {'show': True, 'position': 'insideTopLeft', 'formatter': ev['id'], 'fontSize': 9,
                       'color': color}}, {'xAxis': b}]


def _line(ev: dict, x) -> dict:
    color = events.TYPES[ev['type']][2]
    return {'name': label(ev), 'xAxis': x, 'lineStyle': {'color': color, 'type': 'dashed', 'width': 1.5},
            'label': {'formatter': ev['id'], 'fontSize': 9, 'color': color}}


def _series(bands: list, lines: list) -> dict:
    return {
        'type': 'line', 'name': SERIES, 'data': [], 'tooltip': {'trigger': 'item'},
        'itemStyle': {'color': '#9aa0a6'},
        # Markers have a z of their own (an area's is 1), under a heatmap's cells (2) unless raised
        'markArea': {'silent': False, 'data': bands, 'tooltip': {'trigger': 'item'}, 'z': 10},
        'markLine': {'silent': False, 'symbol': ['none', 'none'], 'data': lines, 'tooltip': {'trigger': 'item'}, 'z': 10},
    }


def time_series(evs: list[dict], t0=None, t1=None) -> dict | None:
    """The events as an 'Events' series for a time x axis, clipped to t0 to t1 (the data's range, so an event
    doesn't stretch the axis), or None if none falls in it."""
    t0, t1 = events.utc(t0), events.utc(t1)
    bands, lines = [], []
    for ev in evs:
        a, b = events.interval(ev)
        if (t1 is not None and a > t1) or (t0 is not None and b < t0):
            continue
        a, b = max(a, t0) if t0 is not None else a, min(b, t1) if t1 is not None else b
        if b > a:
            bands.append(_band(ev, a.isoformat(), b.isoformat()))
        else:
            lines.append(_line(ev, a.isoformat()))
    return _series(bands, lines) if bands or lines else None


def station_events(db, stations) -> list[dict]:
    """The events touching these stations (None: any), whole-site ones included."""
    return events.affecting(load(db), stations)


def is_event(e) -> bool:
    """Whether a chart click was on an event, which the chart's own click handler should ignore."""
    return getattr(e, 'series_name', None) == SERIES


def category_series(evs: list[dict], categories: list[str], times: list) -> dict | None:
    """The events as an 'Events' series for an x axis of categories (sets) observed at these times, or None if no
    event falls among them."""
    t = pd.to_datetime(pd.Series(times))
    bands, lines = [], []
    for ev in evs:
        a, b = events.interval(ev)
        inside = [c for c, x in zip(categories, t, strict=True) if pd.notna(x) and a <= x <= b]
        if b > a and inside:
            bands.append(_band(ev, inside[0], inside[-1]))
        elif b == a:
            after = [c for c, x in zip(categories, t, strict=True) if pd.notna(x) and x >= a]
            if after and after[0] != categories[0]:  # Before the first set: nothing to mark it against
                lines.append(_line(ev, after[0]))
    return _series(bands, lines) if bands or lines else None


def add(options: dict, series: dict | None) -> dict:
    """Chart options with the events series added, and a legend entry to hide it."""
    if series is None:
        return options
    # A large heatmap draws progressively, on a canvas layer above the others, which would hide the events whatever
    # their z: drawn at once, it stays under them
    for s in options.get('series', []):
        if s.get('type') == 'heatmap':
            s['progressive'] = 0
    options['series'] = [*options.get('series', []), series]
    legend = options.get('legend') or {'top': 0, 'right': 10}
    names = legend.get('data')
    if names is not None:
        legend['data'] = [*names, SERIES]
    options['legend'] = legend
    return options
