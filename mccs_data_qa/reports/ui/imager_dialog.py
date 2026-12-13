"""imager_dialog: the report UI's Imager, an all-sky image of one station of a set that redraws as its options change.

Controls on the left (station, calibration run, frequency, projection, polarisation, display options), the image
on the right. The image is made and drawn by imager.py in a worker thread onto a `ui.pyplot` figure, whose SVG is
then sent to the browser. A change waits RENDER_DELAY s for further changes; one render runs at a time, and when it
ends the latest settings are drawn if they changed meanwhile.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from nicegui import background_tasks, run, ui

from mccs_data_qa.reports.ui import imager

RENDER_DELAY = 0.25  # s to wait for further changes before rendering
NO_CAL = ''
STAGE_TEXT = {
    'load': 'Loading {station}…',
    'compile': 'Imaging {f:.3f} MHz (the first image compiles the imager: allow ~10 s)…',
    'image': 'Imaging {f:.3f} MHz…',
    'draw': 'Drawing…',
}


def _render(plot, set_dir: Path, s: imager.Settings) -> imager.Result:
    """Make and draw the image on the plot's figure, then turn it into the SVG the element sends (worker thread)."""
    result = imager.render(plot.fig, set_dir, s)
    with imager.LOCK, imager.quiet():
        plot._convert_to_html()  # What `with plot:` does on exit, here off the event loop; update() is sent after
    return result


async def imager_dialog(s: Path):
    """Open the Imager on set `s`."""
    with ui.context.client.layout:  # Outlives a rebuild of the Set tab, whose button opened this
        await _imager_dialog(s)


async def _imager_dialog(set_dir: Path):
    uvx = await run.io_bound(imager.stations, set_dir)
    if not uvx:
        ui.notify(f'There are no UVX files in {set_dir.name}', type='warning')
        return
    first = next(iter(uvx))
    freqs = {first: await run.io_bound(imager.frequencies_mhz, uvx[first])}
    cals = {first: await run.io_bound(imager.cal_choices, set_dir, first)}
    state = {'gen': 0, 'busy': False, 'drawn': None, 'result': None}
    f0 = freqs[first]
    f_start = float(f0[imager.nearest_channel(f0, imager.DEFAULT_MHZ)])

    with ui.dialog() as dialog, ui.card().classes('imager-card w-[78rem] max-w-full p-0 gap-0'):
        # --- Title bar ---
        with ui.row().classes('w-full items-center no-wrap px-5 pt-4 pb-2'):
            with ui.column().classes('gap-0 grow'):
                ui.label('Imager').classes('text-h6')
                ui.label(f'{set_dir.name} · all-sky image of one station and channel').classes(
                    'text-xs text-grey-7'
                )
            ui.button(icon='close', on_click=lambda: dialog.submit(None)).props('flat round dense').tooltip('Close')
        ui.separator()

        with ui.row().classes('w-full no-wrap items-stretch gap-0 imager-body'):
            # --- Controls ---
            with ui.column().classes('imager-controls gap-3 p-5'):
                ui.label('Data').classes('eyebrow')
                station = ui.select(list(uvx), label='Station', value=first).props('outlined dense')
                station.classes('w-full')
                cal = ui.select({}, label='Calibration').props('outlined dense').classes('w-full')
                cal_note = ui.label().classes('text-xs text-grey-7 -mt-2')

                ui.label('Frequency').classes('eyebrow mt-2')
                slider = ui.slider(min=float(f0[0]), max=float(max(f0[-1], f0[0] + 1e-3)),
                                   step=imager.channel_step(f0), value=f_start).props('snap')  # fmt: skip
                with ui.row().classes('w-full items-center no-wrap gap-1'):
                    prev = ui.button(icon='chevron_left').props('flat round dense').tooltip('Previous channel')
                    number = ui.number(value=f_start, format='%.3f', suffix='MHz').props('outlined dense')
                    number.classes('grow')
                    nxt = ui.button(icon='chevron_right').props('flat round dense').tooltip('Next channel')
                chan_label = ui.label().classes('text-xs text-grey-7 font-mono')

                ui.label('Image').classes('eyebrow mt-2')
                projection = ui.toggle(imager.PROJECTIONS, value='orth').props('spread no-caps unelevated dense')
                projection.classes('w-full imager-toggle')
                view = ui.toggle({k: v[0] for k, v in imager.VIEWS.items()}, value='I')
                view.props('spread no-caps unelevated dense').classes('w-full imager-toggle')
                view_note = ui.label().classes('text-xs text-grey-7 -mt-2')

                with (
                    ui.expansion('Display', icon='tune').classes('w-full imager-display').props('dense'),
                    ui.column().classes('w-full gap-2 pt-1'),
                ):
                        n_pix = ui.select({n: f'{n} × {n} pixels' for n in imager.N_PIX}, value=256,
                                          label='Resolution').props('outlined dense').classes('w-full')  # fmt: skip
                        n_side = ui.select({n: f'NSIDE {n}' for n in imager.N_SIDE}, value=64,
                                           label='Resolution').props('outlined dense').classes('w-full')  # fmt: skip
                        grid = ui.select(imager.GRIDS, value='icrs', label='Grid').props('outlined dense')
                        grid.classes('w-full')
                        cmap = ui.select(list(imager.CMAPS), value='viridis', label='Colour map')
                        cmap.props('outlined dense').classes('w-full')
                        clip = ui.switch('Clip colour scale (0.5–99.5 %)', value=True)
                        clip.tooltip('Scale each panel from its 0.5th to 99.5th percentile, so the Sun or a bright '
                                     'source does not wash out the rest of the sky')  # fmt: skip
                        srcs = ui.switch('Label bright sources', value=False)

            # --- Image ---
            with (
                ui.column().classes('imager-stage grow p-4 gap-2'),
                ui.element('div').classes('imager-frame w-full'),
            ):
                    with imager.LOCK:  # pyplot's figure list is shared with renders in worker threads
                        plot = ui.pyplot(close=False, figsize=imager.FIGSIZE[('orth', False)])
                    plot.classes('imager-plot')
                    with ui.column().classes('imager-overlay items-center justify-center gap-2') as overlay:
                        ui.spinner(size='lg')
                        stage_label = ui.label().classes('text-sm text-grey-8')
                    with ui.row().classes('imager-error items-center no-wrap gap-2') as error_box:
                        ui.icon('error_outline')
                        error_label = ui.label().classes('text-sm break-all')
                    error_box.set_visibility(False)

        ui.separator()
        # --- Footer ---
        with ui.row().classes('w-full items-center no-wrap px-5 py-3 gap-2'):
            caption = ui.label('').classes('text-xs text-grey-7 grow font-mono')
            download = ui.button('Download PNG', icon='download').props('outline no-caps no-wrap')
            download.set_enabled(False)
            ui.button('Close', on_click=lambda: dialog.submit(None)).props('flat no-caps')

    # --- Behaviour ---

    def freqs_now():
        return freqs[station.value]

    def snap(f: float | None) -> float:
        fs = freqs_now()
        if f is None:
            f = state['drawn'].f_mhz if state['drawn'] else f_start
        return float(fs[imager.nearest_channel(fs, f)])

    def show_channel(f: float):
        fs = freqs_now()
        ch = imager.nearest_channel(fs, f)
        chan_label.set_text(f'ch {ch} · sweep {fs[0]:.1f}–{fs[-1]:.1f} MHz, {len(fs)} channels')
        prev.set_enabled(ch > 0)
        nxt.set_enabled(ch < len(fs) - 1)

    def set_freq(f: float):
        f = snap(f)
        slider.value = f
        number.value = f
        show_channel(f)

    def settings() -> imager.Settings:
        return imager.Settings(
            station=station.value,
            cal_run=cal.value or None,
            f_mhz=snap(number.value),
            projection=projection.value,
            view=view.value,
            n_pix=n_pix.value,
            n_side=n_side.value,
            overlay_srcs=srcs.value,
            grid=grid.value,
            cmap=cmap.value,
            clip=clip.value,
        )

    def show_projection():
        orth = projection.value == 'orth'
        n_pix.set_visibility(orth)
        n_side.set_visibility(not orth)
        grid.set_visibility(orth)

    def show_view():
        view_note.set_text({
            'I': 'Shows one panel: I = XX + YY.',
            'stokes4': 'Four panels: I, Q, U, V.',
            'inst4': 'Shows four panels: XX, Re XY, Im XY, YY (no YX plane).',
        }[view.value])

    def fill_cal(st: str, keep: str | None):
        choices = cals[st]
        usable = [name for name, ok in choices if ok]
        cal.set_options({NO_CAL: 'None (uncalibrated, static flags applied)', **{n: n for n in usable}})
        cal.value = keep if keep in usable else (imager.default_cal(choices) or NO_CAL)
        missing = [name for name, ok in choices if not ok]
        if not choices:
            cal_note.set_text('This set has no calibration runs yet.')
        elif missing:
            cal_note.set_text(f'These runs have no {st}.cal, so they are not listed: {", ".join(missing)}')
        else:
            cal_note.set_text(f'The list holds {len(usable)} calibration run{"s" * (len(usable) != 1)}, newest first.')

    async def on_station():
        st = station.value
        if st not in freqs:
            freqs[st] = await run.io_bound(imager.frequencies_mhz, uvx[st])
            cals[st] = await run.io_bound(imager.cal_choices, set_dir, st)
        fs = freqs[st]
        keep = number.value
        slider.props['min'], slider.props['max'] = float(fs[0]), float(max(fs[-1], fs[0] + 1e-3))
        slider.props['step'] = imager.channel_step(fs)
        fill_cal(st, cal.value)
        set_freq(keep)
        await changed()

    async def changed():
        """Render the current settings once they stop changing for RENDER_DELAY s."""
        state['gen'] += 1
        gen = state['gen']
        await asyncio.sleep(RENDER_DELAY)
        if gen == state['gen'] and not state['busy']:
            await render_latest()

    async def render_latest():
        state['busy'] = True
        try:
            while not dialog.is_deleted:
                s = settings()
                if s == state['drawn']:
                    break
                stage = await run.io_bound(imager.stage, set_dir, s)
                stage_label.set_text(STAGE_TEXT[stage].format(station=s.station, f=s.f_mhz))
                overlay.set_visibility(True)
                try:
                    result = await run.io_bound(_render, plot, set_dir, s)
                except Exception as err:  # noqa: BLE001 - shown in the dialog: a cal that doesn't fit the file, ...
                    state['drawn'] = s  # Not retried until a setting changes
                    if not dialog.is_deleted:
                        error_label.set_text(f'{type(err).__name__}: {err}')
                        error_box.set_visibility(True)
                    continue
                if dialog.is_deleted:
                    break
                plot.update()
                error_box.set_visibility(False)
                state['drawn'], state['result'] = s, result
                caption.set_text(f'{result.caption} · {result.seconds:.1f} s')
                download.set_enabled(True)
        finally:
            state['busy'] = False
            if not dialog.is_deleted:
                overlay.set_visibility(False)

    async def on_slider_release(_):
        set_freq(slider.value)
        await changed()

    async def on_number_commit(_):
        set_freq(number.value)
        await changed()

    async def step(d: int):
        fs = freqs_now()
        ch = min(max(imager.nearest_channel(fs, snap(number.value)) + d, 0), len(fs) - 1)
        set_freq(float(fs[ch]))
        await changed()

    async def on_download():
        r, s = state['result'], state['drawn']
        if r is None:
            return
        data = await run.io_bound(imager.png_bytes, plot.fig)
        ui.download.content(data, imager.png_name(set_dir.name, s, r.f_mhz))

    # The number follows the slider while dragging; the image is made when it is let go
    slider.on_value_change(lambda e: (number.set_value(e.value), show_channel(e.value)))
    slider.on('change', on_slider_release)
    number.on('change', on_number_commit)
    number.on('keydown.enter', on_number_commit)
    prev.on_click(lambda: step(-1))
    nxt.on_click(lambda: step(1))
    station.on_value_change(on_station)
    async def on_projection():
        show_projection()
        await changed()

    async def on_view():
        show_view()
        await changed()

    projection.on_value_change(on_projection)
    view.on_value_change(on_view)
    for w in (cal, n_pix, n_side, grid, cmap, clip, srcs):
        w.on_value_change(changed)
    download.on_click(on_download)

    fill_cal(first, None)
    show_projection()
    show_view()
    set_freq(f_start)
    overlay.set_visibility(False)
    dialog.open()
    task = background_tasks.create(render_latest(), name='imager first render')
    await dialog
    task.cancel()
    dialog.delete()
