import pytest

from mccs_data_qa.reports.ui import calsets


def make_set(d):
    """A converted set: data, yaml, reports, conversion log and set QA mark."""
    (d / 'reports' / 'quicklook').mkdir(parents=True)
    (d / 'reports' / 'convert').mkdir()
    (d / 'reports' / 'set_qa.json').write_text('{}')
    (d / 'reports' / 'quicklook' / 'index.html').write_text('')
    (d / calsets.SET_YAML).write_text('set_id: 1\nfilelist:\n  - {station_id: s8-1, file: data.uvx}\n')
    (d / 'data.uvx').write_text('')
    return d


@pytest.fixture
def root(tmp_path, monkeypatch):
    root = tmp_path / 'root'
    root.mkdir()
    monkeypatch.setitem(calsets.STATE, 'root', root)
    monkeypatch.setattr(calsets.REPORTS, 'jobs', [])
    return root


def test_delete_reports_keeps_data_log_and_mark(root):
    s = make_set(root / 'set_a')
    gone = calsets.delete_reports(s)
    assert [p.name for p in gone] == ['quicklook']
    assert sorted(p.name for p in (s / 'reports').iterdir()) == ['convert', 'set_qa.json']
    assert (s / 'data.uvx').exists() and (s / calsets.SET_YAML).exists()


def test_delete_set_refuses(root, tmp_path):
    outside = make_set(tmp_path / 'outside')
    plain = root / 'plain'
    plain.mkdir()
    link = root / 'link'
    link.symlink_to(outside)
    for d in (outside, root, plain, link):
        with pytest.raises(PermissionError):
            calsets.delete_set(d)
    assert outside.exists() and plain.exists() and link.exists()

    s = make_set(root / 'set_a')
    calsets.REPORTS.jobs.append(calsets.report_job(s, 'quicklook', [], s / 'reports' / 'quicklook'))
    with pytest.raises(PermissionError, match='queued'):
        calsets.delete_set(s)
    with pytest.raises(PermissionError, match='queued'):
        calsets.delete_reports(s)
    assert (s / 'reports' / 'quicklook').exists()


def test_delete_set_deletes_only_that_set(root):
    a, b = make_set(root / 'set_a'), make_set(root / 'set_a2')
    calsets.delete_set(a)
    assert not a.exists() and b.exists() and (b / 'reports' / 'quicklook').exists()


def test_delete_uvx_keeps_yaml_reports_and_marks(root):
    s = make_set(root / 'set_a')
    (s / 'other.uvx').write_text('')
    (s / 'reports' / 'calibration' / 'run').mkdir(parents=True)
    (s / 'reports' / 'calibration' / 'run' / 's8-1.cal').write_text('')
    assert [p.name for p in calsets.uvx_paths(s)] == ['data.uvx', 'other.uvx']
    gone = calsets.delete_uvx(s)
    assert sorted(p.name for p in gone) == ['data.uvx', 'other.uvx']
    assert not list(s.glob('*.uvx'))
    assert (s / calsets.SET_YAML).exists() and (s / 'reports' / 'set_qa.json').exists()
    assert (s / 'reports' / 'quicklook' / 'index.html').exists()
    assert (s / 'reports' / 'calibration' / 'run' / 's8-1.cal').exists()


def test_delete_uvx_unlinks_symlinks_without_following(root, tmp_path):
    target = tmp_path / 'elsewhere.uvx'
    target.write_text('keep me')
    s = make_set(root / 'set_a')
    (s / 'linked.uvx').symlink_to(target)
    calsets.delete_uvx(s)
    assert target.read_text() == 'keep me'
    assert not (s / 'linked.uvx').is_symlink()


def test_delete_uvx_refuses(root, tmp_path):
    outside = make_set(tmp_path / 'outside')
    link = root / 'link'
    link.symlink_to(outside)
    for d in (outside, link):
        with pytest.raises(PermissionError):
            calsets.delete_uvx(d)
    assert (outside / 'data.uvx').exists()

    s = make_set(root / 'set_a')
    calsets.REPORTS.jobs.append(calsets.report_job(s, 'quicklook', [], s / 'reports' / 'quicklook'))
    with pytest.raises(PermissionError, match='queued'):
        calsets.delete_uvx(s)
    assert (s / 'data.uvx').exists()


def test_reports_unavailable_without_uvx(root):
    s = make_set(root / 'set_a')
    assert 'UVX' not in calsets.unavailable(s, 'quicklook')
    calsets.delete_uvx(s)
    assert calsets.unavailable(s, 'quicklook').startswith('The set has no UVX files')
    assert 'UVX' not in calsets.unavailable(s, 'delay_compare')  # Reads cal files only
