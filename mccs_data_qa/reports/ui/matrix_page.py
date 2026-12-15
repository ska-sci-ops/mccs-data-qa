"""matrix_page.py: The Report matrix page (`matrix/`) of the report UI: every converted set against every report.

Each cell says where a report stands on a set (report_state.py): not run, n/a, done, stale, failed, queued or
running, and how long ago its newest run ran, e.g. "done ×2 (1d)"; Calibration and Sun holography count their runs
and show the worst. The bar on the left of a done or stale cell is yellow if it was made with a mccs-data-qa older
than the version picked (the installed one at first), else green; *Older than* filters to those sets. Hover a cell for each run: its name, age, state, why, and version. The set's
AWST start and set QA mark have columns of their own. Click a cell to open that report on the Reports page (a report
not run opens the set, where it can be run), or the Set cell to open the set.

*Rerun stale* lists the stale reports of the ticked sets (or else of every set shown); optionally the failed ones,
those made with an older mccs-data-qa, and the reports that read a calibration run being rerun. Queue runs each
again with the options it last ran with.
The page reads the sets' files again every few seconds, so it follows the queue. Registered by report_ui.main().
"""

import json
from pathlib import Path

from nicegui import run, ui

from mccs_data_qa.reports.ui import report_state
from mccs_data_qa.reports.ui.calsets import (
    CALIBRATION,
    INFO,
    QA_ICON,
    REPORTS,
    SCRIPTS,
    SET_YAML,
    STATE,
    nav,
    read_set,
    report_dir,
    run_for,
    run_label,
    set_of,
    set_qa,
)
from mccs_data_qa.reports.ui.jobs import VERSION
from mccs_data_qa.reports.ui.report_ui import TITLE, header_nav, queue_views, report_theme
from mccs_data_qa.reports.ui.ui_kit import GRID_OPTIONS, ask_reviewer, brand, reviewer

REFRESH_S = 5.0
LABEL = {'none': '·', 'n/a': 'n/a', 'done': 'done', 'stale': 'stale', 'failed': 'failed', 'queued': 'queued',
         'running': 'running'}
OLD_COLOR, NEW_COLOR = '#f2c200', '#34a853'  # The bar of a cell made with an older / the installed mccs-data-qa
# Helpers of the cells' renderers and tooltips, in the page: ages from timestamps, which tick on in the browser
HELPERS_JS = '''
window.mx = {
  age: (t) => { if (!t) return ''; const s = Date.now() / 1000 - t;
    return s < 3600 ? `${Math.max(1, Math.round(s / 60))}m` : s < 86400 ? `${Math.round(s / 3600)}h`
         : `${Math.round(s / 86400)}d`; },
  ageLong: (t) => { if (!t) return 'time unknown'; const s = Date.now() / 1000 - t;
    return s < 3600 ? `${Math.max(1, Math.round(s / 60))} min` : s < 86400 ? `${Math.round(s / 3600)} h`
         : `${Math.round(s / 86400)} d`; },
};
'''
# A cell: its state's chip with the run count and the newest run's age, e.g. "done ×2 (1d)"; done and stale cells
# have a bar on the left for the mccs-data-qa version that made them
CELL_JS = '''p => {
  const c = p.value; if (!c) return '';
  const n = c.n > 1 ? ` ×${c.n}` : '';
  const age = c.t && ['done', 'stale', 'failed'].includes(c.state) ? ` (${mx.age(c.t)})` : '';
  const bar = ['done', 'stale'].includes(c.state) ? ` style="border-left: 4px solid ${c.old ? 'OLD' : 'NEW'}"` : '';
  return `<span class="mx-cell mx-${c.state.replace('/', '')}"${bar}>${LABELS[c.state] || c.state}${n}${age}</span>`;
}'''.replace('LABELS', json.dumps(LABEL)).replace('OLD', OLD_COLOR).replace('NEW', NEW_COLOR)
# Its tooltip: a line per run, newest first: name (age): state, why, and the version if older than the one picked
TIP_JS = '''p => {
  const c = p.value; if (!c) return '';
  if (!c.runs || !c.runs.length) return c.why || (c.state === 'none' ? 'Not run' : '');
  const lines = c.runs.map((r) => {
    const head = `${r[0] ? r[0] + ' ' : ''}(${mx.ageLong(r[3])} ago): ${r[1]}`;
    const why = r[2] ? ` · ${r[2]}` : '';
    const v = r[4] ? ` · mccs-data-qa ${r[4]}${r[5] ? ' (by date)' : ''}${r[6] ? `, older than ${window.reportMatrixMin}` : ''}` : '';
    return head + why + v;
  });
  if (c.qa) lines.push(`Quicklook QA: ${c.qa.replace(/_/g, ' ')}`);
  if (c.state === 'queued' || c.state === 'running') lines.unshift(c.why);
  return lines.join('\\n');
}'''
QA_STYLE = 'p => p.value ? {background: `var(--color-qa-${p.value.replace(/_/g, "-")})`} : null'
SEVERITY_JS = json.dumps(report_state.SEVERITY)
CSS = '''
.mx-cell { display: inline-block; min-width: 70px; padding: 0 8px; line-height: 22px; border-radius: 4px;
           font-size: 12px; text-align: center; cursor: pointer; }
.mx-none { color: #9aa0a6; } .mx-na { color: #bdc1c6; font-style: italic; }
.mx-done { background: #e6f4ea; color: #1e6b34; }
.mx-stale { background: #fff1c2; color: #7a5600; font-weight: 600; }
.mx-failed { background: #fde2e1; color: #a50e0e; font-weight: 600; }
.mx-queued { background: #e8eaed; color: #3c4043; } .mx-running { background: #d2e3fc; color: #174ea6; }
.ui-grid .mx-set { color: var(--q-primary); text-decoration: underline; cursor: pointer; }
.ag-tooltip { white-space: pre-line; max-width: 640px; }
'''


def bar_html(color: str, text: str) -> str:
    """A legend entry for the cells' left bar."""
    return f'<span style="border-left: 4px solid {color}; padding-left: 4px">{text}</span>'


def set_folders(root: Path) -> list[Path]:
    """The converted sets in the root, newest first."""
    return sorted((p for p in root.iterdir() if (p / SET_YAML).exists()), key=lambda p: p.name.split('_', 1)[-1],
                  reverse=True)


def awst(s: Path) -> str:
    """The set's first observation's Perth local time, 'yyyy-mm-dd hh:mm', from its calibration_set.yaml."""
    times = [str(d.get('Perth Local Time (AWST)') or '') for d in read_set(s).get('set_details') or []]
    times = sorted(t for t in times if t)
    return times[0][:16].replace('T', ' ') if times else ''


def disk_rows(root: Path, names: list[str]) -> list[dict]:
    """A row per converted set, from its files (in a worker thread): its name, date, AWST start, LST, set QA mark
    and a cell per report."""
    rows = []
    for s in set_folders(root):
        parts = s.name.split('_')  # set_<date>_<LST>[_<station>]
        lst = parts[2] if len(parts) > 2 and parts[2].isdigit() else None
        rows.append({
            'set': s.name, 'kind': parts[0], 'date': parts[1] if len(parts) > 1 else '', 'awst': awst(s),
            'lst': int(lst) / 10 if lst else None, 'qa': set_qa(s), **report_state.disk_row(s, names),
        })
    return rows


def against(cell: dict, threshold: str) -> dict:
    """A cell with its runs' old flags (and its own: a done or stale run is old) against a version threshold."""
    runs = [[*r[:6], report_state.older_than(r[4], threshold)] for r in cell.get('runs') or []]
    return cell | {'runs': runs, 'old': any(r[6] for r in runs if r[1] in ('done', 'stale'))}


def with_queue(rows: list[dict], root: Path, names: list[str], threshold: str = VERSION) -> list[dict]:
    """Rows with this UI's runs and queue laid over, the runs older than the threshold version marked, and each
    row's counts of stale, failed and old reports."""
    out = []
    for r in rows:
        s = root / r['set']
        r = r | {n: against(report_state.queue_state(s, n, r[n]), threshold) for n in names}
        r['_stale'] = sum(r[n]['state'] == 'stale' for n in names)
        r['_failed'] = sum(r[n]['state'] == 'failed' for n in names)
        r['_old'] = sum(bool(r[n].get('old')) for n in names)
        out.append(r)
    return out


def columns(names: list[str]) -> list[dict]:
    cols = [
        {'field': 'set', 'headerName': 'Set', 'pinned': 'left', 'width': 200, 'cellClass': 'mx-set',
         'filter': 'agTextColumnFilter'},
        {'field': 'date', 'headerName': 'Date (UTC)', 'width': 115, 'filter': 'agTextColumnFilter'},
        {'field': 'awst', 'headerName': 'AWST', 'width': 140, 'filter': 'agTextColumnFilter',
         'headerTooltip': 'Perth local time (UTC+8) of the set\'s first observation'},
        {'field': 'lst', 'headerName': 'LST (h)', 'width': 90, 'filter': 'agNumberColumnFilter'},
        {'field': 'qa', 'headerName': 'QA', 'width': 130, 'filter': 'agTextColumnFilter', ':cellStyle': QA_STYLE,
         ':valueFormatter': 'p => (p.value ?? "").replace(/_/g, " ")',
         'headerTooltip': f'The set\'s QA mark ({", ".join(QA_ICON)}), set on its Set tab'},
    ]
    for n in names:
        cols.append({
            'field': n, 'headerName': INFO.get(n, ('', n))[1], 'width': 150, 'headerTooltip': INFO.get(n, ('', n, ''))[2],
            ':cellRenderer': CELL_JS, ':tooltipValueGetter': TIP_JS,
            ':filterValueGetter': f'p => p.data[{json.dumps(n)}]?.state', 'filter': 'agTextColumnFilter',
            ':getQuickFilterText': 'p => p.value?.state',
            ':comparator': f'(a, b) => ({SEVERITY_JS}[a?.state] ?? 0) - ({SEVERITY_JS}[b?.state] ?? 0)',
            'suppressFieldDotNotation': True,
        })
    return cols


def open_report(s: Path, name: str | None):
    """Open a set on the Reports page, showing a report's run (the comparison page for several calibration runs)."""
    show = None
    if name:
        runs = report_state.run_folders(s, name)
        d = runs[0] if len(runs) == 1 else report_dir(s, name) if runs and name in CALIBRATION else None
        show = run_for(d, name) if d is not None else None
    nav().update(dir=s.parent, set=s, **({'show_run': show} if show else {}))
    ui.navigate.to('../')


async def rerun_dialog(root: Path, sets: list[Path], names: list[str], old: bool = False, threshold: str = VERSION):
    """List the reruns of some sets' stale reports, with options (`old`: those made with a mccs-data-qa older than
    `threshold`), and queue them."""
    opts = {'failed': False, 'downstream': True, 'old': old, 'threshold': threshold}
    state = {'plan': []}

    with ui.dialog() as dialog, ui.card().classes('w-[960px] max-w-[95vw]'):
        ui.label('Rerun stale reports').classes('text-h6')
        ui.label(
            f'In {len(sets)} set{"s" * (len(sets) != 1)}. Each runs again with the options it last ran with. A report '
            'that reads a calibration run waits for its rerun.'
        ).classes('text-xs text-grey-7')
        with ui.row().classes('items-center gap-4'):
            ui.checkbox('Also rerun failed reports', value=False,
                        on_change=lambda e: (opts.update(failed=e.value), plan_view.refresh()))
            ui.checkbox(f'Also rerun reports made with mccs-data-qa older than {threshold}', value=old,
                        on_change=lambda e: (opts.update(old=e.value), plan_view.refresh())).tooltip(
                'The cells with a yellow bar: done, but with an older release, so without its fixes. Pick the '
                'version on the page.')
            ui.checkbox('Also rerun what reads a rerun calibration', value=True,
                        on_change=lambda e: (opts.update(downstream=e.value), plan_view.refresh())).tooltip(
                'Delay fits, comparisons, sensitivity and Diagnose runs that read a calibration run being rerun')

        @ui.refreshable
        def plan_view():
            plan = report_state.rerun_plan(sets, names, **opts)
            state['plan'] = plan
            if not plan:
                ui.label('Nothing to rerun: no report here is stale.').classes('text-grey-7 q-my-md')
                queue_btn.set_enabled(False)
                return
            rows = [{'set': p['set'].name, 'report': INFO.get(p['name'], ('', p['name']))[1],
                     'run': run_label(p['dir']).split(' / ', 1)[1], 'why': p['why'],
                     'cals': ', '.join(c.name for c in p['cals'] or [])} for p in plan]
            ui.aggrid({
                'columnDefs': [
                    {'field': 'set', 'headerName': 'Set', 'width': 190},
                    {'field': 'report', 'headerName': 'Report', 'width': 130},
                    {'field': 'run', 'headerName': 'Run', 'width': 210, 'tooltipField': 'run'},
                    {'field': 'why', 'headerName': 'Why', 'flex': 1, 'tooltipField': 'why'},
                    {'field': 'cals', 'headerName': 'Refits', 'width': 160, 'tooltipField': 'cals',
                     'headerTooltip': 'For a delay fit: the calibration runs it fits again'},
                ],
                'rowData': rows, **GRID_OPTIONS,
            }, auto_size_columns=False).classes('ui-grid w-full').style(f'height: {min(60 + 36 * len(rows), 420)}px')
            queue_btn.set_text(f'Queue {len(plan)} rerun{"s" * (len(plan) != 1)}')
            queue_btn.set_enabled(True)

        with ui.row().classes('w-full justify-end gap-2') as buttons:
            ui.button('Cancel', on_click=lambda: dialog.submit(False)).props('flat no-caps')
            queue_btn = ui.button('Queue', icon='replay', on_click=lambda: dialog.submit(True)).props(
                'unelevated no-caps')
        plan_view()
        buttons.move(target_index=-1)  # Below the plan
    go = await dialog
    plan = state['plan']
    dialog.delete()
    if not go or not plan:
        return
    if not await ask_reviewer():
        return
    queued, skipped = 0, []
    for p in plan:  # Calibration runs first, so the reports reading them queue behind
        job = report_state.rerun_job(p['set'], p['name'], p['dir'], reviewer(), p['cals'])
        if isinstance(job, str):
            skipped.append(f'{run_label(p["dir"])}: {job}')
            continue
        REPORTS.add(job)
        queued += 1
    ui.notify(f'Queued {queued} rerun{"s" * (queued != 1)}: they show on the Queue menu',
              type='positive' if queued else 'info')
    if skipped:
        ui.notify(f'Skipped {len(skipped)}: ' + '; '.join(skipped[:4]) + (' …' if len(skipped) > 4 else ''),
                  type='warning', multi_line=True, timeout=15000)


@ui.page('/matrix/')
async def matrix_page():
    """Report matrix: every converted set against every report, and reruns of the stale ones."""
    root = STATE['root']
    names = list(SCRIPTS)
    view = {'rows': None, 'disk': None, 'sent': None, 'busy': False, 'only': 'all', 'min': VERSION}

    def summary_text() -> str:
        rows = view['rows'] or []
        stale = sum(r['_stale'] for r in rows)
        failed = sum(r['_failed'] for r in rows)
        sets = sum(bool(r['_stale'] or r['_failed']) for r in rows)
        old = sum(r['_old'] for r in rows)
        return (f'{len(rows)} sets · {stale} stale and {failed} failed reports, in {sets} sets · {old} made with '
                f'mccs-data-qa older than {view["min"]}')

    async def refresh():
        if view['busy']:
            return
        view['busy'] = True
        try:
            rows = await run.io_bound(disk_rows, root, names)
        finally:
            view['busy'] = False
        if grid.is_deleted:
            return
        view['disk'] = rows
        show(rows)

    def show(disk: list[dict]):
        """Push the rows to the grid against the version picked, if they changed."""
        rows = with_queue(disk, root, names, view['min'])
        view['rows'] = rows
        sent = json.dumps(rows, default=str)
        if sent != view['sent']:  # Unchanged: leave the grid alone
            view['sent'] = sent
            grid.run_grid_method('setGridOption', 'rowData', rows)
        grid.run_grid_method('setGridOption', 'loading', False)
        summary.set_text(summary_text())

    def pick_version(v: str):
        """Compare the runs against another version: their bars, tooltips, the Older than filter and its reruns."""
        if not v or v == view['min']:
            return
        view['min'] = v
        ui.run_javascript(f'window.reportMatrixMin = {json.dumps(v)}')
        legend_new.set_content(bar_html(NEW_COLOR, f'mccs-data-qa {v} or newer'))
        legend_old.set_content(bar_html(OLD_COLOR, f'older than {v}'))
        if view['disk'] is not None:
            show(view['disk'])
        grid.run_grid_method('onFilterChanged')

    def show_only(which: str):
        """Filter the rows: 'all', 'issues' (stale or failed reports) or 'old' (reports from an older version)."""
        view['only'] = which
        ui.run_javascript(f'window.reportMatrixOnly = {json.dumps(which)}')
        grid.run_grid_method('onFilterChanged')

    async def on_cell(e):
        a = e.args
        r = a.get('data') or {}
        col = a.get('colId')
        if not r.get('set'):
            return
        s = root / r['set']
        if col in names:
            open_report(s, col if r[col]['state'] not in ('none', 'n/a') else None)
        elif col == 'set':
            open_report(s, None)

    async def rerun():
        picked = await grid.get_selected_rows()
        if not picked:  # Else every set the filters show
            picked = await grid.get_client_data(method='filtered_sorted')
        await rerun_dialog(root, [root / r['set'] for r in picked], names, old=view['only'] == 'old',
                           threshold=view['min'])
        await refresh()

    report_theme()
    ui.add_css(CSS)
    ui.add_head_html(f'<script>{HELPERS_JS}</script>')
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Report matrix').classes('text-subtitle1 opacity-80')
        ui.space()
        header_nav(
            'matrix/',
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (nav().update(show_tool=r), ui.navigate.to('../jobs/')),
            ),
        )

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
            search = ui.input(placeholder='Search for a set, date or state (stale, failed…)').props(
                'dense outlined clearable').classes('w-80')
            search.on_value_change(lambda e: grid.run_grid_method('setGridOption', 'quickFilterText', e.value or ''))
            ui.toggle({'all': 'All sets', 'issues': 'Stale or failed', 'old': 'Older than'}, value='all',
                      on_change=lambda e: show_only(e.value)).props('dense no-caps').tooltip(
                'Show every set, the sets with stale or failed reports, or those with reports made with a '
                'mccs-data-qa older than the version picked (yellow bar)')
            ui.select(report_state.versions(), value=VERSION, label='Version',
                      on_change=lambda e: pick_version(e.value)).props('dense outlined options-dense').classes(
                'w-28').tooltip('Reports made with an older mccs-data-qa get a yellow bar, and the Older than '
                                'filter and Rerun stale pick them. The installed version is ' + (VERSION or '?'))
            ui.button('Clear filters', icon='filter_alt_off', on_click=lambda: (
                search.set_value(''), grid.run_grid_method('setFilterModel', None))).props('flat dense no-caps')
            ui.space()
            summary = ui.label('Reading the sets…').classes('text-xs text-grey-7')
            ui.button('Rerun stale…', icon='replay', on_click=rerun).props('unelevated dense no-caps').tooltip(
                'Rerun the stale reports of the ticked sets, or of every set shown if none is ticked')
        with ui.row().classes('items-center gap-1 text-xs text-grey-7'):
            ui.label('Stale: the set was converted again, or a calibration run it read ran again, after the report '
                     'ran. Left bar:')
            legend_new = ui.html(bar_html(NEW_COLOR, f'mccs-data-qa {VERSION} or newer'))
            legend_old = ui.html(bar_html(OLD_COLOR, f'older than {VERSION}'))
            ui.label('(for runs before versions were recorded, by date). Hover a cell for its runs; click it to open '
                     'the report.')
        grid = ui.aggrid({
            'columnDefs': columns(names),
            'rowData': [],
            'loading': True,
            **GRID_OPTIONS,
            'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'sortable': True, 'floatingFilter': True},
            ':getRowId': 'p => p.data.set',
            ':isExternalFilterPresent': '() => (window.reportMatrixOnly || "all") !== "all"',
            ':doesExternalFilterPass': 'n => window.reportMatrixOnly === "old" ? n.data._old > 0 '
                                       ': n.data._stale + n.data._failed > 0',
            'rowSelection': {'mode': 'multiRow', 'checkboxes': True, 'headerCheckbox': True, 'selectAll': 'filtered',
                             'enableClickSelection': False},
            'selectionColumnDef': {'pinned': 'left', 'width': 50, 'headerTooltip': 'Tick sets to rerun'},
            'tooltipShowDelay': 300,
        }, auto_size_columns=False).classes('ui-grid w-full').style('height: 78vh')
        grid.on('cellClicked', on_cell)
    ui.timer(REFRESH_S, refresh)
    await ui.context.client.connected()
    ui.run_javascript(f'window.reportMatrixOnly = "all"; window.reportMatrixMin = {json.dumps(VERSION)}')
    await refresh()
