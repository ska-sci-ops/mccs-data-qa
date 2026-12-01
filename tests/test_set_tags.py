import yaml

from mccs_data_qa.reports.ui import calsets, ui_kit


def test_set_tags(tmp_path, monkeypatch):
    """ Tags are normalised, shared through db/set_tags.json and carried into the grid and folder table rows. """
    monkeypatch.setitem(calsets.STATE, 'db', tmp_path / 'db')
    d = tmp_path / 'set_2026-11-17_110'
    d.mkdir()
    (d / calsets.SET_YAML).write_text(yaml.safe_dump({'set_id': 20261117110}))
    assert calsets.set_tags(d.name) == []

    calsets.save_set_tags(d.name, ['#DCP night', 'dcp-night', ' a<b> ', '#'])
    assert calsets.set_tags(d.name) == ['ab', 'dcp-night']
    calsets.save_set_tags('set_2026-11-18_110', ['other'])
    assert calsets.all_tags() == ['ab', 'dcp-night', 'other']

    # An unconverted set has its tags in the grid too
    row = {'folder': str(tmp_path / 'set_2026-11-18_110')}
    assert calsets.set_row_state(row, set())['tags'] == ['other']
    assert calsets.folder_set_row(d)['tags'] == ['ab', 'dcp-night']

    calsets.save_set_tags(d.name, [])
    assert d.name not in calsets.all_set_tags()


def test_matches():
    """ The sidebar search keeps folders with every word of the search in their name or '#tag's. """
    text = 'set_2026-07-29_070 #dcp-night-comparison'
    assert ui_kit.matches('', text)
    assert ui_kit.matches('#DCP 2026-07', text)
    assert ui_kit.matches('night', text)
    assert not ui_kit.matches('#dcp 2026-08', text)


def test_tags_file_read_defensively(tmp_path, monkeypatch):
    """ A hand-edited or half-written set_tags.json never puts HTML in the grid or breaks the pages. """
    monkeypatch.setitem(calsets.STATE, 'db', tmp_path)
    (tmp_path / 'set_tags.json').write_text('{"s1": ["<img src=x onerror=alert(1)>", "ok"], "s2": "notalist"}')
    assert calsets.all_set_tags() == {'s1': ['img-srcx-onerroralert1', 'ok']}
    (tmp_path / 'set_tags.json').write_text('{"s1": ["ok"')  # Truncated
    assert calsets.all_set_tags() == {}
    calsets.save_set_tags('s1', ['a'])
    calsets.save_set_tags('s1', ['a', 'b'])  # Read straight after the write, not from the cache
    assert calsets.set_tags('s1') == ['a', 'b']
    assert not list(tmp_path.glob('.*.tmp'))
