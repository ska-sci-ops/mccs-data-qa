"""summary_view.py: The Summary tab of the Reports page: one row per station of a set, from its reports' results.

The numbers come from mccs_data_qa/set_summary.py: quicklook flags and QA marks, a calibration run's flags, a delay
fit run's spread and coherence, sensitivity A/T and SEFD, and Diagnose's failing and warning antenna-pols. Pick which
calibration and delay fit run to read; click a cell to open the report it came from. The tab reads the files only
while it is shown, and again when a report rewrites them.
"""

import time
from collections.abc import Callable
from pathlib import Path

from nicegui import run, ui

from mccs_data_qa import set_summary
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS

RECHECK_S = 5.0  # How often a shown summary checks its files for changes
_CACHE: dict = {}  # (set folder, cal run, delay run): (signature, summary), shared by every browser
_CACHE_MAX = 64
# A report's columns, by their key's prefix
PREFIX = {'ql_': 'quicklook', 'cal_': 'calibration', 'dly_': 'delay_fit', 'sens_': 'sensitivity', 'dg_': 'diagnose'}
GROUP = {'quicklook': 'Quicklook', 'calibration': 'Calibration', 'delay_fit': 'Delay fit',
         'sensitivity': 'Sensitivity', 'diagnose': 'Diagnose'}
QA_STYLE = 'p => p.value ? {background: `var(--color-qa-${p.value.replace(/_/g, "-")})`} : null'


def read(setdir: Path, stations: list[str], cal_run: str | None, delay_run: str | None) -> tuple[dict, tuple]:
    """(set_summary.summary() of a set, read again only when its files change; the set's calibration and delay fit
    runs to pick from). Runs that are None or gone are the newest."""
    cal_runs, delay_runs = set_summary.cal_runs(setdir), set_summary.delay_runs(setdir)
    cal_run = cal_run if cal_run in cal_runs else next(iter(cal_runs), None)
    delay_run = delay_run if delay_run in delay_runs else next(iter(delay_runs), None)
    key = (str(setdir), cal_run, delay_run)
    sig = (tuple(stations), set_summary.signature(setdir, cal_run, delay_run))
    hit = _CACHE.get(key)
    if hit is None or hit[0] != sig:
        hit = _CACHE[key] = (sig, set_summary.summary(setdir, stations, cal_run, delay_run))
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
    return hit[1], (cal_runs, delay_runs)


def report_of(field: str) -> str | None:
    """The report a summary column comes from."""
    return next((r for p, r in PREFIX.items() if field.startswith(p)), None)


def column_defs(shown: set[str]) -> list[dict]:
    """AG Grid columns of the summary: Station, then a group per report in `shown`."""
    station, groups = None, {}
    for key, (head, _, tip) in set_summary.COLUMNS.items():
        col = {'field': key, 'headerName': head, 'headerTooltip': tip or None, 'width': 108}
        if key == 'station':
            station = col | {'pinned': 'left', 'width': 95, 'sort': None}
            continue
        if key.endswith('_qa'):
            col |= {'width': 135, ':cellStyle': QA_STYLE, ':valueFormatter': 'p => (p.value ?? "").replace(/_/g, " ")'}
        elif key == 'dly_ref':
            col |= {'width': 95}
        else:
            col |= {'filter': 'agNumberColumnFilter', 'type': 'numericColumn'}
        rep = report_of(key)
        if rep in shown:
            groups.setdefault(rep, []).append(col)
    return [station, *({'headerName': GROUP[r], 'groupId': r, 'children': c} for r, c in groups.items())]


def summary_view(s: Path, stations: list[str], open_report: Callable[[Path], None], active: Callable[[], bool]):
    """The Summary tab of set `s`.

    Args:
        stations (list): Stations to list even where no report has run.
        open_report (callable): Shows a run folder's report.
        active (callable): Whether the tab is shown: the files are read only then.
    """
    rep = s / 'reports'
    view = {'cal': None, 'delay': None, 'result': None, 'runs': None, 'checked': 0.0, 'busy': False}

    async def load(force: bool = False):
        if view['busy'] or not active() or (not force and time.monotonic() - view['checked'] < RECHECK_S):
            return
        view['busy'] = True
        try:
            r, runs = await run.io_bound(read, s, stations, view['cal'], view['delay'])
        finally:
            view['busy'] = False
            view['checked'] = time.monotonic()
        if grid.is_deleted:
            return
        if runs != view['runs']:
            view['runs'] = runs
            view.update(cal=r['cal_run'], delay=r['delay_run'])  # Before set_options(), so pick() sees no change
            cal_pick.set_options(runs[0], value=r['cal_run'])
            delay_pick.set_options(runs[1], value=r['delay_run'])
            cal_pick.set_visibility(bool(runs[0]))
            delay_pick.set_visibility(bool(runs[1]))
        if r is view['result']:  # Unchanged: keep the grid's sort and filters
            return
        view['result'] = r
        shown = set(r['sources'])
        # Through the grid's API: replacing grid.options and calling update() doesn't reliably reach the browser
        grid.run_grid_method('setGridOption', 'columnDefs', column_defs(shown))
        grid.run_grid_method('setGridOption', 'rowData', r['rows'])
        grid.run_grid_method('setGridOption', 'loading', False)
        missing = [GROUP[k] for k in GROUP if k not in shown]
        notes.set_text(f'Not run: {", ".join(missing)}.' if missing else '')
        errors.set_text(' '.join(f'Cannot read {GROUP[k]}: {e}.' for k, e in r['errors'].items()))
        errors.set_visibility(bool(r['errors']))

    def pick(which: str, value):
        if value != view[which]:
            view[which] = value
            ui.timer(0, lambda: load(force=True), once=True)

    def on_cell(e):
        rep_name = report_of(e.args.get('colId') or '')
        folder = (view['result'] or {}).get('sources', {}).get(rep_name)
        if folder:
            # A delay fit's report is the delay_fit folder's, which lists its runs
            open_report(rep / ('delay_fit' if rep_name == 'delay_fit' else folder))

    with ui.row().classes('w-full items-center gap-2'):
        ui.label('Shows each station\'s results from the reports run on the set').classes('text-grey-8')
        ui.space()
        cal_pick = ui.select([], label='Calibration run', on_change=lambda e: pick('cal', e.value)).props(
            'dense outlined options-dense'
        ).classes('w-64')
        delay_pick = ui.select([], label='Delay fit run', on_change=lambda e: pick('delay', e.value)).props(
            'dense outlined options-dense'
        ).classes('w-64')
        cal_pick.set_visibility(False)
        delay_pick.set_visibility(False)
        ui.button(
            icon='download',
            on_click=lambda: grid.run_grid_method('exportDataAsCsv', {'fileName': f'{s.name}_summary.csv'}),
        ).props('flat dense').tooltip('Download the table as CSV')
    grid = ui.aggrid(
        {'columnDefs': column_defs(set()), 'rowData': [], 'loading': True, **GRID_OPTIONS,
         'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'sortable': True}},
        auto_size_columns=False,
    ).classes('ui-grid w-full').style('height: 60vh')
    grid.on('cellClicked', on_cell)
    with ui.row().classes('w-full gap-3'):
        notes = ui.label().classes('text-xs text-grey-7')
        ui.label('Click a cell to open its report.').classes('text-xs text-grey-7')
    errors = ui.label().classes('text-xs text-orange-9')
    errors.set_visibility(False)
    ui.timer(1.0, load)  # Reads once the tab is shown, then checks every RECHECK_S
