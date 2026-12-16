import json
import sys

import pandas as pd
import pytest

from mccs_data_qa import db_sync, obslog

# A stand-in rclone that copies between folders, with the flags upload() uses; acacia is $FAKE_REMOTE
FAKE_RCLONE = '''#!{py}
import fnmatch, os, shutil, sys
args = sys.argv[1:]
assert args[0] == 'copy', args
real = lambda p: p.replace('SKAO:/aa05/mccs-spider-search/db', os.environ['FAKE_REMOTE']).rstrip('/')
src, dst, flags = real(args[1]), real(args[2]), args[3:]
assert '--include' not in flags and '--exclude' not in flags  # rclone applies those in no fixed order
rules = [flags[i + 1] for i, f in enumerate(flags) if f == '--filter']
hit = lambda rel, pat: (fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(os.path.basename(rel), pat)
                        or (pat.endswith('/**') and rel.startswith(pat[:-2])))
def wanted(rel):  # rclone's --filter: the first rule that matches decides, a file no rule matches is copied
    for r in rules:
        if hit(rel, r[2:]):
            return r[0] == '+'
    return True
for root, _, files in os.walk(src):
    for f in files:
        p = os.path.join(root, f)
        rel = os.path.relpath(p, src)
        d = os.path.join(dst, rel)
        if not wanted(rel) or ('--ignore-existing' in flags and os.path.exists(d)):
            continue
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copy2(p, d)
'''


def log(rows):
    return pd.DataFrame(rows, columns=['Observation ID', 'pb-id', 'Station ID', 'intent', 'on_disk', 'size_mb'])


def test_merge_log():
    local = log([['e1', '1', 'S8-1', None, True, 1.0], ['e2', '1', 'S8-1', 'mine', True, 2.0]])
    remote = log([['e1', '1', 'S8-1', 'sweep', 'True', 1], ['e2', '1', 'S8-1', 'theirs', False, 2.0],
                  ['e3', '1', 'S9-2', 'new', True, 3.0]])
    merged, conflicts, raw = db_sync.merge_log(local, remote)
    # blank filled from the other side, 'True' and 1.0 are the same value, a row only on acacia is kept
    assert merged.loc['e1 / 1', 'intent'] == 'sweep' and len(merged) == 3 and 'e3 / 1' in merged.index
    assert sorted((c['key'], c['column'], c['local'], c['remote']) for c in conflicts) == [
        ('e2 / 1', 'intent', 'mine', 'theirs'), ('e2 / 1', 'on_disk', 'True', 'False')]
    assert merged.loc['e2 / 1', 'intent'] == 'mine'  # the local value stands until resolved


def test_merge_tags_and_events():
    assert db_sync.merge_tags({'a': ['x']}, {'a': ['y', 'x'], 'b': ['z']}) == {'a': ['x', 'y'], 'b': ['z']}
    ev = lambda t: {'id': 'EV-1', 'title': t, 'updated': '2026-01-01'}
    out, conflicts, raw = db_sync.merge_events({'events': [ev('mine')]}, {'events': [ev('theirs'), {'id': 'EV-2'}]})
    assert [e['id'] for e in out['events']] == ['EV-1', 'EV-2'] and len(conflicts) == 1
    assert raw[conflicts[0]['id']]['title'] == 'theirs'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    db, remote = tmp_path / 'db', tmp_path / 'acacia'
    db.mkdir()
    remote.mkdir()
    monkeypatch.setenv('FAKE_REMOTE', str(remote))
    exe = db / 'rclone'  # the binary in the database folder, which is what the MCCS server has
    exe.write_text(FAKE_RCLONE.format(py=sys.executable))
    exe.chmod(0o755)
    obslog.write(log([['e1', '1', 'S8-1', None, True, 1.0], ['e2', '1', 'S8-1', 'mine', True, 2.0]]), db / obslog.NAME)
    obslog.write(log([['e1', '1', 'S8-1', 'sweep', False, 1.0], ['e2', '1', 'S8-1', 'theirs', True, 2.0],
                      ['e3', '1', 'S9-2', 'new', True, 3.0]]), remote / obslog.NAME)
    (db / 'set_tags.json').write_text(json.dumps({'a': ['x']}))
    (remote / 'set_tags.json').write_text(json.dumps({'a': ['y'], 'b': ['z']}))
    (remote / '2026-01-01.parquet').write_text('theirs')  # a snapshot made by the other server
    (db / '2026-01-02.parquet').write_text('mine')
    return db, remote


def test_sync_asks_then_merges(setup):
    db, remote = setup
    before = obslog.read(db / obslog.NAME)
    assert db_sync.sync(db) == db_sync.NEEDS_REVIEW  # no terminal to ask on
    todo = json.loads((db / '.sync/conflicts.json').read_text())
    by = {(c['key'], c['column']): c['id'] for c in todo}
    assert sorted(by) == [('e1 / 1', 'on_disk'), ('e2 / 1', 'intent')]
    assert obslog.read(db / obslog.NAME).equals(before) and not (db / '.remote').exists()  # nothing changed

    (db / '.sync/resolutions.json').write_text(json.dumps({by['e1 / 1', 'on_disk']: 'remote', by['e2 / 1', 'intent']: 'local'}))
    assert db_sync.sync(db) == 0
    out = obslog.read(db / obslog.NAME).set_index('Observation ID')
    assert len(out) == 3 and out.loc['e1', 'intent'] == 'sweep'
    assert not out.loc['e1', 'on_disk'] and out.loc['e2', 'intent'] == 'mine'
    assert json.loads((db / 'set_tags.json').read_text()) == {'a': ['x', 'y'], 'b': ['z']}
    assert (db / '2026-01-01.parquet').read_text() == 'theirs'  # downloaded
    assert not (db / '.remote').exists() and not (db / '.sync').exists()  # cleaned up


def test_sync_on_conflict_local_and_remote(setup):
    db, _ = setup
    assert db_sync.sync(db, 'remote') == 0
    out = obslog.read(db / obslog.NAME).set_index('Observation ID')
    assert out.loc['e2', 'intent'] == 'theirs' and not out.loc['e1', 'on_disk']


def test_upload(setup):
    db, remote = setup
    assert db_sync.sync(db, 'local') == 0
    (remote / '2026-01-02.parquet').write_text('already on acacia')
    (db / 'x.xlsx').write_text('workbook')
    (db / 'calibration_sets.parquet').write_text('new sets')
    (remote / 'calibration_sets.parquet').write_text('old sets')
    (db / 'latest.csv').write_text('old')
    (db / 'latest.csv.bak').write_text('backup')
    db_sync.upload(db)
    assert obslog.read(remote / obslog.NAME).equals(obslog.read(db / obslog.NAME))  # merged log replaces theirs
    assert (remote / 'x.xlsx').read_text() == 'workbook'
    assert (remote / 'calibration_sets.parquet').read_text() == 'new sets'  # rebuilt from the merged log: replaces theirs
    assert (remote / '2026-01-02.parquet').read_text() == 'already on acacia'  # a snapshot is never overwritten
    assert not any((remote / n).exists() for n in ('rclone', 'latest.csv', 'latest.csv.bak', '.remote', '.sync'))


def test_no_rclone(tmp_path, monkeypatch):
    monkeypatch.setenv('PATH', str(tmp_path))
    with pytest.raises(FileNotFoundError, match='rclone not found'):
        db_sync.rclone_cmd(tmp_path)


def test_spider_cli(setup, tmp_path, monkeypatch):
    from mccs_data_qa import cli

    # main() resets the log handlers, which other tests' libraries hold ids of, so leave them alone
    monkeypatch.setattr(cli.logger, 'remove', lambda *a, **k: None)
    monkeypatch.setattr(cli.logger, 'add', lambda *a, **k: 0)
    db, remote = setup
    args = ['--no-spider', '--no-check-exists', f'--outdir={db}']
    with pytest.raises(SystemExit) as e:  # conflicts and no terminal: stop before anything is uploaded
        cli.main([str(tmp_path), *args])
    assert e.value.code == db_sync.NEEDS_REVIEW
    assert obslog.read(remote / obslog.NAME).set_index('Observation ID').loc['e2', 'intent'] == 'theirs'

    with pytest.raises(SystemExit) as e:  # the scan folder is missing
        cli.main([str(tmp_path), *args, '--scan-test-executions', f'--test-executions-dir={tmp_path / "none"}'])
    assert e.value.code == 1

    cli.main([str(tmp_path), *args, '--on-conflict=local'])  # settled one way: merged, then uploaded
    up = obslog.read(remote / obslog.NAME).set_index('Observation ID')
    assert up.loc['e2', 'intent'] == 'mine' and len(up) == 3
    assert (remote / '2026-01-02.parquet').read_text() == 'mine' and not (remote / 'rclone').exists()
