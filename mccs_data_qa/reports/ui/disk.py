"""disk: Disk reads shared by every page of a UI that polls the disk, and safe JSON writes.

The pages poll the disk several times a second each. disk_cache() shares the reads of every tab for DISK_TTL s,
and warm() re-reads them in a worker thread once WARM_AGE s old, so a page's tick finds them cached instead of
blocking the event loop.
"""

import functools
import json
import os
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


def disk_changed():
    """Drop every disk_cache() entry, after this process changed files the pages show."""
    _DISK_GEN[0] += 1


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
    disk_changed()


def read_yaml(path: Path) -> dict:
    """A yaml file, cached per file version: a file can be long, and is rewritten in place. Don't change it."""
    return _read_yaml(path, path.stat().st_mtime_ns)


@functools.lru_cache(maxsize=512)
def _read_yaml(path: Path, mtime: int) -> dict:
    return yaml.load(path.read_text(), Loader=YAML_LOADER) or {}
