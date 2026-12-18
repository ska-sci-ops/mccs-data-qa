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
    (s,) = eo.category_series(evs, sets, times)
    (band,) = s['markArea']['data']
    assert [band[0]['xAxis'], band[1]['xAxis']] == ['2026-11-21_100', '2026-11-21_200']  # The sets during A
    assert [m['xAxis'] for m in s['markLine']['data']] == ['2026-11-24_100']  # B marks the first set after it
    (t,) = eo.time_series(evs, '2026-11-21', '2026-11-25')
    assert t['markArea']['data'][0][0]['xAxis'] == '2026-11-21T00:00:00'  # Clipped to the data
    assert eo.time_series(evs, '2027-01-01', '2027-02-01') is None
    opts = eo.add({'series': [{'type': 'line'}]}, [t])
    assert opts['series'][-1]['name'] == eo.SERIES and opts['legend']
    # The deploy history's events: a series of their own, hidden at first
    dep = [e | {'created_by': eo.DEPLOY_BY} for e in evs]
    t2 = eo.time_series([evs[0], dep[1]], '2026-11-21', '2026-11-25')
    assert [s['name'] for s in t2] == [eo.SERIES, eo.DEPLOY_SERIES]
    opts = eo.add({'series': [], 'legend': {'data': ['a']}}, t2)
    assert opts['legend']['data'] == ['a', 'Events', 'Deployments'] and opts['legend']['selected'] == {'Deployments': False}



def test_deploy_history(tmp_path, monkeypatch):
    from mccs_data_qa import deploy_history as dh

    charts = {'26.2.0': {'ska-low-mccs': '2.0.0', 'ska-low-cbf': '1.0.0'},
              '26.3.0-dev.cabc12345': {'ska-low-mccs': '2.1.0', 'ska-low-cbf': '1.0.0'}}
    monkeypatch.setattr(dh, 'components', charts.get)
    monkeypatch.setattr(dh, 'tmdata_changes', lambda a, b: (['LOW-1: S9-1 cable delays'],
                                                            ['.gitlab-ci.yml', 'tmdata/stations/s9-1.yaml']))
    tm = 'gitlab://gitlab.com/ska-telescope/ska-low-tmdata?{}#tmdata'
    snap = {'version': '26.2.0', 'source': tm.format('a'), 'datasets': ['aa0.5.yaml', 'stations/s8-1.yaml'],
            'values': {'north': {'x': 1}, 'south': {'links': ['switch=p4 link=stn_345']}, 'config': {}}}
    # First merge: the release in production when the history starts
    (rel,) = dh.diff('a' * 40, '2025-05-08T20:58:17+08:00', 'Deploy 26.2.0', None, snap)
    assert rel['title'] == 'Production software 26.2.0' and 'Components changed:' in rel['description']
    # A release, a station, tmdata and CBF links in one merge
    nxt = snap | {'version': '26.3.0-dev.cabc12345', 'source': tm.format('b'),
                  'datasets': [*snap['datasets'], 'stations/s9-1.yaml'],
                  'values': snap['values'] | {'south': {'links': ['link=stn_345', 'link=stn_351']}}}
    keys = dh.tickets("Merge branch 'sprts-299-x' into 'main'", 'SKB-12: bump\n\nSee merge request x!1')
    assert keys == ['SPRTS-299', 'SKB-12']
    evs = dh.diff('b' * 40, '2025-06-01T09:00:00+08:00', 'SKB-12: bump', snap, nxt, keys)
    assert [e['reference'].split('#')[-1] for e in evs] == ['release', 'stations-added', 'tmdata']
    assert 'ska-low-mccs: 2.0.0 → 2.1.0' in evs[0]['description'] and 'ska-low-cbf' not in evs[0]['description']
    assert 'CBF links added: S9-1' in evs[0]['description']  # Value changes ride with the release
    assert evs[0]['reference'].startswith('https://') and 'Tickets: SPRTS-299, SKB-12' in evs[0]['description']
    assert events.tickets(evs[2]) == ['LOW-1', 'SKB-12', 'SPRTS-299']  # tmdata's own tickets too
    assert evs[1]['stations'] == ['s9-1'] and evs[1]['title'] == 'S9-1 added to the production telmodel'
    assert evs[2]['stations'] == ['s9-1'] and evs[2]['title'] == 'Telmodel data: LOW-1: S9-1 cable delays'
    # Firmware: TPM from the spshw image, CBF per personality; none from or to unknown
    fw = lambda tpm, corr: {'tpm': tpm, 'cbf': {'corr': corr, 'pst': '1.0.6'} if corr else {}}
    f1 = dh.diff('e' * 40, '2025-07-01T00:00:00Z', 'LOW-3: fw', nxt | {'firmware': fw('6.7.1', '0.1.9')},
                 nxt | {'firmware': fw('8.0.0', 'dev package 12')})
    assert [e['title'] for e in f1] == ['TPM firmware 8.0.0', 'CBF firmware: corr dev package 12']
    assert 'corr: 0.1.9 → dev package 12' in f1[1]['description']
    assert dh.diff('f' * 40, '2025-07-02T00:00:00Z', 'x', nxt | {'firmware': fw('', '')}, nxt | {'firmware': fw('8.0.0', '1')}) == []
    assert dh.TPM_FW_RE.findall('FIRMWARE_VERSION = 6.2.1\nFIRMWARE_VERSION_NEW=12.0.0\n') == ['6.2.1', '12.0.0']
    assert dh.cbf_fw('x/ska-low-cbf-fw-corr-u55c-2.0.3.tar.gz y/ska-low-cbf-fw-pst/-/package_files/9/download') == {
        'corr': '2.0.3', 'pst': 'dev package 9'}
    # Values alone: a config event
    (cfg,) = dh.diff('c' * 40, '2025-06-02T09:00:00+08:00', 'LOW-2: thresholds', nxt,
                     nxt | {'values': nxt['values'] | {'north': {'x': 2}}})
    assert cfg['title'] == 'Config: LOW-2: thresholds' and 'north: x' in cfg['description']
    assert events.jira_keys('S8-1 SB02-05 sb02-05 UTF-8 LOW-2822', 'REL-3391, low-1 LOW-2822') == ['LOW-2822', 'REL-3391']
    assert events.tickets({'title': 'x', 'reference': 'SPRTS-1378', 'description': None}) == ['SPRTS-1378']

    # populate: add, then nothing, then update in place and drop what it no longer makes; others' events stay
    events.save(tmp_path, ev(), by='DP')
    saved, dropped = dh.populate(tmp_path, [rel, *evs])
    assert (len(saved), dropped) == (4, 0) and dh.populate(tmp_path, [rel, *evs]) == ([], 0)
    ids = {dh.url(e): e['id'] for e in events.load(tmp_path)}
    saved, dropped = dh.populate(tmp_path, [rel | {'title': 'Renamed'}])
    assert [e['id'] for e in saved] == [ids[dh.url(rel)]] and dropped == 3
    assert sorted(e['title'] for e in events.load(tmp_path)) == ['Renamed', 'S8-6 handed over']
