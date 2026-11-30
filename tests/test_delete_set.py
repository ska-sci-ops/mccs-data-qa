import pytest

from mccs_data_qa.reports import report_ui


def make_set(d):
    """A converted set: data, yaml, reports, conversion log and set QA mark."""
    (d / 'reports' / 'quicklook').mkdir(parents=True)
    (d / 'reports' / 'convert').mkdir()
    (d / 'reports' / 'set_qa.json').write_text('{}')
    (d / 'reports' / 'quicklook' / 'index.html').write_text('')
    (d / report_ui.SET_YAML).write_text('set_id: 1\n')
    (d / 'data.uvx').write_text('')
    return d


@pytest.fixture
def root(tmp_path, monkeypatch):
    root = tmp_path / 'root'
    root.mkdir()
    monkeypatch.setitem(report_ui.STATE, 'root', root)
    monkeypatch.setattr(report_ui, 'QUEUE', [])
    return root


def test_delete_reports_keeps_data_log_and_mark(root):
    s = make_set(root / 'set_a')
    gone = report_ui.delete_reports(s)
    assert [p.name for p in gone] == ['quicklook']
    assert sorted(p.name for p in (s / 'reports').iterdir()) == ['convert', 'set_qa.json']
    assert (s / 'data.uvx').exists() and (s / report_ui.SET_YAML).exists()


def test_delete_set_refuses(root, tmp_path):
    outside = make_set(tmp_path / 'outside')
    plain = root / 'plain'
    plain.mkdir()
    link = root / 'link'
    link.symlink_to(outside)
    for d in (outside, root, plain, link):
        with pytest.raises(PermissionError):
            report_ui.delete_set(d)
    assert outside.exists() and plain.exists() and link.exists()

    s = make_set(root / 'set_a')
    report_ui.QUEUE.append(report_ui.Job(s, 'quicklook', [], 0, s / 'reports' / 'quicklook'))
    with pytest.raises(PermissionError, match='queued'):
        report_ui.delete_set(s)
    with pytest.raises(PermissionError, match='queued'):
        report_ui.delete_reports(s)
    assert (s / 'reports' / 'quicklook').exists()


def test_delete_set_deletes_only_that_set(root):
    a, b = make_set(root / 'set_a'), make_set(root / 'set_a2')
    report_ui.delete_set(a)
    assert not a.exists() and b.exists() and (b / 'reports' / 'quicklook').exists()
