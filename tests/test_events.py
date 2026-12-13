"""test_events: site events (mccs_data_qa/events.py), and how the QA charts draw them."""

import json

import pandas as pd
import pytest

from mccs_data_qa import events


def ev(**kw):
    return {'title': 'S8-6 handed over', 'type': 'handover', 'severity': 'info', 'start': '2026-11-20T02:00'} | kw


def test_problems():
    assert events.problems(ev()) == []
    assert events.problems(ev(title=' ')) == ['Give it a title.']
    assert events.problems(ev(start='')) == ['Give its start time (UTC).']
    assert events.problems(ev(end='2026-11-19T00:00')) == ['It ends before it starts.']
    assert events.problems(ev(end='soon')) == ['The end time is not a date and time.']
    assert 'Pick a type' in events.problems(ev(type='party'))[0]


def test_save_edit_delete(tmp_path):
    a = events.save(tmp_path, ev(stations='S8-6, s8-6 S10-1', antennas=['SB01-09']), by='DP')
    assert a['id'] == 'EV-2026-0001'
    assert (a['stations'], a['antennas']) == (['s8-6', 's10-1'], ['sb01-09'])  # Lower case, natural order
    assert a['start'] == '2026-11-20T02:00:00Z' and a['end'] is None
    assert a['created_by'] == a['updated_by'] == 'DP'
    assert events.names(pd.Series(['S9-1', None, 'S8-1'], dtype=object).dropna()) == ['s8-1', 's9-1']
    b = events.save(tmp_path, ev(title='Solar radio burst', type='solar', severity='minor', stations=[],
                                 start='2026-11-21T01:00:00+08:00', end='2026-11-21T03:00'), by='AB')
    assert b['id'] == 'EV-2026-0002' and b['start'] == '2026-11-20T17:00:00Z'  # AWST to UTC
    # Editing keeps the ID and who added it
    a2 = events.save(tmp_path, a | {'severity': 'major'}, by='XY')
    assert (a2['id'], a2['created_by'], a2['updated_by'], a2['severity']) == ('EV-2026-0001', 'DP', 'XY', 'major')
    data = json.loads(events.events_path(tmp_path).read_text())
    assert data['version'] == events.VERSION and len(data['events']) == 2
    assert [e['id'] for e in events.load(tmp_path)] == ['EV-2026-0001', 'EV-2026-0002']  # Oldest start first
    assert events.delete(tmp_path, 'EV-2026-0002') and not events.delete(tmp_path, 'EV-2026-0002')
    assert [e['id'] for e in events.load(tmp_path)] == ['EV-2026-0001']
    with pytest.raises(ValueError, match='title'):
        events.save(tmp_path, ev(title=''))


def test_load_tolerates_hand_edits(tmp_path):
    events.events_path(tmp_path).write_text(json.dumps({'events': [
        {'id': 'EV-2025-0003', 'title': 'Storm', 'type': 'nope', 'severity': 'bad', 'start': '2025-01-02'},
        {'id': 'EV-2025-0004', 'title': 'No start'},
        'junk',
    ]}))
    (e,) = events.load(tmp_path)
    assert (e['type'], e['severity'], e['stations']) == ('other', 'info', [])
    assert events.next_id(events.load(tmp_path), '2025-06-01') == 'EV-2025-0004'
    assert events.next_id(events.load(tmp_path), '2026-06-01') == 'EV-2026-0001'
    events.events_path(tmp_path).write_text('{not json')
    assert events.load(tmp_path) == []


def test_affecting():
    evs = [events.normalise(ev(id='A', stations=['s8-1'], end='2026-11-22T00:00')),
           events.normalise(ev(id='B', stations=[], start='2026-12-01T00:00')),  # Whole site, a moment
           events.normalise(ev(id='C', stations=['s9-1'], start='2026-12-05T00:00', ongoing=True))]
    ids = lambda xs: [e['id'] for e in xs]
    assert ids(events.affecting(evs, ['S8-1'])) == ['A', 'B']
    assert ids(events.affecting(evs, ['s9-1'], start='2026-12-02')) == ['C']
    assert ids(events.affecting(evs, None, end='2026-11-21')) == ['A']
    a, b = events.interval(evs[2], now=pd.Timestamp('2026-12-10'))
    assert (a, b) == (pd.Timestamp('2026-12-05'), pd.Timestamp('2026-12-10'))


def test_overlay():
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import events_overlay as eo

    evs = [events.normalise(ev(id='A', stations=['s8-1'], start='2026-11-20T00:00', end='2026-11-22T00:00')),
           events.normalise(ev(id='B', start='2026-11-23T12:00'))]
    sets = ['2026-11-19_100', '2026-11-21_100', '2026-11-21_200', '2026-11-24_100']
    times = ['2026-11-19 10:00', '2026-11-21 10:00', '2026-11-21 20:00', '2026-11-24 10:00']
    s = eo.category_series(evs, sets, times)
    (band,) = s['markArea']['data']
    assert [band[0]['xAxis'], band[1]['xAxis']] == ['2026-11-21_100', '2026-11-21_200']  # The sets during A
    assert [m['xAxis'] for m in s['markLine']['data']] == ['2026-11-24_100']  # B marks the first set after it
    t = eo.time_series(evs, '2026-11-21', '2026-11-25')
    assert t['markArea']['data'][0][0]['xAxis'] == '2026-11-21T00:00:00'  # Clipped to the data
    assert eo.time_series(evs, '2027-01-01', '2027-02-01') is None
    opts = eo.add({'series': [{'type': 'line'}]}, t)
    assert opts['series'][-1]['name'] == eo.SERIES and opts['legend']
