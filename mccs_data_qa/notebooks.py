"""notebooks: start a Jupyter notebook on a calibration set, from a template with the set's paths filled in.

A template is a notebook, or a Python script in jupytext's percent format (cells start at `# %%` lines, markdown
cells at `# %% [markdown]`). Its cell tagged `parameters` (`# %% tags=["parameters"]`) holds default values; as
papermill does, `make_notebook()` adds a cell tagged `injected-parameters` after it that sets them for one set:

    SET_DIR   the set folder
    RUN       the report run shown when the notebook was made, '<task>' or '<task>/<run>', or None
    CAL_RUN   a calibration run name (the shown one, else the newest), or None
    STATIONS  the set's stations
    DB_DIR    the database folder (latest.parquet, set_tags.json, diagnose/), or None

A template whose parameters cell sets SET_DIRS instead of SET_DIR compares several sets (the Browse sets page's
Analyse button) and gets these instead:

    SET_DIRS  the set folders, in set order
    STATIONS  the stations every one of them has
    DB_DIR    as above

A template's first markdown heading is its title, and the paragraph after it its description. The built-in
templates are in notebook_templates/; a folder given to `templates()` adds more, or replaces those of the same name.
The notebook is then opened in a running Jupyter server whose root holds it (`jupyter_url()`).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import nbformat

BUILTIN = Path(__file__).parent / 'notebook_templates'
PARAMS_TAG, INJECTED_TAG = 'parameters', 'injected-parameters'
CELL = re.compile(r'^# %%(?P<rest>.*)$')


@dataclass(frozen=True)
class Template:
    name: str
    path: Path
    title: str
    description: str
    multi: bool = False  # Takes SET_DIRS, several sets, rather than SET_DIR


def percent_to_notebook(text: str) -> nbformat.NotebookNode:
    """A notebook from a script in jupytext's percent format: `# %%` starts a code cell, `# %% [markdown]` a
    markdown cell (its lines without the leading '# '), and `tags=[...]` after either sets the cell's tags.
    Lines before the first `# %%` are dropped: they are the script's header (a docstring or comments)."""
    nb = nbformat.v4.new_notebook()
    cells, cur = [], None
    for line in text.splitlines():
        if m := CELL.match(line):
            rest = m['rest']
            tags = re.search(r'tags=(\[[^\]]*\])', rest)
            cur = {'markdown': '[markdown]' in rest, 'tags': json.loads(tags[1]) if tags else [], 'lines': []}
            cells.append(cur)
        elif cur is not None:
            cur['lines'].append(line)
    for c in cells:
        lines = c['lines']
        while lines and not lines[-1].strip():
            lines.pop()
        while lines and not lines[0].strip():
            lines.pop(0)
        if c['markdown']:
            cell = nbformat.v4.new_markdown_cell('\n'.join(re.sub(r'^# ?', '', ln) for ln in lines))
        else:
            cell = nbformat.v4.new_code_cell('\n'.join(lines))
        if c['tags']:
            cell.metadata['tags'] = c['tags']
        nb.cells.append(cell)
    return nb


def read_template(path: Path) -> nbformat.NotebookNode:
    """A template as a notebook: an .ipynb as is, a .py from the percent format."""
    if path.suffix == '.ipynb':
        return nbformat.read(path, as_version=4)
    return percent_to_notebook(path.read_text())


def describe(path: Path) -> tuple[str, str]:
    """A template's title (its first markdown heading, else its file name) and description (the text after it)."""
    for cell in read_template(path).cells:
        if cell.cell_type == 'markdown':
            lines = cell.source.strip().splitlines()
            if lines and lines[0].startswith('#'):
                return lines[0].lstrip('# ').strip(), ' '.join(ln.strip() for ln in lines[1:] if ln.strip())
    return path.stem.replace('_', ' ').capitalize(), ''


def is_multi(path: Path) -> bool:
    """Whether a template compares several sets: its parameters cell sets SET_DIRS."""
    cells = read_template(path).cells
    params = next((c for c in cells if PARAMS_TAG in c.metadata.get('tags', [])), None)
    return params is not None and re.search(r'^SET_DIRS\s*=', params.source, re.MULTILINE) is not None


def templates(*dirs: Path, multi: bool | None = None) -> dict[str, Template]:
    """{name: Template} of the built-in templates, then those in `dirs`, a later one replacing one of the same name.
    Files starting with '_' are skipped. With `multi`, only the templates on several sets (True) or on one (False)."""
    found = {}
    for d in (BUILTIN, *dirs):
        for p in sorted(Path(d).expanduser().glob('*')):
            if p.suffix in ('.py', '.ipynb') and not p.name.startswith('_'):
                found[p.stem] = Template(p.stem, p, *describe(p), multi=is_multi(p))
    return found if multi is None else {k: t for k, t in found.items() if t.multi == multi}


def inject_parameters(nb: nbformat.NotebookNode, params: dict) -> nbformat.NotebookNode:
    """Add a cell tagged injected-parameters setting `params`, after the cell tagged parameters or else first,
    replacing an injected cell from an earlier run."""
    nb.cells = [c for c in nb.cells if INJECTED_TAG not in c.metadata.get('tags', [])]
    source = '# Parameters filled in by the report UI\n' + '\n'.join(f'{k} = {v!r}' for k, v in params.items())
    cell = nbformat.v4.new_code_cell(source)
    cell.metadata['tags'] = [INJECTED_TAG]
    at = next((i + 1 for i, c in enumerate(nb.cells) if PARAMS_TAG in c.metadata.get('tags', [])), 0)
    nb.cells.insert(at, cell)
    return nb


def slug(text: str) -> str:
    """A file name part: 'calibration/sun-gsm16' is 'calibration-sun-gsm16'."""
    return re.sub(r'[^\w.-]+', '-', text).strip('-')


def notebook_path(nb_dir: Path, set_name: str, template: str, run: str | None = None) -> Path:
    """A new notebook file `<nb_dir>/<set>/<template>[_<run>].ipynb`, numbered `-2`, `-3`, ... rather than
    replace one there."""
    stem = template + (f'_{slug(run)}' if run else '')
    path, n = nb_dir / set_name / f'{stem}.ipynb', 1
    while path.exists():
        n += 1
        path = path.with_name(f'{stem}-{n}.ipynb')
    return path


COMPARE_DIR = 'compare'  # Folder under the notebook folder of the notebooks on several sets


def sets_label(set_ids: list[str]) -> str:
    """A file name part naming several sets: their IDs, or the first and last and how many when there are more
    than three."""
    ids = [slug(str(i)) for i in set_ids]
    return '_'.join(ids) if len(ids) <= 3 else f'{ids[0]}-{ids[-1]}_{len(ids)}sets'


@dataclass(frozen=True)
class StationCoverage:
    """Which stations several sets share, for the Analyse button's STATIONS."""

    common: list[str]  # Stations every set has
    most: list[str]  # Stations more than half the sets have
    odd: list[str]  # Sets lacking one of `most`
    rest_common: list[str]  # Stations every set but the odd ones has


def station_coverage(stations: dict[str, list[str]]) -> StationCoverage:
    """The stations shared by sets, from {set: [its stations]}, and the sets that lack stations most of them have
    (e.g. one sweep of other stations among several of the same three)."""
    from mccs_data_qa.calset import station_key

    sets = list(stations)
    every = sorted({st for v in stations.values() for st in v}, key=station_key)

    def shared(names):
        return [st for st in every if names and all(st in stations[s] for s in names)]

    most = [st for st in every if 2 * sum(st in v for v in stations.values()) > len(sets)]
    odd = [s for s in sets if any(st not in stations[s] for st in most)]
    return StationCoverage(shared(sets), most, odd, shared([s for s in sets if s not in odd]))


def make_notebook(template: Path, params: dict, path: Path) -> Path:
    """Write a notebook at `path` from a template, with `params` injected. Doesn't replace an existing file."""
    nb = inject_parameters(read_template(template), params)
    nb.metadata.setdefault('kernelspec', {'name': 'python3', 'display_name': 'Python 3', 'language': 'python'})
    nb.metadata['mccs_data_qa'] = {'template': template.name, 'parameters': params}
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'x') as f:  # 'x': fail rather than overwrite
        nbformat.write(nb, f)
    return path


def set_notebooks(nb_dir: Path, set_name: str) -> list[Path]:
    """Notebooks made for a set, newest first."""
    d = nb_dir / set_name
    return sorted(d.glob('*.ipynb'), key=lambda p: p.stat().st_mtime, reverse=True) if d.is_dir() else []


def running_servers() -> list[dict]:
    """Jupyter servers running as this user on this machine, from their runtime files."""
    try:
        from jupyter_server.serverapp import list_running_servers
    except ImportError:
        return []
    return list(list_running_servers())


def jupyter_url(path: Path, servers: list[dict] | None = None, hub_prefix: str | None = None) -> str | None:
    """The JupyterLab URL that opens a notebook, from the first running server whose root folder holds it, or None.

    In JupyterHub (`hub_prefix`, from JUPYTERHUB_SERVICE_PREFIX by default) the URL is a path on the hub, where the
    browser is already logged in; elsewhere it is the server's own URL with its token, as `jupyter server list`
    prints it.
    """
    path = Path(path).resolve()
    hub_prefix = os.environ.get('JUPYTERHUB_SERVICE_PREFIX') if hub_prefix is None else hub_prefix
    for s in running_servers() if servers is None else servers:
        root = Path(s.get('root_dir') or s.get('notebook_dir') or '').expanduser().resolve()
        if not root.parts or root not in path.parents:
            continue
        tree = 'lab/tree/' + quote(path.relative_to(root).as_posix())
        if hub_prefix:
            return hub_prefix.rstrip('/') + '/' + tree
        token = f'?token={s["token"]}' if s.get('token') else ''
        return s['url'].rstrip('/') + '/' + tree + token
    # A hub server whose runtime file this process can't see: its root is the home folder
    home = Path.home().resolve()
    if hub_prefix and home in path.parents:
        return hub_prefix.rstrip('/') + '/lab/tree/' + quote(path.relative_to(home).as_posix())
    return None


def vscode_url(path: Path) -> str:
    """A link that opens a file in VS Code on this machine."""
    return 'vscode://file' + quote(str(Path(path).resolve()))
