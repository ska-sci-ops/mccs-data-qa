"""db_sync.py: Keep the database folder and acacia in step.

The MCCS server (raw data, test_executions) and the data analysis server both add to `<db>`, so before it goes up
sync() downloads what is on acacia, merges the two and, where the same cell holds different values on both sides,
asks which to keep:

* latest.parquet: rows are matched on Observation ID and pb-id; every row of either side is kept, a blank cell is
  filled from the other side, and two different values are a conflict.
* set_tags.json: each set's tags are the union of both sides'. events.json: events are matched on their id; an event
  that differs on the two sides is a conflict.
* Files on acacia that are not here are downloaded. The workbooks and calibration_sets*.parquet are not merged: mccs-analyse rebuilds them
  from the merged log after this.

upload() then copies the folder up: the merged log, tags, events and workbooks over what is there, anything else only
if acacia lacks it. The rclone binary is `<db>/rclone` (else `rclone` on the PATH), with `<db>/rclone.conf` if present.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
from loguru import logger

from . import obslog

REMOTE = 'SKAO:/aa05/mccs-spider-search/db'
NEEDS_REVIEW = 3  # Exit code of an update that stopped on conflicts
KEY = ('Observation ID', 'pb-id')
TAGS, EVENTS = 'set_tags.json', 'events.json'
WORK = ('.remote', '.sync')  # Scratch folders in <db>: acacia's copy, and the conflicts and their resolutions
# Never uploaded
EXCLUDE = ['rclone', 'rclone.conf', '*.bak*', '*.tmp', 'latest.csv', '.remote/**', '.sync/**']
# Uploaded over what is on acacia, because sync() has merged them
MERGED = ['latest.parquet', 'calibration_sets.parquet', 'calibration_set_details.parquet', TAGS, EVENTS, '*.xlsx']


# ---- rclone

def rclone_cmd(db: str | Path) -> list[str]:
    """The rclone command: `<db>/rclone` (the MCCS server has no global rclone), else the one on the PATH."""
    mine = Path(db) / 'rclone'
    exe = str(mine.resolve()) if mine.is_file() else shutil.which('rclone')
    if not exe:
        raise FileNotFoundError(f'rclone not found: put the binary at {mine} or on the PATH')
    conf = Path(db) / 'rclone.conf'
    return [exe] + (['--config', str(conf.resolve())] if conf.is_file() else [])


def _rclone(db, *args: str):
    cmd = [*rclone_cmd(db), *args]
    logger.info('rclone ' + ' '.join(cmd[1:]))
    subprocess.run(cmd, check=True)


def upload(db: str | Path):
    """Copy the database folder to acacia: the merged files over what is there, anything else only if it is new."""
    # --filter rules, not --include and --exclude: rclone applies those in no fixed order. First match wins.
    skip = [f'- {e}' for e in EXCLUDE]
    only_merged = [*skip, *(f'+ {m}' for m in MERGED), '- *']
    _rclone(db, 'copy', f'{db}/', REMOTE, '--ignore-existing', *[a for r in skip for a in ('--filter', r)])
    _rclone(db, 'copy', f'{db}/', REMOTE, *[a for r in only_merged for a in ('--filter', r)])


# ---- Merging

def _blank(s: pd.Series) -> pd.Series:
    return s.isna() | (s.astype(str).str.strip() == '')


def _same(a, b) -> bool:
    """Equal as numbers if both are, else as text ('True' and True are the same value)."""
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-12)
    except (TypeError, ValueError):
        return str(a).strip().lower() == str(b).strip().lower()


def _conflict(file: str, key: str, column: str, local, remote) -> dict:
    # The id includes the values, so a resolution only ever applies to the conflict it was made on
    h = hashlib.sha1(f'{local}\x00{remote}'.encode()).hexdigest()[:8]
    return {'id': f'{file}|{key}|{column}|{h}', 'file': file, 'key': key, 'column': column,
            'local': str(local), 'remote': str(remote)}


def _keyed(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    pb = df['pb-id'].fillna('').astype(str) if 'pb-id' in df else ''
    df['pb-id'] = pb
    df.index = df['Observation ID'].astype(str) + (' / ' + df['pb-id']).where(df['pb-id'] != '', '')
    return df[~df.index.duplicated(keep='last')]


def merge_log(local: pd.DataFrame, remote: pd.DataFrame) -> tuple[pd.DataFrame, list[dict], dict]:
    """(merged log indexed by row key, conflicts, the remote value of each conflict by id). Conflicting cells keep
    the local value."""
    L, R = _keyed(local), _keyed(remote)
    cols = list(L.columns) + [c for c in R.columns if c not in L.columns]
    out = L.reindex(columns=cols).astype(object)
    both = L.index.intersection(R.index)
    conflicts, raw = [], {}
    for c in R.columns:
        lv, rv = out.loc[both, c], R.loc[both, c]
        lb, rb = _blank(lv), _blank(rv)
        out.loc[both[lb & ~rb], c] = rv[lb & ~rb]
        for k in both[~lb & ~rb & (lv.astype(str) != rv.astype(str))]:
            if not _same(lv[k], rv[k]):
                cf = _conflict(obslog.NAME, k, c, lv[k], rv[k])
                conflicts.append(cf)
                raw[cf['id']] = rv[k]
    merged = pd.concat([out, R.loc[R.index.difference(L.index)].reindex(columns=cols).astype(object)])
    return merged, conflicts, raw


def merge_tags(local: dict, remote: dict) -> dict:
    return {s: list(dict.fromkeys([*local.get(s, []), *remote.get(s, [])])) for s in {**remote, **local}}


def merge_events(local: dict, remote: dict) -> tuple[dict, list[dict], dict]:
    """(merged events file, conflicts, the remote event of each conflict by id). An event on both sides that
    differs keeps the local one until resolved."""
    mine = {e['id']: e for e in local.get('events', [])}
    conflicts, raw = [], {}
    for e in remote.get('events', []):
        if e['id'] not in mine:
            mine[e['id']] = e
        elif e != mine[e['id']]:
            cf = _conflict(EVENTS, e['id'], 'event', json.dumps(mine[e['id']], sort_keys=True),
                           json.dumps(e, sort_keys=True))
            # Shown to the user: the title and when each was last edited
            cf['local'], cf['remote'] = (f'{v.get("title", "")} (updated {v.get("updated", "?")})' for v in (mine[e['id']], e))
            conflicts.append(cf)
            raw[cf['id']] = e
    return {**local, **remote, 'events': list(mine.values())}, conflicts, raw


# ---- Sync

def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def _write_json(p: Path, data):
    tmp = p.with_name(f'.{p.name}.tmp')
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, p)


def pending(db: str | Path) -> list[dict]:
    """The conflicts a stopped sync() left in `<db>/.sync/conflicts.json`, for the UI to put to the user."""
    return _read_json(Path(db) / '.sync' / 'conflicts.json') or []


def save_resolutions(db: str | Path, choice: dict):
    """Record the user's answers (conflict id -> 'local' | 'remote'), for the next sync()."""
    work = Path(db) / '.sync'
    work.mkdir(exist_ok=True)
    _write_json(work / 'resolutions.json', _read_json(work / 'resolutions.json') | choice)


def _ask(conflicts: list[dict]) -> dict:
    """Ask on the terminal: l, r, or L / R for this and every conflict after it."""
    out, rest = {}, None
    for n, c in enumerate(conflicts, 1):
        if rest is None:
            print(f"\n[{n}/{len(conflicts)}] {c['file']}  {c['key']}  {c['column']}\n  local:  {c['local']}\n  acacia: {c['remote']}")
            a = ''
            while a not in ('l', 'r', 'L', 'R'):
                a = input('Keep (l)ocal or (r)emote? (L / R: this and all the rest) ').strip()
            if a in ('L', 'R'):
                rest = a
            out[c['id']] = 'local' if a.lower() == 'l' else 'remote'
        else:
            out[c['id']] = 'local' if rest == 'L' else 'remote'
    return out


def _choose(conflicts: list[dict], on_conflict: str, work: Path) -> dict | None:
    """The choice (id -> 'local' | 'remote') for every conflict, or None if some are still undecided."""
    if not conflicts or on_conflict in ('local', 'remote'):
        return {c['id']: on_conflict for c in conflicts}
    saved = _read_json(work / 'resolutions.json')
    todo = [c for c in conflicts if saved.get(c['id']) not in ('local', 'remote')]
    if todo and on_conflict == 'ask' and sys.stdin.isatty():
        saved |= _ask(todo)
        todo = []
    if todo:
        work.mkdir(exist_ok=True)
        _write_json(work / 'conflicts.json', todo)
        return None
    return saved


def sync(db: str | Path, on_conflict: str = 'ask') -> int:
    """Download acacia's copy of db, merge it into db, and settle the conflicts. Returns 0, or NEEDS_REVIEW if
    conflicts are left for the UI: they are in `<db>/.sync/conflicts.json`, and the answers go in resolutions.json
    (id -> 'local' | 'remote'), then sync() runs again. Nothing in db changes until every conflict is settled."""
    db = Path(db)
    remote, work = db / '.remote', db / '.sync'
    try:
        shutil.rmtree(remote, ignore_errors=True)
        _rclone(db, 'copy', f'{REMOTE}/', str(remote))
        conflicts, raw, writes = [], {}, []

        rlog, llog = obslog.latest(remote), obslog.latest(db)
        if rlog.exists() and llog.exists():
            merged, cf, rw = merge_log(obslog.read(llog), obslog.read(rlog))
            conflicts += cf
            raw |= rw
            writes.append(('log', merged))
        if (remote / TAGS).exists():
            writes.append(('tags', merge_tags(_read_json(db / TAGS), _read_json(remote / TAGS))))
        if (remote / EVENTS).exists():
            ev, cf, rw = merge_events(_read_json(db / EVENTS), _read_json(remote / EVENTS))
            conflicts += cf
            raw |= rw
            writes.append(('events', ev))

        choice = _choose(conflicts, on_conflict, work)
        if choice is None:
            todo = _read_json(work / 'conflicts.json') or []
            logger.warning(f'{len(todo)} conflicts between {db} and acacia: choose which to keep in the report UI '
                           f'(Browse sets > Resolve conflicts), or run with --on-conflict local|remote')
            return NEEDS_REVIEW

        remote_wins = [c for c in conflicts if choice[c['id']] == 'remote']
        for kind, data in writes:
            if kind == 'log':
                for c in remote_wins:
                    if c['file'] == obslog.NAME:
                        data.at[c['key'], c['column']] = raw[c['id']]
                data = data.reset_index(drop=True)
                obslog.write(data, db / obslog.NAME)
            elif kind == 'tags':
                _write_json(db / TAGS, data)
            else:
                for c in remote_wins:
                    if c['file'] == EVENTS:
                        data['events'] = [raw[c['id']] if e['id'] == c['key'] else e for e in data['events']]
                _write_json(db / EVENTS, data)
        # What acacia has and this folder lacks, e.g. dated snapshots made by the other server
        skip = {obslog.NAME, 'latest.csv', TAGS, EVENTS, 'rclone', 'rclone.conf'}
        for f in remote.rglob('*'):
            rel = f.relative_to(remote)
            if f.is_file() and str(rel) not in skip and not (db / rel).exists():
                (db / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, db / rel)
        shutil.rmtree(work, ignore_errors=True)
        logger.info(f'Merged with acacia: {len(conflicts)} conflicts settled')
        return 0
    finally:
        shutil.rmtree(remote, ignore_errors=True)
