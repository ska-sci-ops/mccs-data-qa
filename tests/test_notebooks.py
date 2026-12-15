"""test_notebooks: notebooks made from templates with a set's parameters, in mccs_data_qa/notebooks.py."""

from pathlib import Path

import pytest

nbformat = pytest.importorskip('nbformat')
from mccs_data_qa import notebooks as nbs

TEMPLATE = '''"""Header, dropped."""

# %% [markdown]
# # My analysis
# Does a thing
# to a set.

# %% tags=["parameters"]
SET_DIR = ''
X = 1

# %%
print(SET_DIR, X)
'''


def tags(cell) -> list:
    return cell.metadata.get('tags', [])


def test_percent_to_notebook():
    nb = nbs.percent_to_notebook(TEMPLATE)
    assert [c.cell_type for c in nb.cells] == ['markdown', 'code', 'code']
    assert nb.cells[0].source == '# My analysis\nDoes a thing\nto a set.'
    assert tags(nb.cells[1]) == ['parameters'] and nb.cells[1].source == "SET_DIR = ''\nX = 1"
    assert nb.cells[2].source == 'print(SET_DIR, X)'


def test_inject_parameters():
    nb = nbs.inject_parameters(nbs.percent_to_notebook(TEMPLATE), {'SET_DIR': '/a/set', 'X': [1, 2]})
    assert tags(nb.cells[2]) == ['injected-parameters']
    assert "SET_DIR = '/a/set'\nX = [1, 2]" in nb.cells[2].source
    # Injecting again replaces the cell; with no parameters cell it goes first
    nb = nbs.inject_parameters(nb, {'X': 3})
    assert sum('injected-parameters' in tags(c) for c in nb.cells) == 1 and 'X = 3' in nb.cells[2].source
    bare = nbs.inject_parameters(nbs.percent_to_notebook('# %%\nprint(1)\n'), {'X': 3})
    assert tags(bare.cells[0]) == ['injected-parameters']


def test_templates(tmp_path):
    builtin = nbs.templates()
    assert {'set_overview', 'cal_compare', 'diagnose_trends', 'blank', 'compare_sets', 'blank_sets'} <= set(builtin)
    assert builtin['set_overview'].title == 'Set overview'
    # A user folder adds templates, and replaces a built-in one of the same name; '_' files are skipped
    (tmp_path / 'mine.py').write_text(TEMPLATE)
    (tmp_path / 'blank.py').write_text(TEMPLATE)
    (tmp_path / '_helper.py').write_text('x = 1')
    found = nbs.templates(tmp_path)
    assert found['mine'].title == 'My analysis' and found['mine'].description == 'Does a thing to a set.'
    assert found['blank'].path == tmp_path / 'blank.py'
    assert '_helper' not in found
    # Every built-in template has a parameters cell taking the UI's parameters: of one set, or of several
    for t in builtin.values():
        cell = next(c for c in nbs.read_template(t.path).cells if 'parameters' in tags(c))
        names = ('SET_DIRS', 'STATIONS', 'DB_DIR') if t.multi else ('SET_DIR', 'RUN', 'CAL_RUN', 'STATIONS', 'DB_DIR')
        for p in names:
            assert f'{p} = ' in cell.source, (t.name, p)
    # The Notebook button lists the templates on one set, the Analyse button those on several
    assert {'compare_sets', 'blank_sets'} <= set(nbs.templates(multi=True))
    assert not {'compare_sets', 'blank_sets'} & set(nbs.templates(multi=False))
    assert 'set_overview' in nbs.templates(multi=False)


def test_sets_label(tmp_path):
    assert nbs.sets_label(['20260915144', '20260916150']) == '20260915144_20260916150'
    assert nbs.sets_label([str(i) for i in range(5)]) == '0-4_5sets'
    path = nbs.notebook_path(tmp_path, nbs.COMPARE_DIR, 'compare_sets', nbs.sets_label(['1', '2']))
    assert path == tmp_path / 'compare' / 'compare_sets_1_2.ipynb'


TRIO = ['s8-1', 's9-1', 's10-3']
OTHERS = ['s8-2', 's8-3', 's9-2', 's10-1']


def test_station_coverage():
    # Seven sets of the same three stations and one of others: no station in common, one odd set
    sets = {f'set_{i}': TRIO for i in range(7)} | {'set_odd': OTHERS}
    cov = nbs.station_coverage(sets)
    assert cov.common == [] and cov.most == TRIO and cov.odd == ['set_odd'] and cov.rest_common == TRIO
    # One set lacks a station: the others share it, all share the rest
    cov = nbs.station_coverage({'a': TRIO, 'b': TRIO, 'c': ['s8-1', 's9-1']})
    assert cov.common == ['s8-1', 's9-1'] and cov.most == TRIO and cov.odd == ['c']
    # All alike, or no station in more than half of them
    assert nbs.station_coverage({'a': TRIO, 'b': TRIO}).odd == []
    cov = nbs.station_coverage({'a': ['s8-1'], 'b': ['s9-1']})
    assert cov.most == [] and cov.odd == [] and cov.common == []


def test_station_choices():
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui.notebook_dialog import station_choices

    dirs = [Path(f'/sweeps/set_{i}') for i in range(7)] + [Path('/sweeps/set_odd')]
    stations = {d.name: TRIO for d in dirs[:-1]} | {'set_odd': OTHERS}
    msg, choices, default = station_choices(dirs, stations)
    assert msg.startswith('These sets have no station in common. set_odd lacks S8-1, S9-1, S10-3')
    assert default == 'drop' and set(choices) == {'drop', 'most'}
    assert choices['drop'][1] == dirs[:-1] and choices['drop'][2] == TRIO
    assert choices['most'][1] == dirs and choices['most'][2] == TRIO
    assert station_choices(dirs[:3], {d.name: TRIO for d in dirs[:3]}) == ('', {}, None)


def test_make_notebook(tmp_path):
    (tmp_path / 't.py').write_text(TEMPLATE)
    path = nbs.notebook_path(tmp_path / 'nbs', 'set_a', 't', 'calibration/sun gsm')
    assert path == tmp_path / 'nbs' / 'set_a' / 't_calibration-sun-gsm.ipynb'
    nbs.make_notebook(tmp_path / 't.py', {'SET_DIR': '/s'}, path)
    nb = nbformat.read(path, as_version=4)
    assert nb.metadata['mccs_data_qa'] == {'template': 't.py', 'parameters': {'SET_DIR': '/s'}}
    # The next one is numbered rather than replacing it; make_notebook refuses to replace a file
    again = nbs.notebook_path(tmp_path / 'nbs', 'set_a', 't', 'calibration/sun gsm')
    assert again.name == 't_calibration-sun-gsm-2.ipynb'
    with pytest.raises(FileExistsError):
        nbs.make_notebook(tmp_path / 't.py', {}, path)
    assert nbs.set_notebooks(tmp_path / 'nbs', 'set_a') == [path]
    assert nbs.set_notebooks(tmp_path / 'nbs', 'set_b') == []


def test_jupyter_url(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path / 'home')
    nb = tmp_path / 'work' / 'nbs' / 'set a' / 'x.ipynb'
    local = {'url': 'http://localhost:8888/', 'token': 'abc', 'root_dir': str(tmp_path / 'work')}
    other = {'url': 'http://localhost:8889/', 'token': '', 'root_dir': str(tmp_path / 'elsewhere')}
    assert nbs.jupyter_url(nb, [other, local], hub_prefix='') == (
        'http://localhost:8888/lab/tree/nbs/set%20a/x.ipynb?token=abc'
    )
    assert nbs.jupyter_url(nb, [other], hub_prefix='') is None
    # In JupyterHub, a path on the hub, logged in already
    assert nbs.jupyter_url(nb, [local], hub_prefix='/user/me/') == '/user/me/lab/tree/nbs/set%20a/x.ipynb'
    home_nb = tmp_path / 'home' / 'nbs' / 'x.ipynb'
    assert nbs.jupyter_url(home_nb, [], hub_prefix='/user/me/') == '/user/me/lab/tree/nbs/x.ipynb'
    assert nbs.vscode_url(nb).startswith('vscode://file/')


def test_open_tab_uses_origin(monkeypatch):
    pytest.importorskip('nicegui')
    from mccs_data_qa.reports.ui import notebook_dialog as nd

    calls = []
    monkeypatch.setattr(nd.ui, 'run_javascript', calls.append)
    nd.open_tab('/jupyterhub/user/price%2C%20danny/lab/tree/shared/nb.ipynb')
    assert calls == [
        'window.open(new URL("/jupyterhub/user/price%2C%20danny/lab/tree/shared/nb.ipynb", location.origin).href, "_blank")'
    ]
    nd.open_tab(None)
    assert len(calls) == 1
