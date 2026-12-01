import yaml

from mccs_data_qa.reports import report_ui


def test_set_tags(tmp_path, monkeypatch):
    """ Tags are normalised, shared through db/set_tags.json and carried into the grid and folder table rows. """
    monkeypatch.setitem(report_ui.STATE, 'db', tmp_path / 'db')
    d = tmp_path / 'set_2026-11-17_110'
    d.mkdir()
    (d / report_ui.SET_YAML).write_text(yaml.safe_dump({'set_id': 20261117110}))
    assert report_ui.set_tags(d.name) == []

    report_ui.save_set_tags(d.name, ['#DCP night', 'dcp-night', ' a<b> ', '#'])
    assert report_ui.set_tags(d.name) == ['ab', 'dcp-night']
    report_ui.save_set_tags('set_2026-11-18_110', ['other'])
    assert report_ui.all_tags() == ['ab', 'dcp-night', 'other']

    # An unconverted set has its tags in the grid too
    row = {'folder': str(tmp_path / 'set_2026-11-18_110')}
    assert report_ui.set_row_state(row, set())['tags'] == ['other']
    assert report_ui.folder_set_row(d)['tags'] == ['ab', 'dcp-night']

    report_ui.save_set_tags(d.name, [])
    assert d.name not in report_ui.all_set_tags()


def test_matches():
    """ The sidebar search keeps folders with every word of the search in their name or '#tag's. """
    text = 'set_2026-07-29_070 #dcp-night-comparison'
    assert report_ui.matches('', text)
    assert report_ui.matches('#DCP 2026-07', text)
    assert report_ui.matches('night', text)
    assert not report_ui.matches('#dcp 2026-08', text)


def test_tags_file_read_defensively(tmp_path, monkeypatch):
    """ A hand-edited or half-written set_tags.json never puts HTML in the grid or breaks the pages. """
    monkeypatch.setitem(report_ui.STATE, 'db', tmp_path)
    (tmp_path / 'set_tags.json').write_text('{"s1": ["<img src=x onerror=alert(1)>", "ok"], "s2": "notalist"}')
    assert report_ui.all_set_tags() == {'s1': ['img-srcx-onerroralert1', 'ok']}
    (tmp_path / 'set_tags.json').write_text('{"s1": ["ok"')  # Truncated
    assert report_ui.all_set_tags() == {}
    report_ui.save_set_tags('s1', ['a'])
    report_ui.save_set_tags('s1', ['a', 'b'])  # Read straight after the write, not from the cache
    assert report_ui.set_tags('s1') == ['a', 'b']
    assert not list(tmp_path.glob('.*.tmp'))
