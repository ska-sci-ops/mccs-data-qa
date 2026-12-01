import threading

from mccs_data_qa.reports import report_ui


def test_disk_cache(tmp_path, monkeypatch):
    """ Reads are shared for DISK_TTL s, re-read under warm() once WARM_AGE s old, and dropped by disk_changed(),
    and a read that a change overtook is not kept. """
    monkeypatch.setattr(report_ui, 'DISK_TTL', 60.0)
    monkeypatch.setattr(report_ui, 'WARM_AGE', 0.0)
    reads = []

    @report_ui.disk_cache
    def read(path):
        reads.append(path)
        return path.exists()

    p = tmp_path / 'index.html'
    assert read(p) is False and read(p) is False and len(reads) == 1  # Cached
    p.touch()
    assert read(p) is False  # Another process's change shows after DISK_TTL
    assert report_ui.warm(read, p) is True and len(reads) == 2  # warm() re-reads entries over WARM_AGE old
    p.unlink()
    report_ui.disk_changed()  # This process's change shows at once
    assert read(p) is False and len(reads) == 3

    # A read in a thread that a change overtakes is returned but not kept
    entered, gate = threading.Event(), threading.Event()

    @report_ui.disk_cache
    def slow():
        reads.append('slow')
        entered.set()
        gate.wait(5)
        return 'old'

    t = threading.Thread(target=slow)
    t.start()
    entered.wait(5)
    report_ui.disk_changed()  # While the thread is reading
    gate.set()
    t.join()
    assert slow() == 'old' and reads.count('slow') == 2  # Read again: the overtaken read wasn't kept


def test_run_log_capped(monkeypatch):
    """ A run keeps its last LOG_TAIL lines, and a viewer gets only the lines it hasn't seen. """
    r = report_ui.Run(report_ui.Path('/x'), 'x', [], 0)
    for i in range(report_ui.LOG_TAIL + 5):
        r.add(str(i))
    assert len(r.lines) == report_ui.LOG_TAIL and r.n_lines == report_ui.LOG_TAIL + 5
    assert r.new_lines(0) == [str(i) for i in range(5, report_ui.LOG_TAIL + 5)]  # A new viewer: the tail
    assert r.new_lines(r.n_lines - 2) == [str(report_ui.LOG_TAIL + 3), str(report_ui.LOG_TAIL + 4)]
    assert r.new_lines(r.n_lines) == []
