import threading
from pathlib import Path

import pytest

from mccs_data_qa.reports.ui import disk
from mccs_data_qa.reports.ui.jobs import LOG_TAIL, Run


def test_disk_cache(tmp_path, monkeypatch):
    """ Reads are shared for DISK_TTL s, re-read under warm() once WARM_AGE s old, and dropped by disk_changed(),
    and a read that a change overtook is not kept. """
    monkeypatch.setattr(disk, 'DISK_TTL', 60.0)
    monkeypatch.setattr(disk, 'WARM_AGE', 0.0)
    reads = []

    @disk.disk_cache
    def read(path):
        reads.append(path)
        return path.exists()

    p = tmp_path / 'index.html'
    assert read(p) is False and read(p) is False and len(reads) == 1  # Cached
    p.touch()
    assert read(p) is False  # Another process's change shows after DISK_TTL
    assert disk.warm(read, p) is True and len(reads) == 2  # warm() re-reads entries over WARM_AGE old
    p.unlink()
    disk.disk_changed()  # This process's change shows at once
    assert read(p) is False and len(reads) == 3

    # A read in a thread that a change overtakes is returned but not kept
    entered, gate = threading.Event(), threading.Event()

    @disk.disk_cache
    def slow():
        reads.append('slow')
        entered.set()
        gate.wait(5)
        return 'old'

    t = threading.Thread(target=slow)
    t.start()
    entered.wait(5)
    disk.disk_changed()  # While the thread is reading
    gate.set()
    t.join()
    assert slow() == 'old' and reads.count('slow') == 2  # Read again: the overtaken read wasn't kept


def test_set_cache(tmp_path, monkeypatch):
    """ A set's reads are kept until it changes: dropped by this process's writes to it, read again by
    refresh_sets() and, oldest first, by sweep(); other sets' reads are kept. """
    monkeypatch.setattr(disk, 'SET_CACHE_ON', True)
    monkeypatch.setitem(disk.CHANGES, 'dir', None)  # Not shared with other UIs here
    reads = []

    @disk.set_cache
    def read(path):
        reads.append(path)
        return path.exists()

    a, b = tmp_path / 'a', tmp_path / 'b'
    pa, pb = a / 'reports' / 'quicklook' / 'index.html', b / 'reports' / 'quicklook' / 'index.html'
    assert read(pa) is False and read(pb) is False and read(pa) is False and len(reads) == 2
    pa.parent.mkdir(parents=True)
    pa.touch()
    assert read(pa) is False  # Another process's change: kept until told
    disk.refresh_sets([a])
    assert read(pa) is True and reads.count(pa) == 2 and reads.count(pb) == 1  # Only set a read again
    disk.write_json(a / 'reports' / 'set_qa.json', {})  # This process's write drops set a's reads
    pa.unlink()
    assert read(pa) is False and reads.count(pa) == 3 and reads.count(pb) == 1
    pb.parent.mkdir(parents=True)
    pb.touch()
    disk.sweep(1)  # The oldest read, set b's
    assert read(pb) is True and reads.count(pb) == 2


def test_changes_shared(tmp_path, monkeypatch):
    """ Each UI appends the sets it changes to its own file; another UI reads only the new whole lines. """
    for k, v in {'dir': None, 'root': None, 'seen': {}}.items():
        monkeypatch.setitem(disk.CHANGES, k, v)
    d = tmp_path / '.ui-changes'
    d.mkdir()
    (d / 'other-1.log').write_text('1\tset_old\n')  # From before this UI started: not read
    disk.start_changes(tmp_path)
    assert disk.tail_changes() == []

    disk.announce(tmp_path / 'set_mine')  # This UI's own changes aren't read back
    with open(d / 'other-1.log', 'a') as f:
        f.write('2\tset_a\n3\tset_b\n4\tset_')  # The last line is still being written
    (d / 'other-2.log').write_text('5\t/abs/set_c\n')  # A UI started since
    assert disk.tail_changes() == [Path('/abs/set_c'), tmp_path / 'set_a', tmp_path / 'set_b']
    with open(d / 'other-1.log', 'a') as f:
        f.write('c\n')
    assert disk.tail_changes() == [tmp_path / 'set_c']
    assert disk.tail_changes() == []
    assert (d / disk.CHANGES['me']).read_text().endswith('\tset_mine\n')


def test_run_log_capped(monkeypatch):
    """ A run keeps its last LOG_TAIL lines, and a viewer gets only the lines it hasn't seen. """
    r = Run(Path('/x'), 'x', [], 0)
    for i in range(LOG_TAIL + 5):
        r.add(str(i))
    assert len(r.lines) == LOG_TAIL and r.n_lines == LOG_TAIL + 5
    assert r.new_lines(0) == [str(i) for i in range(5, LOG_TAIL + 5)]  # A new viewer: the tail
    assert r.new_lines(r.n_lines - 2) == [str(LOG_TAIL + 3), str(LOG_TAIL + 4)]
    assert r.new_lines(r.n_lines) == []


def test_theme_colors():
    """ The pages' Quasar colours come from the CSS files' --color-* variables, resolving var() references. """
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui.ui_kit import HERE, theme_colors

    colors = theme_colors(HERE / 'ui_kit.css', HERE / 'report_ui.css')
    assert colors['primary'] == colors['dark'] and colors['primary'].startswith('#')
    from mccs_data_qa.reports.ui.calsets import QA_SEVERITY

    assert {f'qa_{m}' for m in (*QA_SEVERITY, 'unreviewed', 'stale')} <= set(colors)
    assert colors['qa_unreviewed'].startswith('#')  # var(--skao-grey-mark), defined in the other file
