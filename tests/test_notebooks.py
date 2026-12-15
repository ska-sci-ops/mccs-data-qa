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
    assert {'set_overview', 'cal_compare', 'diagnose_trends', 'blank'} <= set(builtin)
    assert builtin['set_overview'].title == 'Set overview'
    # A user folder adds templates, and replaces a built-in one of the same name; '_' files are skipped
    (tmp_path / 'mine.py').write_text(TEMPLATE)
    (tmp_path / 'blank.py').write_text(TEMPLATE)
    (tmp_path / '_helper.py').write_text('x = 1')
    found = nbs.templates(tmp_path)
    assert found['mine'].title == 'My analysis' and found['mine'].description == 'Does a thing to a set.'
    assert found['blank'].path == tmp_path / 'blank.py'
    assert '_helper' not in found
    # Every built-in template has a parameters cell taking the UI's parameters
    for t in builtin.values():
        cell = next(c for c in nbs.read_template(t.path).cells if 'parameters' in tags(c))
        for p in ('SET_DIR', 'RUN', 'CAL_RUN', 'STATIONS', 'DB_DIR'):
            assert f'{p} = ' in cell.source, (t.name, p)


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
