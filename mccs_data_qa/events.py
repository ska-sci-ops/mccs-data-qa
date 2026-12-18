"""events.py: Events on site (station construction and handover, maintenance, faults, outages, RFI, solar activity...)
that explain what the QA pages show.

Kept in `<db>/events.json`, next to set_tags.json, so every UI on the database and the acacia upload see them, and
it can be read or edited by hand:

    {"version": 1,
     "events": [{
        "id": "EV-2026-0007",               # Given on save: EV-<year of start>-<number>
        "title": "S8-6 handed over to operations",
        "type": "handover",                 # A key of TYPES
        "severity": "info",                 # A key of SEVERITIES
        "start": "2026-11-20T02:00:00Z",    # UTC
        "end": null,                        # UTC; null for a moment, or with "ongoing" for one not over yet
        "ongoing": false,
        "stations": ["s8-6"],               # Lower case; [] for the whole site
        "antennas": [],                     # e.g. "sb01-09", for an event on some antennas of those stations
        "description": "Longer text, free form",
        "reference": "SPRTS-1378 or a URL",
        "created": "...Z", "created_by": "DP", "updated": "...Z", "updated_by": "DP"}]}

Times are naive UTC pandas Timestamps once loaded. Free of the UI, so notebooks can call load() and affecting().
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
from pathlib import Path

import pandas as pd

VERSION = 1
# type: (label, icon, colour, what it covers)
TYPES = {
    'construction': ('Construction', 'construction', '#8d6e63', 'Station build-out: antennas, SPS, cabling added'),
    'handover': ('Handover', 'handshake', '#1e88e5', 'A station handed over to operations or commissioning'),
    'maintenance': ('Maintenance', 'build', '#7e57c2', 'Planned work on site'),
    'hardware_fault': ('Hardware fault', 'report_problem', '#e53935', 'Antenna, LNA, SPS, TPM, cable or clock fault'),
    'repair': ('Repair', 'healing', '#43a047', 'A fault fixed or a part replaced'),
    'software': ('Software change', 'system_update_alt', '#00897b', 'Firmware, software or control system change'),
    'configuration': ('Configuration change', 'tune', '#5c6bc0',
                      'Station configuration: delays, calibration, pointing, attenuation'),
    'outage': ('Outage', 'power_off', '#6d4c41', 'Power, network or cooling outage'),
    'rfi': ('RFI', 'cell_tower', '#f4511e', 'Radio frequency interference'),
    'solar': ('Solar activity', 'wb_sunny', '#fb8c00', 'Solar flare, radio burst or geomagnetic storm'),
    'weather': ('Weather', 'thunderstorm', '#546e7a', 'Storm, lightning, heat or wind'),
    'other': ('Other', 'event_note', '#757575', ''),
}
# severity: (label, colour, meaning)
SEVERITIES = {
    'info': ('Info', '#9aa0a6', 'Context: no effect on the data expected'),
    'minor': ('Minor', '#f9ab00', 'Some data affected: a few antennas, channels or minutes'),
    'major': ('Major', '#e8710a', "A station's data unusable for the period"),
    'critical': ('Critical', '#d93025', 'Data lost across the site'),
}
FIELDS = ('id', 'title', 'type', 'severity', 'start', 'end', 'ongoing', 'stations', 'antennas', 'description',
          'reference', 'created', 'created_by', 'updated', 'updated_by')
ID_RE = re.compile(r'^EV-(\d{4})-(\d+)$')
# Jira keys (SPRTS-1378, SKB-1621, LOW-2822, REL-3391...): upper case, as Jira writes them, so stations (S8-1) and
# antennas (SB02-05) are not taken for them. Links are https://jira.skatelescope.org/browse/<key> (report_ui.js).
JIRA_RE = re.compile(r'\b([A-Z][A-Z]+)-(\d+)\b')
NOT_JIRA = {'UTF', 'ISO', 'SHA', 'MD', 'RFC'}  # ponytail: known look-alikes; add to it as they turn up


def events_path(db: str | Path) -> Path:
    return Path(db) / 'events.json'


def utc(t) -> pd.Timestamp | None:
    """A time as a naive UTC Timestamp (a zone is converted to UTC), or None for blank or unreadable."""
    if t is None or (isinstance(t, str) and not t.strip()):
        return None
    try:
        ts = pd.Timestamp(t)
    except (ValueError, TypeError):
        return None
    if pd.isna(ts):
        return None
    return ts.tz_convert('UTC').tz_localize(None) if ts.tzinfo is not None else ts


def iso(t: pd.Timestamp | None) -> str | None:
    """A time as stored: 'yyyy-mm-ddThh:mm:ssZ'."""
    return None if t is None else t.strftime('%Y-%m-%dT%H:%M:%SZ')


def names(values) -> list[str]:
    """Station or antenna names as stored: lower case, no blanks or repeats, natural order."""
    from mccs_data_qa.calset import station_key

    if values is None:
        return []
    if isinstance(values, str):
        values = re.split(r'[,\s]+', values)
    return sorted({str(v).strip().lower() for v in values if str(v).strip()}, key=station_key)


def normalise(ev: dict) -> dict:
    """An event with every field, in stored form: known type and severity, lists of names, times in UTC."""
    out = {k: ev.get(k) for k in FIELDS}
    out['title'] = str(out['title'] or '').strip()
    out['type'] = out['type'] if out['type'] in TYPES else 'other'
    out['severity'] = out['severity'] if out['severity'] in SEVERITIES else 'info'
    out['ongoing'] = bool(out['ongoing'])
    for k in ('start', 'end', 'created', 'updated'):
        out[k] = iso(utc(out[k]))
    if out['ongoing']:
        out['end'] = None
    out['stations'], out['antennas'] = names(out['stations']), names(out['antennas'])
    for k in ('description', 'reference', 'created_by', 'updated_by', 'id'):
        out[k] = str(out[k] or '').strip()
    return out


def jira_keys(*texts: str) -> list[str]:
    """Jira keys in text, each once, in the order first named."""
    keys = (f'{p}-{n}' for t in texts for p, n in JIRA_RE.findall(t or '') if p not in NOT_JIRA)
    return list(dict.fromkeys(keys))


def tickets(ev: dict) -> list[str]:
    """The Jira tickets an event names in its title, reference or description."""
    return jira_keys(ev.get('title'), ev.get('reference'), ev.get('description'))


def problems(ev: dict) -> list[str]:
    """What is wrong with an event before it can be saved (empty if nothing)."""
    out = []
    if not str(ev.get('title') or '').strip():
        out.append('Give it a title.')
    start, end = utc(ev.get('start')), utc(ev.get('end'))
    if start is None:
        out.append('Give its start time (UTC).')
    if ev.get('end') and end is None:
        out.append('The end time is not a date and time.')
    if start is not None and end is not None and end < start:
        out.append('It ends before it starts.')
    if ev.get('type') not in TYPES:
        out.append(f'Pick a type: {", ".join(TYPES)}.')
    if ev.get('severity') not in SEVERITIES:
        out.append(f'Pick a severity: {", ".join(SEVERITIES)}.')
    return out


def load(db: str | Path) -> list[dict]:
    """Every event, normalised, oldest first; unreadable entries are left out. [] before any is saved."""
    path = events_path(db)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    items = data.get('events', []) if isinstance(data, dict) else data if isinstance(data, list) else []
    evs = [normalise(e) for e in items if isinstance(e, dict)]
    evs = [e for e in evs if e['start'] and e['id']]
    return sorted(evs, key=lambda e: (e['start'], e['id']))


def signature(db: str | Path) -> int | None:
    """The events file's version (mtime in ns), to tell when to read it again."""
    with contextlib.suppress(OSError):
        return events_path(db).stat().st_mtime_ns
    return None


def next_id(events: list[dict], start) -> str:
    """A new event's ID: EV-<year of its start>-<next number in that year>, e.g. EV-2026-0007."""
    year = (utc(start) or pd.Timestamp.utcnow()).year
    used = [int(m[2]) for e in events if (m := ID_RE.match(e.get('id', ''))) and int(m[1]) == year]
    return f'EV-{year}-{max(used, default=0) + 1:04d}'


def _write(db: Path, events: list[dict]):
    path = events_path(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp')
    tmp.write_text(json.dumps({'version': VERSION, 'events': events}, indent=1))
    os.replace(tmp, path)  # Readers (the pages, the acacia upload) never see half of it


@contextlib.contextmanager
def _locked(db: Path):
    """Other UIs on the database save events too: read and write theirs in turn."""
    lock = Path(db) / '.events.lock'  # Not the events file: _write() replaces that
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def save(db: str | Path, ev: dict, by: str = '') -> dict:
    """Add an event (no 'id', or an ID not saved yet) or replace the one with its ID. Returns it as saved.

    Raises:
        ValueError: If problems() finds any.
    """
    if errs := problems(ev):
        raise ValueError(' '.join(errs))
    now = iso(pd.Timestamp.now(tz='UTC'))
    with _locked(Path(db)):
        events = load(db)
        old = next((e for e in events if e['id'] == ev.get('id')), None)
        new = normalise(ev)
        if old is None:
            new['id'] = new['id'] or next_id(events, new['start'])
            new |= {'created': now, 'created_by': by}
        else:
            new |= {'created': old['created'], 'created_by': old['created_by']}
        new |= {'updated': now, 'updated_by': by}
        events = [e for e in events if e['id'] != new['id']] + [new]
        _write(Path(db), sorted(events, key=lambda e: (e['start'], e['id'])))
    return new


def delete(db: str | Path, event_id: str) -> bool:
    """Delete an event by ID; False if there was none."""
    with _locked(Path(db)):
        events = load(db)
        kept = [e for e in events if e['id'] != event_id]
        if len(kept) == len(events):
            return False
        _write(Path(db), kept)
    return True


def interval(ev: dict, now: pd.Timestamp | None = None) -> tuple[pd.Timestamp, pd.Timestamp]:
    """(start, end) of an event: an ongoing one runs to now; a moment ends where it starts."""
    start = utc(ev['start'])
    if ev.get('ongoing'):
        return start, max(start, now if now is not None else pd.Timestamp.now(tz='UTC').tz_localize(None))
    return start, utc(ev.get('end')) or start


def affecting(events: list[dict], stations=None, start=None, end=None) -> list[dict]:
    """The events touching any of these stations (whole-site events touch every station; None for any station),
    that overlap the start to end times (None for no limit)."""
    want = set(names(stations)) if stations is not None else None
    t0, t1 = utc(start), utc(end)
    out = []
    for e in events:
        if want is not None and e['stations'] and not want & set(e['stations']):
            continue
        a, b = interval(e)
        if (t1 is not None and a > t1) or (t0 is not None and b < t0):
            continue
        out.append(e)
    return out
