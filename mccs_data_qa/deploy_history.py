"""deploy_history.py (`mccs-deploy-history`): what production ran and how it was configured, mined from
ska-low-deploy's git history, as events in `<db>/events.json`.

Production is main's helmfile.d/helmfile.yaml.gotmpl, low-aa environment (aa0.5 before Oct 2025). Each merge to main
can give:

* release:  the low-aa version changed. Lists the components (ska-low chart dependencies) whose version changed.
* stations: station datasets added to or dropped from the deployed telmodel.
* firmware: the TPM FPGA firmware (bundled in the ska-low-mccs-spshw image; each TPM loads one of them by its BIOS
            version) or the CBF Alveo firmware (ska-low-cbf-proc's per-personality defaults: corr, pss, pst, then
            the ska-low and deploy values' overrides) changed. Every release lists both.
* tmdata:   the ska-low-tmdata ref moved (delays, layout, station config). Lists its commits; stations it touched.
* config:   production values (values/<env>/north.yaml, south.yaml, config/config-<env>.yaml) changed with no release:
            the MR title, the changed value paths and any CBF station links added or removed.

Jira tickets (SPRTS, SKB, LOW, REL...) the merge's branch or message names are listed in each event's description;
the events table links them, and any others in the event's text (e.g. tmdata commits), to jira.skatelescope.org.

The script owns the events it makes (created_by 'mccs-deploy-history'): a run adds new ones, updates changed ones and
drops ones it no longer makes, so hand edits to them are lost. Other events are left alone.

    mccs-deploy-history ~/Data/gitlab/ska-low-deploy [--db db] [--ref main]

Needs `git` and `yq` (mikefarah) on the PATH, and gitlab.com (public API) for the ska-low, spshw and cbf-proc charts
and ska-low-tmdata.
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request

import yaml

from mccs_data_qa import events
from mccs_data_qa.station_ids import sid_map

BY = 'mccs-deploy-history'
HELMFILE = 'helmfile.d/helmfile.yaml.gotmpl'
VALUES = {'north': 'helmfile.d/values/{env}/north.yaml', 'south': 'helmfile.d/values/{env}/south.yaml',
          'config': 'helmfile.d/config/config-{env}.yaml'}
ENVS = ('low-aa', 'aa0.5')  # Production's name now, then before Oct 2025
DEPLOY = 'https://gitlab.com/ska-telescope/ska-low-deploy/-/'
API = 'https://gitlab.com/api/v4/projects/'
STATION_RE = re.compile(r'\bs(\d{1,2}-\d{1,2})\b', re.I)
BRANCH_RE = re.compile(r"^Merge branch '([a-z][a-z]+-\d+)", re.I)  # 'sprts-1339-etcd' names SPRTS-1339
SHOW = 12  # Value paths listed per config event
LOW, SPSHW = 'ska-telescope/ska-low', 'ska-telescope/mccs/ska-low-mccs-spshw'
CBF_PROC = 'ska-telescope/low-cbf/ska-low-cbf-proc'
TPM_FW_RE = re.compile(r'^FIRMWARE_VERSION\w*\s*[?:]?=\s*([\d.]+)', re.M)  # Makefile, later download_firmware.sh
# An artefact (ska-low-cbf-fw-corr-u55c-2.0.3.tar.gz) or a dev package (.../ska-low-cbf-fw-corr/-/package_files/123/...)
CBF_FW_RE = re.compile(r'ska-low-cbf-fw-(corr|pss|pst)(?:-u55c)?-(\d[\w.]*?)\.tar\.gz'
                       r'|ska-low-cbf-fw-(corr|pss|pst)/-/package_files/(\d+)')


def git(repo: str, *args: str, check=True) -> str:
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=check).stdout


def environment(repo: str, sha: str) -> tuple[str, dict]:
    """(name, values) of the production environment in the helmfile at a commit."""
    text = git(repo, 'show', f'{sha}:{HELMFILE}')
    # ponytail: yq can't parse go-template; the environments block comes before the first {{ ... }}, so cut there
    head = text.split('{{', 1)[0].rsplit('\n', 1)[0]
    out = subprocess.run(['yq', '-o=json', '-I=0', 'select(.environments) | .environments'], input=head,
                         capture_output=True, text=True, check=True).stdout
    envs = json.loads(out.splitlines()[0])
    name = next(n for n in ENVS if n in envs)
    return name, envs[name]['values'][0]


def snapshot(repo: str, sha: str) -> dict:
    """What production was at a commit: version, telmodel source and datasets, and its values files."""
    name, env = environment(repo, sha)
    tm = env.get('telmodel', [{}])[0]
    vals = {k: yaml.safe_load(git(repo, 'show', f'{sha}:{p.format(env=name)}', check=False) or '{}') or {}
            for k, p in VALUES.items()}
    return {'version': env.get('version', ''), 'source': tm.get('source', ''), 'datasets': tm.get('datasets', []),
            'values': vals}


def gitlab(path: str):
    """A GitLab API GET (public projects); None for 404."""
    try:
        with urllib.request.urlopen(API + path, timeout=30) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return body.decode() if path.endswith('/raw') or '/raw?' in path else json.loads(body)


def raw(project: str, path: str, version: str) -> str:
    """A file of a project at a release, e.g. 32.5.0, or a dev build of it, 32.6.0-dev.ce95b739b ('' if none)."""
    m = re.search(r'-dev\.c([0-9a-f]{7,})$', version)
    ref = m[1] if m else version  # A dev build is the project at that commit
    q = urllib.parse.quote
    return gitlab(f'{q(project, safe="")}/repository/files/{q(path, safe="")}/raw?ref={q(ref)}') or ''


@functools.cache
def components(version: str) -> dict[str, str]:
    """{chart: version} the ska-low umbrella chart pins at a release."""
    deps = (yaml.safe_load(raw(LOW, 'charts/ska-low/Chart.yaml', version)) or {}).get('dependencies', [])
    return {d.get('alias') or d['name']: str(d.get('version', '')) for d in deps}


def _vkey(v: str):
    return [int(x) for x in re.findall(r'\d+', v)]


@functools.cache
def tpm_firmware(spshw: str) -> str:
    """The TPM FPGA firmware versions an ska-low-mccs-spshw release bundles, e.g. '10.0.0, 12.0.0' ('' unknown)."""
    text = ''.join(raw(SPSHW, f, spshw) for f in ('Makefile', 'download_firmware.sh')) if spshw else ''
    return ', '.join(sorted(set(TPM_FW_RE.findall(text)), key=_vkey))


def cbf_fw(text: str) -> dict[str, str]:
    """{personality: version} of the CBF firmware URLs in text, the last of each winning."""
    return {m[1] or m[3]: m[2] or f'dev package {m[4]}' for m in CBF_FW_RE.finditer(text)}


@functools.cache
def cbf_defaults(version: str) -> dict[str, str]:
    """The CBF firmware a release deploys before environment overrides: cbf-proc's defaults, then ska-low's."""
    proc = components(version).get('ska-low-cbf-proc', '')
    chart = raw(CBF_PROC, 'charts/ska-low-cbf-proc/values.yaml', proc) if proc else ''
    return cbf_fw(chart) | cbf_fw(raw(LOW, 'charts/ska-low/values.yaml', version))


def firmware(snap: dict) -> dict:
    """{'tpm': '10.0.0, 12.0.0', 'cbf': {'corr': '2.0.3', ...}} production ran at a snapshot."""
    ver = snap['version']
    return {'tpm': tpm_firmware(components(ver).get('ska-low-mccs-spshw', '')) if ver else '',
            'cbf': (cbf_defaults(ver) if ver else {}) | cbf_fw(json.dumps(snap['values'], default=str))}


def cbf_text(fw: dict) -> str:
    return ', '.join(f'{k} {v}' for k, v in sorted(fw.items())) or 'not pinned in the charts (cbf-proc < 0.19 chose at run time)'


def tmdata_changes(old: str, new: str) -> tuple[list[str], list[str]] | None:
    """(commit titles, files changed) between two telmodel sources 'gitlab://gitlab.com/<project>?<ref>#<dir>'."""
    (proj, a), (_, b) = (re.match(r'gitlab://gitlab\.com/([^?]+)\?([^#]+)', s).groups() for s in (old, new))
    q = urllib.parse.urlencode({'from': a, 'to': b, 'straight': 'true'})
    cmp = gitlab(f'{urllib.parse.quote(proj, safe="")}/repository/compare?{q}')
    if cmp is None:
        return None
    titles = [c['title'] for c in cmp['commits'] if not c['title'].startswith('Merge branch')]
    return titles, [d['new_path'] for d in cmp['diffs']]


def changed(a, b, path=()):
    """Dotted paths where two parsed YAML documents differ (a list counts as one value)."""
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(a.keys() | b.keys(), key=str):
            yield from changed(a.get(k), b.get(k), (*path, str(k)))
    elif a != b:
        yield '.'.join(path)


def stations_in(*texts: str) -> list[str]:
    """Station names (s8-1) mentioned in text or file paths."""
    return events.names(f's{m}' for t in texts for m in STATION_RE.findall(t))


def tickets(subject: str, body: str) -> list[str]:
    """Jira keys a commit names: its branch ('sprts-1339-etcd' → SPRTS-1339), then its message."""
    m = BRANCH_RE.match(subject)
    return events.jira_keys(m[1].upper() if m else '', body)


def url(ev: dict) -> str:
    """The commit URL an event of this script is matched on: the last word of its reference."""
    return ev['reference'].split()[-1] if ev['reference'] else ''


def cbf_links(doc) -> set[str]:
    """Stations with a CBF switch link in a values document ('... link=stn_345' → 's8-1')."""
    return {sid_map.get(n, f'stn_{n}').lower() for n in re.findall(r'link=stn_(\d+)', json.dumps(doc, default=str))}


def diff(sha: str, when: str, mr: str, old: dict | None, new: dict, keys: list[str] = ()) -> list[dict]:
    """The events one merge makes, from production before (None for the first) and after it; `keys`, the Jira
    tickets of the merge, are listed in each (events.tickets() finds them there, with any in the event's own text)."""
    out = _diff(sha, when, mr, old, new)
    for ev in out:
        if keys:
            ev['description'] += f'\nTickets: {", ".join(keys)}'
    return out


def _diff(sha: str, when: str, mr: str, old: dict | None, new: dict) -> list[dict]:
    ref, base = DEPLOY + 'commit/' + sha, {'severity': 'info', 'start': when, 'stations': []}
    note = f'{mr} ({sha[:9]})'
    out = []
    ver, prev = new['version'], (old or {}).get('version', '')
    if ver and ver != prev:
        a, b = components(prev) if prev else {}, components(ver)
        lines = [f'{k}: {a.get(k, "-")} → {b.get(k, "-")}' for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)]
        fw = new.get('firmware', {})
        out.append(base | {'type': 'software', 'reference': ref + '#release', 'title': f'Production software {ver}',
                           'description': '\n'.join([f'low-aa {prev or "(none)"} → {ver}: {note}',
                                                     'Components changed:' if lines else 'Components: unknown', *lines,
                                                     f'TPM firmware: {fw.get("tpm") or "unknown"}',
                                                     f'CBF firmware: {cbf_text(fw.get("cbf", {}))}'])})
    if old is None:
        return out
    fo, fn = old.get('firmware', {}), new.get('firmware', {})
    if fo.get('tpm') and fn.get('tpm') and fo['tpm'] != fn['tpm']:  # Not from or to unknown
        spshw = components(ver).get('ska-low-mccs-spshw', '?')
        out.append(base | {'type': 'software', 'reference': ref + '#tpm-firmware', 'title': f'TPM firmware {fn["tpm"]}',
                           'description': f'TPM FPGA firmware {fo["tpm"]} → {fn["tpm"]}, in ska-low-mccs-spshw {spshw}'
                                          f' (a TPM loads one by its BIOS version): {note}'})
    a, b = fo.get('cbf') or {}, fn.get('cbf') or {}
    if a and b and (moved := [k for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)]):
        out.append(base | {'type': 'software', 'reference': ref + '#cbf-firmware',
                           'title': 'CBF firmware: ' + ', '.join(f'{k} {b.get(k, "removed")}' for k in moved),
                           'description': '\n'.join([note, *(f'{k}: {a.get(k, "-")} → {b.get(k, "-")}' for k in moved)])})
    was, now = (set(stations_in(*s['datasets'])) for s in (old, new))
    for kind, stns in (('added to', now - was), ('dropped from', was - now)):
        if stns:
            stns = events.names(stns)
            out.append(base | {'type': 'configuration', 'reference': ref + f'#stations-{kind.split()[0]}',
                               'stations': stns, 'description': note,
                               'title': f'{", ".join(s.upper() for s in stns)} {kind} the production telmodel'})
    if new['source'] != old['source'] and (tm := tmdata_changes(old['source'], new['source'])):
        titles, files = tm
        if data := [f for f in files if f.startswith('tmdata/')]:  # Else only CI or scripts: nothing deployed changed
            out.append(base | {
                'type': 'configuration', 'reference': ref + '#tmdata', 'stations': stations_in(*titles, *data),
                'title': 'Telmodel data: ' + (titles[0] if titles else new['source'].split('?')[1])
                         + (f' (+{len(titles) - 1} more)' if len(titles) > 1 else ''),
                'description': '\n'.join([f'{old["source"]} → {new["source"]}: {note}', *titles, 'Files:', *data])})
    if any(old['values'].values()) and any(new['values'].values()):  # Not across the aa0.5 → low-aa rename
        paths = [f'{f}: {p}' for f in new['values'] for p in changed(old['values'][f], new['values'][f])]
        links = [f'CBF links {k}: {", ".join(events.names(s)).upper()}' for k, s in (
            ('added', cbf_links(new['values']) - cbf_links(old['values'])),
            ('removed', cbf_links(old['values']) - cbf_links(new['values']))) if s]
        if paths and not (ver and ver != prev):  # A release's value changes go with the release
            more = [f'… and {len(paths) - SHOW} more'] if len(paths) > SHOW else []
            out.append(base | {'type': 'configuration', 'reference': ref + '#config', 'title': f'Config: {mr}',
                               'stations': stations_in(mr, *paths, *links),
                               'description': '\n'.join([note, *links, 'Values changed:', *paths[:SHOW], *more])})
        elif links and out:
            out[0]['description'] += '\n' + '\n'.join(links)
    return out


def history(repo: str, ref: str = 'main') -> list[dict]:
    """Every event from the merges to `ref` that touched production's helmfile or values, oldest first."""
    paths = [HELMFILE, *(p.format(env=e) for p in VALUES.values() for e in ENVS)]
    log = git(repo, 'log', '--first-parent', '--reverse', '--format=%H%x1f%cI%x1f%s%x1f%b%x1e', ref, '--', *paths)
    out, old = [], None
    for rec in filter(str.strip, log.split('\x1e')):
        sha, when, subject, body = rec.strip().split('\x1f')
        mr = next((ln for ln in body.splitlines() if ln.strip() and not ln.startswith('See merge')), subject).strip()
        try:
            new = snapshot(repo, sha)
        except (subprocess.CalledProcessError, StopIteration):  # No helmfile yet, or no production environment
            continue
        new['firmware'] = firmware(new)
        out += diff(sha, when, mr, old, new, tickets(subject, body))
        old = new
    return out


def populate(db: str, evs: list[dict]) -> tuple[list[dict], int]:
    """Make the script's events in `db` these: (events added or changed, how many dropped). Matched on url()."""
    mine = {url(e): e for e in events.load(db) if e['created_by'] == BY}
    keys = ('title', 'type', 'severity', 'start', 'stations', 'description', 'reference')
    stale = mine.keys() - {url(e) for e in evs}
    for ref in stale:  # Events it no longer makes; first, so their IDs are free again
        events.delete(db, mine.pop(ref)['id'])
    saved = []
    for ev in evs:
        old = mine.get(url(ev))
        if old and all(old[k] == events.normalise(ev)[k] for k in keys):
            continue
        saved.append(events.save(db, ev | ({'id': old['id']} if old else {}), by=BY))
    return saved, len(stale)


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('repo', help='A checkout of ska-low-deploy (pull it first)')
    p.add_argument('--db', default='db')
    p.add_argument('--ref', default='main')
    a = p.parse_args()
    saved, dropped = populate(a.db, history(a.repo, a.ref))
    for e in saved:
        print(e['start'], e['id'], e['title'])
    print(f'{len(saved)} saved, {dropped} dropped')


if __name__ == '__main__':
    main()
