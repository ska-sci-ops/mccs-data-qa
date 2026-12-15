"""notebook_dialog: the report UI's Notebook button, which starts a Jupyter notebook on a set from a template.

The notebook is written to `<notebook dir>/<set>/` (--notebook-dir, outside the sets' root: the sets' folders hold
data and reports only) with the set's paths filled in (see mccs_data_qa/notebooks.py), then opened in a running
JupyterLab whose root folder holds it: through the hub in JupyterHub, else the local server with its token. Without
one, the dialog says how to start one, and offers the file to download or open in VS Code.
"""

from __future__ import annotations

import json
from pathlib import Path

from nicegui import run, ui

from mccs_data_qa import notebooks as nbs
from mccs_data_qa.reports.ui.calsets import (
    STATE,
    cal_runs,
    report_dir,
    run_name,
    set_stations,
)

NO_SERVER = (
    'No running JupyterLab holds {dir}. Start one in a folder above it, e.g. `uv run jupyter lab` in the workspace, '
    'then use Open below.'
)


def notebook_dir() -> Path:
    return STATE.get('notebook_dir') or Path('notebooks').resolve()


def templates() -> dict[str, nbs.Template]:
    extra = STATE.get('notebook_templates')
    return nbs.templates(*([extra] if extra else []))


def parameters(s: Path, shown: Path | None) -> dict:
    """The parameters of a notebook on set `s`, made while showing the run folder `shown` (or the set)."""
    shown = shown if shown and shown.is_relative_to(s / 'reports') and shown != s / 'reports' else None
    cal = None
    if shown and shown.parent in (report_dir(s, 'calibration'), report_dir(s, 'delay_fit')):
        cal = shown.name  # A calibration run, or the delay fit of one, which has its name
    elif runs := cal_runs(s):
        cal = runs[0].name
    db = STATE.get('db')
    return {
        'SET_DIR': str(s),
        'RUN': run_name(shown) if shown else None,
        'CAL_RUN': cal,
        'STATIONS': set_stations(s),
        'DB_DIR': str(db) if db and Path(db).is_dir() else None,
    }


def open_tab(link: str | None):
    """Open a link in a new tab from the browser's origin. ui.navigate.to would put the app's proxy prefix
    (JupyterHub's .../proxy/8080) in front of a hub path."""
    if not link:
        return
    ui.run_javascript(f'window.open(new URL({json.dumps(link)}, location.origin).href, "_blank")')


def open_links(path: Path):
    """Open, VS Code and Download buttons for a notebook."""
    link = nbs.jupyter_url(path)
    with ui.row().classes('gap-1 items-center'):
        b = ui.button(icon='open_in_new', on_click=lambda: open_tab(link))
        b.props('flat dense').set_enabled(bool(link))
        b.tooltip('Open in JupyterLab' if link else NO_SERVER.format(dir=path.parent))
        if not STATE.get('hub'):
            ui.button(icon='code', on_click=lambda: ui.navigate.to(nbs.vscode_url(path), new_tab=True)).props(
                'flat dense'
            ).tooltip('Open in VS Code on this machine')
        ui.button(icon='download', on_click=lambda: ui.download.file(path)).props('flat dense').tooltip('Download')


async def notebook_dialog(s: Path, shown: Path | None = None):
    """Pick a template, write a notebook on set `s` from it, and open it; or open one made earlier."""
    found = await run.io_bound(templates)
    params = await run.io_bound(parameters, s, shown)
    out = notebook_dir()
    with ui.dialog() as dialog, ui.card().classes('w-[40rem] max-w-full'):
        ui.label('Analyse in a notebook').classes('text-h6')
        ui.label(f'A new notebook in {out / s.name}, with this set filled in.').classes('text-xs text-grey-7')
        first = 'set_overview' if 'set_overview' in found else next(iter(found), None)
        pick = ui.select({k: t.title for k, t in found.items()}, label='Template', value=first)
        pick.classes('w-full')
        desc = ui.label().classes('text-sm text-grey-8')
        pick.on_value_change(lambda: desc.set_text(found[pick.value].description if pick.value else ''))
        desc.set_text(found[pick.value].description if pick.value else '')
        with ui.expansion('Parameters', icon='tune').classes('w-full text-sm'):
            ui.code('\n'.join(f'{k} = {v!r}' for k, v in params.items()), language='python').classes('w-full')

        earlier = nbs.set_notebooks(out, s.name)
        if earlier:
            ui.label("This set's notebooks").classes('eyebrow mt-2')
            for p in earlier[:10]:
                with ui.row().classes('w-full items-center no-wrap justify-between'):
                    ui.label(p.name).classes('font-mono text-xs')
                    open_links(p)
        with ui.row().classes('w-full justify-end'):
            ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat no-caps')
            ui.button('Create and open', icon='note_add', on_click=lambda: dialog.submit(pick.value)).props(
                'unelevated no-caps'
            ).set_enabled(bool(found))
    name = await dialog
    dialog.delete()
    if not name:
        return
    path = nbs.notebook_path(out, s.name, name, params['RUN'])
    try:
        await run.io_bound(nbs.make_notebook, found[name].path, params, path)
    except OSError as err:
        ui.notify(f'Notebook not written: {err}', type='negative', multi_line=True)
        return
    # A dialog with an Open button rather than opening the tab here: a new tab opened this long after the click,
    # with the notebook written in between, is a popup the browser may block
    link = nbs.jupyter_url(path)
    with ui.dialog() as done, ui.card().classes('w-[40rem] max-w-full'):
        ui.label('Notebook written').classes('text-h6')
        ui.label(str(path)).classes('font-mono text-xs')
        if link:
            def go():
                open_tab(link)
                done.close()

            ui.button('Open in JupyterLab', icon='open_in_new', on_click=go).props('unelevated no-caps')
        else:
            ui.markdown(NO_SERVER.format(dir=path.parent)).classes('text-sm')
        open_links(path)
        with ui.row().classes('w-full justify-end'):
            ui.button('Close', on_click=done.close).props('flat no-caps')
    done.open()
