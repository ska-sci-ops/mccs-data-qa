"""notebook_dialog: the report UI's Notebook button, which starts a Jupyter notebook on a set from a template.

The notebook is written to `<notebook dir>/<set>/` (--notebook-dir, outside the sets' root: the sets' folders hold
data and reports only) with the set's paths filled in (see mccs_data_qa/notebooks.py), then opened in a running
JupyterLab whose root folder holds it: through the hub in JupyterHub, else the local server with its token. Without
one, the dialog says how to start one, and offers the file to download or open in VS Code.

The Browse sets page's Analyse button (`compare_dialog()`) does the same for several sets at once, from the templates
that take SET_DIRS, into `<notebook dir>/compare/`.
"""

from __future__ import annotations

import json
from pathlib import Path

from nicegui import run, ui

from mccs_data_qa import notebooks as nbs
from mccs_data_qa.calset import station_key
from mccs_data_qa.reports.ui.calsets import (
    STATE,
    cal_runs,
    read_set,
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


def templates(multi: bool = False) -> dict[str, nbs.Template]:
    """The templates on one set, or with `multi` on several."""
    extra = STATE.get('notebook_templates')
    return nbs.templates(*([extra] if extra else []), multi=multi)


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
        ui.label('Analyse (Jupyter)').classes('text-h6')
        ui.label(f'This makes a new notebook in {out / s.name}, with this set filled in.').classes('text-xs text-grey-7')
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
    if name:
        await write_and_offer(found[name].path, params, nbs.notebook_path(out, s.name, name, params['RUN']))


def compare_parameters(dirs: list[Path], stations: list[str] | None = None) -> dict:
    """The parameters of a notebook on several sets: their folders, the stations (those they all have, unless
    given), the database."""
    if stations is None:
        stations = nbs.station_coverage({d.name: set_stations(d) for d in dirs}).common
    db = STATE.get('db')
    return {
        'SET_DIRS': [str(d) for d in dirs],
        'STATIONS': list(stations),
        'DB_DIR': str(db) if db and Path(db).is_dir() else None,
    }


def short_list(names: list[str], n: int = 4) -> str:
    """Names joined with commas, or the first few and how many more."""
    names = [x.upper() for x in names]
    return ', '.join(names) if len(names) <= n + 1 else f"{', '.join(names[:n])} and {len(names) - n} more"


def station_choices(dirs: list[Path], stations: dict[str, list[str]]) -> tuple[str, dict, str | None]:
    """For sets that don't all have the stations most of them share: a message naming the odd sets, and
    {key: (label, set folders, stations)} of the ways to go on, with the default key. `stations` is {set folder
    name: its stations}. No message or choices when every set has those stations."""
    cov = nbs.station_coverage(stations)
    n = len(dirs)
    if cov.most and not cov.odd:
        return '', {}, None
    if not cov.most:  # Stations scattered over the sets: offer them all; each set has only some
        every = sorted({st for v in stations.values() for st in v}, key=station_key)
        label = f'Keep all {n} sets, with every station any of them has ({short_list(every)})'
        return f'No station is in more than half of these {n} sets.', {'any': (label, dirs, every)}, 'any'
    rest = n - len(cov.odd)
    others = f'the other {rest} sets have' if rest > 1 else 'the other set has'
    lines = []
    for name in cov.odd:
        missing = [st for st in cov.most if st not in stations[name]]
        has = short_list(stations[name]) if stations[name] else 'no stations'
        lines.append(f'{name} lacks {short_list(missing)}, which {others}; it has {has}.')
    head = 'These sets have no station in common. ' if not cov.common else ''
    kept = [d for d in dirs if d.name not in cov.odd]
    choices = {'drop': (f'Leave out {", ".join(cov.odd)}: {rest} sets, {short_list(cov.rest_common)}', kept,
                        cov.rest_common)}  # fmt: skip
    if cov.common:
        choices['common'] = (f'Keep all {n} sets, with the stations they all have: {short_list(cov.common)}',
                             dirs, cov.common)  # fmt: skip
    label = f'Keep all {n} sets, with the stations most have: {short_list(cov.most)} (skipped where missing)'
    choices['most'] = (label, dirs, cov.most)
    return head + ' '.join(lines), choices, 'common' if cov.common else 'drop'


async def compare_dialog(dirs: list[Path]):
    """Pick a template on several sets, write a notebook on the sets in `dirs` from it, and open it. When some sets
    lack stations the rest share, say which, and offer to leave them out or keep them."""
    found = await run.io_bound(templates, True)
    stations = await run.io_bound(lambda: {d.name: set_stations(d) for d in dirs})
    msg, choices, default = station_choices(dirs, stations)
    ids = await run.io_bound(lambda: {d: str(read_set(d).get('set_id') or d.name) for d in dirs})
    out = notebook_dir() / nbs.COMPARE_DIR
    picked = {'dirs': dirs, 'params': compare_parameters(dirs, nbs.station_coverage(stations).common)}

    def choose(key):
        if key in choices:
            _, use, sts = choices[key]
            picked['dirs'], picked['params'] = use, compare_parameters(use, sts)
        title.set_text(f'Analyse {len(picked["dirs"])} sets in a notebook')
        names.set_text(', '.join(d.name for d in picked['dirs']))
        code.set_content('\n'.join(f'{k} = {v!r}' for k, v in picked['params'].items()))
        create.set_enabled(bool(found) and bool(picked['dirs']))

    with ui.dialog() as dialog, ui.card().classes('w-[40rem] max-w-full'):
        title = ui.label().classes('text-h6')
        ui.label(f'This makes a new notebook in {out}, with these sets filled in.').classes('text-xs text-grey-7')
        names = ui.label().classes('text-xs font-mono')
        first = 'compare_sets' if 'compare_sets' in found else next(iter(found), None)
        pick = ui.select({k: t.title for k, t in found.items()}, label='Template', value=first).classes('w-full')
        desc = ui.label().classes('text-sm text-grey-8')
        pick.on_value_change(lambda: desc.set_text(found[pick.value].description if pick.value else ''))
        desc.set_text(found[pick.value].description if pick.value else '')
        if msg:
            with ui.column().classes('w-full gap-1 p-2 rounded bg-orange-1'):
                ui.label(msg).classes('text-sm text-orange-10')
                ui.radio({k: v[0] for k, v in choices.items()}, value=default,
                         on_change=lambda e: choose(e.value)).props('dense').classes('text-sm')  # fmt: skip
        with ui.expansion('Parameters', icon='tune').classes('w-full text-sm'):
            code = ui.code('', language='python').classes('w-full')
        with ui.row().classes('w-full justify-end'):
            ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat no-caps')
            create = ui.button('Create and open', icon='note_add', on_click=lambda: dialog.submit(pick.value))
            create.props('unelevated no-caps')
        choose(default)
    name = await dialog
    dialog.delete()
    if name:
        label = nbs.sets_label([ids[d] for d in picked['dirs']])
        path = nbs.notebook_path(notebook_dir(), nbs.COMPARE_DIR, name, label)
        await write_and_offer(found[name].path, picked['params'], path)


async def write_and_offer(template: Path, params: dict, path: Path):
    """Write a notebook from a template, then offer to open it."""
    try:
        await run.io_bound(nbs.make_notebook, template, params, path)
    except OSError as err:
        ui.notify(f'Notebook not written: {err}', type='negative', multi_line=True)
        return
    # A dialog with an Open button rather than opening the tab here: a new tab opened this long after the click,
    # with the notebook written in between, is a popup the browser may block
    link = nbs.jupyter_url(path)
    with ui.dialog() as done, ui.card().classes('w-[40rem] max-w-full'):
        ui.label('Notebook written').classes('text-h6')
        ui.label(str(path)).classes('font-mono text-xs break-all')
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
