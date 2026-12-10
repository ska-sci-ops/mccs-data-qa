"""disk: Disk reads shared by every page of a UI that polls the disk, and safe JSON writes.

The pages poll several times a second each. disk_cache() shares the reads of every tab for DISK_TTL s, and warm()
re-reads them in a worker thread once WARM_AGE s old, so a page's tick finds them cached instead of blocking the
event loop.

Reads of a set's files (set_cache()) are kept until the set changes instead, so the disk is read for the sets
that changed, not for every set listed. A set changes when:
- this process writes to it: write_json() and disk_changed(set) drop its reads, read again at their next use;
- another UI on the same root writes to it: each UI appends the sets it changes to its own file in
  <root>/.ui-changes/, and tail_changes() reads the other UIs' new lines (inotify can't see other machines'
  writes to a network folder);
- anything else does (a script run by hand): sweep() re-reads the oldest reads, a few at a time, as a backstop.
The selected set is re-read every few seconds as well (refresh_sets()), as before.
"""

import contextlib
import functools
import heapq
import json
import os
import socket
import threading
import time
from pathlib import Path

import yaml
from loguru import logger

DISK_TTL = 5.0
WARM_AGE = 1.5
WARM_EVERY = 2.0  # s between a page's worker-thread re-reads
YAML_LOADER = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)  # libyaml's C loader, ~10x faster, where installed

_DISK_GEN = [0]  # Bumped by disk_changed(): cached reads from before are not used
_WARMING = threading.local()
SET_CACHE_ON = True  # Off in tests, which write files straight to disk and read them back at once
SWEEP_READS = 20  # set_cache() entries re-read per sweep(), so other writers' changes show however many sets
_SET_CACHES = []  # (fn, cache) of every set_cache() function
_SET_GEN = [0]  # Bumped when a set's reads are dropped: a read that one overtook is not kept
CHANGES = {'dir': None, 'root': None, 'seen': {}}  # The change files of the UIs on this root, and how far each was read
CHANGES_DAYS = 1  # Change files of UIs stopped this long ago are deleted


def disk_cache(fn):
    """Cache what fn reads from disk, per arguments, shared by every tab and page for DISK_TTL s.

    Changes made by this process call disk_changed() (write_json() does), so they show at once; changes made by
    other processes show within DISK_TTL s. Under warm(), entries over WARM_AGE s old are read again, in the worker
    thread.
    Entries are never evicted, only replaced: one per folder seen, fine for thousands of sets.
    """
    cache = {}

    @functools.wraps(fn)
    def cached(*args):
        gen, now = _DISK_GEN[0], time.monotonic()
        max_age = WARM_AGE if getattr(_WARMING, 'on', False) else DISK_TTL
        hit = cache.get(args)
        if hit is not None and hit[0] == gen and now - hit[1] < max_age:
            return hit[2]
        value = fn(*args)
        if _DISK_GEN[0] == gen:  # Not kept if the disk changed while it was read (e.g. by a thread, mid-write)
            cache[args] = (gen, now, value)
        return value

    return cached


def disk_changed(*sets: Path):
    """Drop every disk_cache() entry, and the set_cache() entries of these sets, after this process changed files
    the pages show; and tell the other UIs on the root that these sets changed."""
    _DISK_GEN[0] += 1
    for s in sets:
        _drop_set(s)
        announce(s)


def set_of_file(path: Path) -> Path | None:
    """The set folder a file is in (the folder holding its reports/ folder), or None if it isn't in one."""
    return next((p.parent for p in path.parents if p.name == 'reports'), None)


def set_cache(fn):
    """Cache what fn reads from a set's files, per arguments, until the set changes (see the module docstring).

    fn's first argument is the set folder or a path in it.
    """
    cache = {}

    @functools.wraps(fn)
    def cached(*args):
        if not SET_CACHE_ON:
            return fn(*args)
        hit = cache.get(args)
        if hit is not None:
            return hit[1]
        gen = _SET_GEN[0]
        value = fn(*args)
        if _SET_GEN[0] == gen:  # Not kept if the set changed while it was read
            cache[args] = (time.monotonic(), value)
        return value

    _SET_CACHES.append((fn, cache))
    return cached


def _in_sets(args: tuple, sets: list[Path]) -> bool:
    return bool(args) and isinstance(args[0], Path) and any(args[0].is_relative_to(s) for s in sets)


def _drop_set(s: Path):
    """Drop a set's set_cache() entries, read again at their next use."""
    _SET_GEN[0] += 1
    for _, cache in _SET_CACHES:
        for k in [k for k in list(cache) if _in_sets(k, [s])]:
            cache.pop(k, None)


def _reread(entries: list):
    """Read (fn, cache, args) entries again, keeping the old value until the new one is read."""
    for fn, cache, args in entries:
        gen = _SET_GEN[0]
        try:
            value = fn(*args)
        except Exception:  # E.g. the set was deleted: read (and raise) at the next use instead
            cache.pop(args, None)
            continue
        if _SET_GEN[0] == gen:
            cache[args] = (time.monotonic(), value)


def refresh_sets(sets: list[Path]):
    """Read the set_cache() entries of these sets again, in a worker thread: the pages show the old values until then."""
    sets = [s for s in sets if s is not None]
    if sets:
        _reread([(fn, cache, k) for fn, cache in _SET_CACHES for k in list(cache) if _in_sets(k, sets)])


def sweep(n: int = SWEEP_READS):
    """Read the n oldest set_cache() entries again, in a worker thread: changes nothing announced show eventually,
    at a disk cost that doesn't grow with the number of sets."""
    entries = [(hit[0], fn, cache, k) for fn, cache in _SET_CACHES for k, hit in list(cache.items())]
    _reread([(fn, cache, k) for _, fn, cache, k in heapq.nsmallest(n, entries, key=lambda e: e[0])])


def start_changes(root: Path):
    """Start sharing set changes with the other UIs on this root, through <root>/.ui-changes/<host>-<pid>.log."""
    d = root / '.ui-changes'
    try:
        d.mkdir(exist_ok=True)
        for f in d.glob('*.log'):  # Old UIs' files; the others' lines from before this UI started are not needed
            age = time.time() - f.stat().st_mtime
            if age > CHANGES_DAYS * 86400:
                f.unlink(missing_ok=True)
            else:
                CHANGES['seen'][f.name] = f.stat().st_size
    except OSError as err:
        logger.warning(f'Cannot share set changes with other UIs in {d}: {err!r}')
        return
    CHANGES.update(dir=d, root=root, me=f'{socket.gethostname()}-{os.getpid()}.log')


def announce(s: Path):
    """Tell the other UIs on the root that a set changed: a line in this UI's own change file, which only this
    process appends to (appends from several machines to one file can interleave on a network folder)."""
    if CHANGES['dir'] is None:
        return
    name = str(s.relative_to(CHANGES['root'])) if s.is_relative_to(CHANGES['root']) else str(s)
    try:
        with open(CHANGES['dir'] / CHANGES['me'], 'a') as f:
            f.write(f'{time.time():.0f}\t{name}\n')
    except OSError as err:
        logger.warning(f'Cannot share a set change with other UIs: {err!r}')


def tail_changes() -> list[Path]:
    """The sets the other UIs on the root changed since the last call (in a worker thread): one listing of the
    change folder and a read of each grown file, whatever the number of sets."""
    d = CHANGES['dir']
    if d is None:
        return []
    sets = set()
    with contextlib.suppress(OSError):
        for f in os.scandir(d):
            if f.name == CHANGES['me'] or not f.name.endswith('.log'):
                continue
            size, seen = f.stat().st_size, CHANGES['seen'].get(f.name, 0)
            if size < seen:  # Replaced: read it all
                seen = 0
            if size == seen:
                continue
            with open(f.path, 'rb') as fh:
                fh.seek(seen)
                data = fh.read(size - seen)
            done = data.rfind(b'\n') + 1  # A line still being written is read next time
            CHANGES['seen'][f.name] = seen + done
            for line in data[:done].decode(errors='replace').splitlines():
                name = line.partition('\t')[2]
                if name:
                    sets.add(CHANGES['root'] / name)  # An absolute name stays as it is
    return sorted(sets)


def warm(fn, *args):
    """Call fn in a worker thread (`await run.io_bound(warm, fn, ...)`), with the disk_cache() entries it reads
    refreshed when over WARM_AGE s old, so the page's next tick finds them cached instead of reading the disk.

    fn must only read the disk through disk_cache() functions and not iterate the job queues, which the event
    loop changes.
    """
    _WARMING.on = True
    try:
        return fn(*args)
    finally:
        _WARMING.on = False


def read_json(path: Path) -> dict:
    """A JSON file's contents, or {} if it doesn't exist or can't be read (logged), so one bad file never breaks a page."""
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as err:
        logger.warning(f'Cannot read {path}: {err!r}')
        return {}


def write_json(path: Path, data, **kw):
    """Write a JSON file through a temporary file and a rename, so neither a crash nor a reader (the page's tick,
    the acacia upload) ever sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp')
    tmp.write_text(json.dumps(data, **kw))
    os.replace(tmp, path)
    s = set_of_file(path)
    disk_changed(*[s] if s else [])


def read_yaml(path: Path) -> dict:
    """A yaml file, cached per file version: a file can be long, and is rewritten in place. Don't change it."""
    return _read_yaml(path, path.stat().st_mtime_ns)


@functools.lru_cache(maxsize=512)
def _read_yaml(path: Path, mtime: int) -> dict:
    return yaml.load(path.read_text(), Loader=YAML_LOADER) or {}
