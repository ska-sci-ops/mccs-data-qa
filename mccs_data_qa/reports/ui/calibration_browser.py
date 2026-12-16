"""calibration_browser.py: The Browse sets page (`sets/`) of the report UI.

Lists every set of several observations in `<db>/calibration_sets.parquet`, converts a set into `--root` with
mccs-convert-set, and updates the database (mccs-spider, then mccs-analyse). A single sweep converts on its own, as a
run, from the Observation log. Tags are edited in the grid's Tags cell or in the panel below it. Converted sets can be
ticked, and Analyse writes a Jupyter notebook comparing the ticked ones (notebook_dialog.compare_dialog()). These run
in their own queue (calsets.TOOLS), alongside the reports; their logs are on the History page. Registered by
report_ui.main(); the grid columns are report_ui.set_columns().
"""

from pathlib import Path

from nicegui import app, run, ui

from mccs_data_qa import db_sync
from mccs_data_qa.reports.ui import calsets
from mccs_data_qa.reports.ui.argparse_form import (
    PARSERS,
    argv_error,
    build_argv,
    form_state,
    load_parser,
)
from mccs_data_qa.reports.ui.calsets import (
    CONVERT,
    CONVERT_SET_ARGS,
    SET_YAML,
    SPIDER,
    STATE,
    nav,
    TOOLS,
    all_tags,
    convert_dir,
    load_sets,
    save_set_tags,
    sets_file,
    set_of,
    set_row_state,
    set_tags,
)
from mccs_data_qa.reports.ui.disk import WARM_EVERY, warm
from mccs_data_qa.reports.ui.jobs import Job, Run, ago
from mccs_data_qa.reports.ui.notebook_dialog import compare_dialog
from mccs_data_qa.reports.ui.report_ui import (
    TITLE,
    header_nav,
    queue_views,
    report_theme,
    set_columns,
)
from mccs_data_qa.reports.ui.ui_kit import (
    GRID_OPTIONS,
    brand,
    confirm,
    options_form,
    placeholder_run,
    reviewer,
    search_table,
    tag_select,
)

SPIDER_FORM = {'new': True, 'check': True, 'all': False, 'scan': False, 'upload': True}  # Update database options, by default
_SPIDER: dict[str, dict] = {}  # Update database options per browser, kept across its pages


@ui.page('/sets/')
async def sets_page():
    """Browse sets: a grid of calibration_sets.parquet with a Convert button per set, and the database update."""
    root, db = STATE['root'], STATE['db']
    xlsx = db / 'calibration_sets.xlsx'  # What mccs-convert-set reads
    sets = lambda: sets_file(db)  # noqa: E731  What this page reads: the Parquet, or an older database's workbook
    # Filled by reload_if_new() once the page is sent: reading the sets can outlast the page's 3 s response_timeout
    rows, details, by_id = [], {}, {}
    view = {'set': None, 'mtime': None, 'picked': []}  # picked: the ticked rows
    want = nav().pop('browse_set', None)  # A set to show, from the Observation log or Coverage page
    if CONVERT not in PARSERS:
        load_parser(CONVERT)
    browser = app.storage.browser['id']  # Each browser has its own options
    fields, values = form_state(CONVERT, CONVERT_SET_ARGS, browser)
    spider = _SPIDER.setdefault(browser, dict(SPIDER_FORM))

    def refresh_rows():
        """Push the rows whose action, QA, reports or tags changed, keeping the grid's filters, sort and scroll."""
        names = calsets.folder_names(root)
        changed, panel = [], False
        for r in rows:
            st = set_row_state(r, names)
            diff = {k for k, v in st.items() if r[k] != v}
            if diff:
                r.update(st)
                changed.append(r)
                # The panel's tag editor shows its own edits: rebuilding it would drop the focus mid-typing
                panel |= r['set_id'] == view['set'] and bool(diff - {'tags'})
        if changed:
            grid.run_grid_method('applyTransaction', {'update': changed})
        if panel:
            selected.refresh()

    async def reload_if_new():
        """Reload the grid when the database update rewrites calibration_sets.parquet."""
        mtime = sets().stat().st_mtime if sets().exists() else None
        if mtime == view['mtime']:
            return
        first = view['mtime'] is None
        view['mtime'] = mtime
        try:
            new, det = await run.io_bound(load_sets, sets(), root)
        finally:
            grid.run_grid_method('setGridOption', 'loading', False)  # Don't leave the overlay up on a bad file
        rows[:] = new
        details.clear()
        details.update(det)
        by_id.clear()
        by_id.update({r['set_id']: r for r in rows})
        # rows is the list in grid.options, refilled in place; assigning grid.options would rebuild the grid
        # and drop its filters and sort
        grid.run_grid_method('setGridOption', 'rowData', rows)
        updated.set_text(workbook_text())
        empty.set_visibility(not rows)
        refresh_rows()
        if not first:
            ui.notify(f'Reloaded {len(rows)} calibration sets')

    def workbook_text() -> str:
        if view['mtime']:
            return f'{sets().name}, updated {ago(view["mtime"])}'
        # mtime is only set once reload_if_new() has read the file
        return f'{sets().name}, loading…' if sets().exists() else f'No {sets()}'

    def open_in_reports(d: Path):
        nav().update(dir=d.parent, set=d)
        ui.navigate.to('../')

    def show_tool(d: Path):
        """Open the History page on the convert / database-update job in a folder: its run, or the queued job
        until it starts."""
        r, job = TOOLS.runs.get(d), TOOLS.job(d)
        nav()['show_tool'] = placeholder_run(job) if job and not (r and r.live) else r or Run.load(d)
        ui.navigate.to('../jobs/')

    async def convert(row: dict):
        d = Path(row['folder'])
        conv = convert_dir(d)
        if row['action'] == 'missing':
            ui.notify(f'Set {row["set_id"]} is no longer on disk, so there is nothing to convert')
            return
        if row['action'] == 'running' or row['action'].startswith('queued'):
            show_tool(conv)
            return
        if (d / SET_YAML).exists() and not await confirm_reconvert(row, d):
            return
        argv = [
            str(row['set_id']),
            f'--xlsx={xlsx}',
            f'--daq-dir={STATE["daq_dir"]}',
            f'--out-dir={root}',
            *build_argv(fields, values),
        ]
        if err := argv_error(PARSERS[CONVERT], argv):
            ui.notify(f'Not converted: {err}', type='negative')
            return
        TOOLS.add(Job(conv, CONVERT, argv, by=reviewer()))
        ui.notify(f'Converting set {row["set_id"]}: its log is on the History page')
        refresh_rows()

    async def confirm_reconvert(row: dict, d: Path) -> bool:
        return await confirm(
            f'Re-convert set {row["set_id"]}?', 'Re-convert', 'replay',
            body=f'This rewrites the UVX files and {SET_YAML} in {d}. Its reports are kept.',
        )

    def queue_update(*extra: str) -> bool:
        """Queue mccs-spider on the database; False if an update is already running or queued."""
        d = root / '.update_db'  # Hidden from the folder browser, and outside db/ so it isn't uploaded
        if ((r := TOOLS.runs.get(d)) and r.live) or TOOLS.position(d):
            ui.notify('A database update is already running or queued')
            return False
        argv = [str(STATE['daq_dir']), f'--outdir={db}', '--analyse', *extra]
        # Always a new job: finished runs stay in TOOLS.runs, so checking only for a run would never queue another
        TOOLS.add(Job(d, SPIDER, argv, by=reviewer()))
        ui.notify('Updating the database: its log is on the History page')
        return True

    def update_db():
        if not (spider['new'] or spider['check'] or spider['scan']):
            ui.notify('There is nothing to update: tick Spider new folders, Update file availability or Rescan')
            return
        extra = ['--no-spider'] * (not spider['new']) + ['--no-check-exists'] * (not spider['check'])
        extra += ['--no-skip-existing'] * (spider['new'] and spider['all'])
        extra += ['--scan-test-executions', f'--test-executions-dir={STATE["test_executions"]}'] * spider['scan']
        extra += ['--no-upload'] * (not spider['upload'])
        queue_update(*extra)

    async def resolve_conflicts():
        """Put the cells that differ from acacia's copy to the user, then queue the update again to apply the answers."""
        todo = db_sync.pending(db)
        if not todo:
            check_conflicts()
            return
        rows = [{**{k: c[k] for k in ('id', 'file', 'key', 'column', 'local', 'remote')}, 'keep': ''} for c in todo]
        with ui.dialog().props('full-width') as dialog, ui.card().classes('w-full max-w-6xl'):
            ui.label(f'{len(rows)} cells differ from acacia').classes('text-h6')
            ui.label(
                'The MCCS server and the data analysis server each changed these cells. Choose which value to keep in '
                'each row (or use the buttons for all); the update then merges, rebuilds the workbooks and uploads.'
            ).classes('text-xs text-grey-7')
            grid = ui.aggrid(
                {
                    'columnDefs': [
                        {'field': 'file', 'headerName': 'File', 'width': 120},
                        {'field': 'key', 'headerName': 'Row', 'flex': 1, 'minWidth': 110},
                        {'field': 'column', 'headerName': 'Column', 'width': 100},
                        {'field': 'local', 'headerName': 'Local (this server)', 'flex': 1, 'minWidth': 100},
                        {'field': 'remote', 'headerName': 'Acacia', 'flex': 1, 'minWidth': 100},
                        {'field': 'keep', 'headerName': 'Keep', 'width': 100, 'editable': True,
                         'cellEditor': 'agSelectCellEditor', 'cellEditorParams': {'values': ['Local', 'Acacia']},
                         'cellClass': 'font-bold'},
                    ],
                    'rowData': rows,
                    'defaultColDef': {'sortable': True, 'filter': True, 'resizable': True},
                    ':getRowId': 'p => p.data.id',
                    'singleClickEdit': True,
                }
            ).classes('h-96')
            def update_ok():
                left = sum(not r['keep'] for r in rows)
                ok.set_enabled(not left)
                ok.set_text('Apply and upload' if not left else f'Choose {left} more')

            def keep(e):
                by_id[e.args['data']['id']]['keep'] = e.args['newValue'] or ''
                update_ok()

            def keep_all(v: str):
                for r in rows:
                    r['keep'] = v
                grid.run_grid_method('setGridOption', 'rowData', rows)
                update_ok()

            def apply():
                db_sync.save_resolutions(db, {r['id']: 'local' if r['keep'] == 'Local' else 'remote' for r in rows})
                if queue_update('--no-spider', '--no-check-exists'):
                    dialog.close()

            by_id = {r['id']: r for r in rows}
            grid.on('cellValueChanged', keep)
            with ui.row().classes('w-full items-center'):
                ui.button('Keep all local', on_click=lambda: keep_all('Local')).props('flat dense no-caps')
                ui.button('Keep all acacia', on_click=lambda: keep_all('Acacia')).props('flat dense no-caps')
                ui.space()
                ui.button('Close', on_click=dialog.close).props('flat dense no-caps')
                ok = ui.button('Apply and upload', icon='cloud_upload', on_click=apply).props('unelevated no-caps')
            update_ok()
        dialog.open()

    def check_conflicts():
        """Show Resolve conflicts while an update waits on the user's choices."""
        n = len(db_sync.pending(db))
        resolve.set_text(f'Resolve conflicts ({n})')
        resolve.set_visibility(bool(n))

    async def on_selection():
        """Keep the ticked sets, and say how many on the Analyse button."""
        view['picked'] = await grid.get_selected_rows()
        n = len(view['picked'])
        analyse.set_text(f'Analyse ({n})' if n else 'Analyse')
        analyse.set_enabled(n > 0)
        clear_picked.set_visibility(n > 0)

    async def analyse_picked():
        """Write a notebook on the ticked sets that are converted, in set order, and offer to open it."""
        picked = sorted((by_id.get(r.get('set_id')) or r for r in view['picked']), key=lambda r: r['set_id'])
        ok = [r for r in picked if (Path(r['folder']) / SET_YAML).exists()]
        if len(ok) < len(picked):
            ui.notify(f'{len(picked) - len(ok)} of the ticked sets are not converted, so they are left out')
        if not ok:
            return
        await compare_dialog([Path(r['folder']) for r in ok])

    async def on_cell(e):
        a = e.args
        row = by_id.get((a.get('data') or {}).get('set_id'))
        if row is None:
            return
        view['set'] = row['set_id']
        selected.refresh()
        col = a.get('colId')
        if col == 'action':
            await convert(row)
        elif col in ('qa', 'reports') and (Path(row['folder']) / SET_YAML).exists():
            open_in_reports(Path(row['folder']))

    def on_edit(e):
        """Save tags edited in the grid, show them as stored (cleaned), and update the panel below."""
        a = e.args
        row = by_id.get((a.get('data') or {}).get('set_id'))
        if a.get('colId') != 'tags' or row is None:
            return
        name = Path(row['folder']).name
        try:
            save_set_tags(name, a['newValue'] if isinstance(a.get('newValue'), list) else [])
        except OSError as err:
            ui.notify(f'Tags not saved: {err}', type='negative')
        row['tags'] = set_tags(name)  # What is on disk, saved or not
        grid.run_grid_method('applyTransaction', {'update': [row]})
        if view['set'] == row['set_id']:
            selected.refresh()

    @ui.refreshable
    def selected():
        row = by_id.get(view['set'])
        if row is None:
            ui.label('Click a set to see its observations. Convert starts from the button on each row.').classes(
                'text-xs text-grey-7'
            )
            return
        d = Path(row['folder'])
        converted = (d / SET_YAML).exists()
        ui.label(f'Calibration {"run" if row.get("n_obs") == 1 else "set"} {row["set_id"]}').classes('eyebrow')
        with ui.row().classes('w-full items-center gap-2'):
            lst = f'LST {row["lst"]:.1f} h' if row.get('lst') is not None else ''
            title = ' · '.join(x for x in ((row.get('date') or '')[:10], lst, row.get('day')) if x)
            ui.label(title).classes('text-h6')
            ui.space()
            if converted:
                ui.button('Open in reports', icon='open_in_new', on_click=lambda: open_in_reports(d)).props(
                    'flat dense no-caps'
                )
            if (convert_dir(d) / 'run.json').exists() or convert_dir(d) in TOOLS.runs:
                ui.button('Convert log', icon='terminal', on_click=lambda: show_tool(convert_dir(d))).props(
                    'flat dense no-caps'
                )
            label = {'convert': 'Convert', 'reconvert': 'Re-convert', 'failed': 'Retry'}.get(row['action'])
            ui.button(
                label or {'missing': 'Not on disk'}.get(row['action']) or row['action'].capitalize(),
                icon='sync',
                on_click=lambda: convert(row),
            ).props('unelevated dense no-caps').set_enabled(bool(label))
        ui.label(str(d) + ('' if converted else '  (not converted)')).classes('text-xs text-grey-7 font-mono')
        # Grid row now, not on the next tick
        tag_select(set_tags(d.name), all_tags, lambda tags: (save_set_tags(d.name, tags), set_tags(d.name))[1],
                   on_change=refresh_rows)
        obs = details.get(row['set_id'], [])
        if obs:
            keys = list(obs[0])
            cols = [{'name': k, 'label': k, 'field': k, 'align': 'left', 'sortable': True} for k in keys]
            fmt = lambda k, v: '' if v is None else str(v)[:19].replace('T', ' ') if k == 'UTC Start' else str(v)
            data = [{k: fmt(k, o[k]) for k in keys} for o in obs]
            search_table(cols, data)

    async def warm_rows():
        """Re-read the converted sets' row state in a worker thread, so refresh_rows() finds it cached."""
        await run.io_bound(warm, calsets.warm_sets, root, [Path(r['folder']) for r in rows])

    report_theme()
    with ui.header().classes('items-center gap-2'):
        brand(TITLE)
        ui.label('Browse sets').classes('text-subtitle1 opacity-80')
        ui.space()
        header_nav(
            'sets/',
            queue_views(
                lambda r: (nav().update(dir=set_of(r.dir).parent, set=set_of(r.dir), show_run=r), ui.navigate.to('../')),
                lambda r: (nav().update(show_tool=r), ui.navigate.to('../jobs/')),
            ),
        )

    with ui.column().classes('w-full gap-3'):
        with ui.row().classes('w-full items-center gap-2'):
            search = (
                ui.input(placeholder='Search all columns for a station, date, Night, FAILED…')
                .props('dense outlined clearable')
                .classes('w-96')
            )
            search.on_value_change(lambda e: grid.run_grid_method('setGridOption', 'quickFilterText', e.value or ''))
            ui.button(
                'Clear filters',
                icon='filter_alt_off',
                on_click=lambda: (search.set_value(''), grid.run_grid_method('setFilterModel', None)),
            ).props('flat dense no-caps')
            ui.button(
                'CSV',
                icon='download',
                on_click=lambda: grid.run_grid_method('exportDataAsCsv', {'fileName': 'calibration_sets.csv'}),
            ).props('flat dense no-caps').tooltip('Download the filtered rows')
            analyse = ui.button('Analyse', icon='science', on_click=analyse_picked).props('unelevated dense no-caps')
            analyse.tooltip('Compare the ticked sets in a new Jupyter notebook (tick converted sets in the first column)')
            analyse.set_enabled(False)
            clear_picked = ui.button(icon='deselect', on_click=lambda: grid.run_grid_method('deselectAll')).props(
                'flat dense'
            ).tooltip('Untick every set')
            clear_picked.set_visibility(False)
            ui.space()
            updated = ui.label(workbook_text()).classes('text-xs text-grey-7')
            with ui.button('Convert options', icon='tune').props('flat dense no-caps'):
                with ui.menu().classes('p-3 w-96'), ui.column().classes('w-full gap-1'):
                    ui.label('mccs-convert-set options').classes('eyebrow')
                    ui.label("Every set's Convert button uses these options.").classes('text-xs text-grey-7')
                    options_form(fields, values)
            resolve = ui.button('Resolve conflicts', icon='merge_type', color='orange-9', on_click=resolve_conflicts).props(
                'unelevated dense no-caps'
            ).tooltip('The last update stopped: acacia holds different values in some cells')
            resolve.set_visibility(False)
            with ui.button('Update database', icon='cloud_sync').props('unelevated dense no-caps'):
                with ui.menu().classes('p-3 w-96') as db_menu, ui.column().classes('w-full gap-1'):
                    ui.label('Update database').classes('eyebrow')
                    ui.label(
                        f'Runs mccs-spider on {STATE["daq_dir"]}, then mccs-analyse, rewriting {db}/latest.parquet '
                        'and calibration_sets.parquet (and .xlsx). The table reloads when it finishes.'
                    ).classes('text-xs text-grey-7')
                    ui.checkbox('Spider new folders').bind_value(spider, 'new')
                    ui.switch('Re-spider every folder (slow)').bind_value(spider, 'all').bind_visibility_from(
                        spider, 'new'
                    ).classes('ml-8')
                    ui.checkbox('Update file availability').bind_value(spider, 'check')
                    ui.label(
                        'Re-checks which observations in latest.parquet are still on the server, for the On disk column.'
                    ).classes('text-xs text-grey-7 ml-8')
                    scan_sw = ui.switch('Rescan test_executions').bind_value(spider, 'scan')
                    scan_sw.set_enabled(Path(STATE['test_executions']).is_dir())
                    ui.label(
                        'Fills intent, notes, Observer and reference from the notebook runs in '
                        f'{STATE["test_executions"]}, which only the MCCS server has.'
                    ).classes('text-xs text-grey-7 ml-8')
                    ui.switch('Sync with acacia (download, merge, upload)').bind_value(spider, 'upload')
                    ui.label(
                        'Downloads acacia\'s copy first and merges it in, so changes made on the other server are kept; '
                        'if the same cell differs you choose which value to keep.'
                    ).classes('text-xs text-grey-7 ml-8')
                    ui.button(
                        'Update now', icon='play_arrow', on_click=lambda: (db_menu.close(), update_db())
                    ).props('unelevated no-caps')
        empty = ui.label(f'There is no {sets()} yet: run Update database to build it.').classes('text-orange-9')
        empty.set_visibility(not sets().exists())
        grid = ui.aggrid(
            {
                'columnDefs': set_columns(),
                'rowData': rows,
                # Loading overlay until reload_if_new() fills the rows; with no sets file there is nothing to load
                'loading': sets().exists(),
                **GRID_OPTIONS,
                'defaultColDef': GRID_OPTIONS['defaultColDef'] | {'filter': 'agTextColumnFilter', 'floatingFilter': True},
                ':getRowId': 'reportUI.setId',
                ':rowClassRules': 'reportUI.failedRow',
                # Sets of several observations: a single sweep converts as a run on the Observation log. An external
                # filter, so Clear filters and reloads keep it
                ':isExternalFilterPresent': '() => true',
                ':doesExternalFilterPass': 'reportUI.setsOnly',
                # Tick boxes on the converted sets, for Analyse; a click on the row only shows the set below
                'rowSelection': {
                    'mode': 'multiRow',
                    'checkboxes': True,
                    'headerCheckbox': True,
                    'selectAll': 'filtered',
                    'enableClickSelection': False,
                    'hideDisabledCheckboxes': True,
                    ':isRowSelectable': 'reportUI.converted',
                },
                'selectionColumnDef': {'pinned': 'left', 'width': 50, 'headerTooltip': 'Tick sets to Analyse'},
                'pagination': True,
                'paginationPageSize': 50,
                'paginationPageSizeSelector': [25, 50, 100, 500],
            },
            auto_size_columns=False,
        ).classes('ui-grid w-full').style('height: 62vh')
        grid.on('cellClicked', on_cell)
        grid.on('cellValueChanged', on_edit)
        grid.on('selectionChanged', on_selection)

        with ui.card().props('flat bordered').classes('w-full'):
            selected()
    ui.timer(1.0, refresh_rows)
    ui.timer(WARM_EVERY, warm_rows)
    ui.timer(5.0, reload_if_new)
    ui.timer(5.0, check_conflicts)
    await ui.context.client.connected()
    await reload_if_new()
    if want in by_id:  # Search for it, and show it below
        search.set_value(str(want))
        view['set'] = want
        selected.refresh()
