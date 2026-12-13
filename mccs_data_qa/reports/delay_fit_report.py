"""delay_fit_report.py: Fit delays to the gain phases of calibration sweeps and generate a report webpage.

Fits a delay and phase offset to each antenna and pol of every `{station}.cal` in each --caldir (a
calibration run folder written by run_stefcal.py or holo_suncal.py), writes the delay-model calibration
as `{station}_delay.cal`, and plots the phase fits, the delay spectra and the delays at the antenna positions of the UVX files in
--datadir. Each caldir gets its own report in `<outdir>/<caldir name>/`; `<outdir>/index.html`
lists every run folder in outdir, or redirects to the only one. delay_compare.py plots the runs against each other.

Usage:
    python -m mccs_data_qa.reports.delay_fit_report --caldir calibration/RUN1 calibration/RUN2 --datadir DIR --eb 'eb-*'
"""

import argparse
import dataclasses
import glob
import inspect
import json
import os
import warnings
from pathlib import Path

import astropy.units as u
import numpy as np
import pylab as plt
from loguru import logger
from mccs_data_qa.reports.report import (
    args_table,
    cal_files,
    cluster_tabs,
    figs,
    guarded_tab,
    input_parser,
    parse_flag_freqs,
    parse_stations,
    read_station,
    station_key,
    subtabs,
    table,
    write_redirect,
    write_report,
)

from ska_ost_low_uv import show_version
from ska_ost_low_uv.io import read_cal, write_cal
from ska_ost_low_uv.postx.calibration.delay_fit import LIGHT_SPEED, delay_cal, fit_delays
from ska_ost_low_uv.postx.calibration.flagging import _resolve_channel_flags

POLS = ('X', 'Y')
# --ref-ant value for the station-mean reference, and the 'ref_ant' label it gives the fit
MEAN_REF = 'mean'
MEAN_REF_LABEL = 'station mean'
_FIT_PARAMS = inspect.signature(fit_delays).parameters
DEFAULT_MIN_COHERENCE = _FIT_PARAMS['min_coherence'].default
DEFAULT_SIGMA_THR = _FIT_PARAMS['sigma_thr'].default
# Columns of `_summary_row()`
SUMMARY_COLS = (
    'Method',
    'Channels fitted',
    'Ref. antenna',
    'Flagged X / Y',
    'Median coherence X / Y',
    'Median resid rms [deg] X / Y',
    'Delay std [ns] X / Y',
    'Median delay err [ps] X / Y',
)


def check_channels(cal, name: str) -> None:
    """Raise ValueError if the cal repeats a frequency, which `fit_delays()` can't fit (zero channel spacing).

    Cal files made by the resume bug fixed in e409006 hold the first channel's frequency in every channel.
    """
    f = cal.gains.frequency.values
    n = np.unique(f).size
    if n < f.size:
        raise ValueError(
            f'{name}: {f.size} channels but only {n} distinct frequencies, so no delay can be fitted. '
            'It was probably made by the old resume bug: calibrate this set again '
            '(run_stefcal --reuse-cal redoes bad cals).'
        )


def _rereference(cal, ref: np.ndarray):
    """Copy of `cal` with the X and Y gains of every antenna multiplied by conj(ref) / |ref|; ref is (N_freq, 2).

    Channels where |ref| = 0 get zero gains, which `fit_delays()` leaves out.
    """
    p_idx = [0, 3] if cal.gains.sizes['polarization'] == 4 else [0, 1]
    g = cal.gains.values.copy()
    mag = np.abs(ref)
    rot = np.where(mag > 0, np.conj(ref) / np.where(mag > 0, mag, 1), 0)
    g[..., p_idx] = g[..., p_idx] * rot[:, None, :]
    return dataclasses.replace(cal, gains=cal.gains.copy(data=g))


def fit_station_delays(cal, channel_flags: np.ndarray | None = None, ref_ant: int | str | None = MEAN_REF, **kwargs):
    """`fit_delays()`, with `ref_ant` also taking 'mean': phases relative to the station mean, not one antenna.

    stefcal leaves each channel with an arbitrary common phase, so a phase reference is needed. With one
    reference antenna, that antenna's own departure from a delay line appears, negated, in the residual of
    every other antenna (the stripes common to all rows of the Residuals plot), and adds its variance to
    every antenna's residual rms. The station-mean reference avoids this:

    1. Divide every antenna by the unit-phasor sum over unflagged antennas, per channel and pol, and fit.
    2. Divide again by the residual phase common to the well-fitted antennas (the phase of their residual
       phasor sum), less its own constant and slope so the delays keep the frame of step 1, and refit.

    Step 2 matters when the delays spread over many turns of phase, where the phase of the plain mean
    isn't a straight line in frequency. Any other value of `ref_ant` calls `fit_delays()` unchanged.

    Args:
        cal (UVXAntennaCal): Multi-channel calibration.
        channel_flags (np.ndarray): Bool (N_freq) channels to leave out. (default: None)
        ref_ant (int, str, or None): 'mean', or as `fit_delays()`. (default: 'mean')
        **kwargs: Other `fit_delays()` options.

    Returns:
        fit (dict): As `fit_delays()`, with 'ref_ant' 'station mean' for the mean reference.
    """
    if not (isinstance(ref_ant, str) and ref_ant.lower() == MEAN_REF):
        return fit_delays(cal, channel_flags, ref_ant=ref_ant, **kwargs)
    p_idx = [0, 3] if cal.gains.sizes['polarization'] == 4 else [0, 1]
    g = cal.gains.values[..., p_idx]
    ok = np.isfinite(g) & (g != 0) & ~cal.flags.antenna.values[None, :, None]
    ref = np.where(ok, g / np.where(ok, np.abs(g), 1), 0).sum(axis=1)  # (N_freq, 2)
    fit = fit_delays(_rereference(cal, ref), channel_flags, ref_ant=None, **kwargs)

    f = cal.gains.frequency.values.astype('float64')
    x = (f - f.mean()) / max(np.ptp(f), 1.0)
    good = ~fit['flags']
    resid = np.where(good[None] & np.isfinite(fit['resid']), np.exp(1j * np.nan_to_num(fit['resid'])), 0).sum(axis=1)
    common = np.angle(resid)  # (N_freq, 2)
    for p in range(2):
        w = (np.abs(resid[:, p]) > 0) & ~fit['channel_flags']
        if w.sum() > 2:
            common[:, p] -= np.polyval(np.polyfit(x[w], common[w, p], 1), x)
    fit = fit_delays(_rereference(cal, ref * np.exp(1j * common)), channel_flags, ref_ant=None, **kwargs)
    fit['ref_ant'] = MEAN_REF_LABEL
    return fit


def pin_phase0(fit: dict, f: np.ndarray, min_coherence: float = DEFAULT_MIN_COHERENCE) -> dict:
    """Refit a `fit_delays()` result with the phase offset pinned to 0, i.e. g(f) = exp(2πi f τ / c).

    With φ0 = 0 the maximum-likelihood delay maximises Re P(τ) rather than |P(τ)|. Re P oscillates
    with period ~c / f, so it is searched finely around the free fit's delay, then refined.

    Args:
        fit (dict): Output of `fit_delays()`, updated in place.
        f (np.ndarray): Frequencies in Hz of the calibration it was fitted to.
        min_coherence (float): Also flag antennas with pinned-fit coherence Re P / N_chan below this.

    Returns:
        fit (dict): The same dict, with 'delay', 'delay_ns', 'phase0' (zeros), 'coherence', 'resid',
            'resid_rms', 'delay_err' and 'flags' from the pinned fit, and 'phase0_pinned' True.
    """
    shape = fit['delay'].shape
    # Rebuild the (reference-antenna divided) unit phasors the free fit saw; NaN resid = not fitted
    w = np.isfinite(fit['resid']).reshape(len(f), -1).astype('float64')
    z = np.exp(1j * np.nan_to_num(_model_phase(f, fit) + fit['resid'])).reshape(len(f), -1) * w
    tau0 = np.nan_to_num(fit['delay'].ravel())
    bw = max(f.max() - f.min(), np.median(np.diff(f)) if len(f) > 1 else 1.0)
    # Search only the free fit's main lobe (±c/BW); a pinned optimum on a sidelobe is missed
    step = LIGHT_SPEED / (8 * f.max())
    offsets = np.arange(-LIGHT_SPEED / bw, LIGHT_SPEED / bw + step, step)
    for _ in range(4):  # Coarse pass, then 3 zooms
        tau = tau0[None] + offsets[:, None]  # (K, M)
        phasor = np.exp(-2j * np.pi * f[None, :, None] * tau[:, None] / LIGHT_SPEED)  # (K, N_f, M)
        re_p = np.einsum('fm,kfm->km', z, phasor).real
        tau0 = tau[np.argmax(re_p, axis=0), np.arange(tau.shape[1])]
        offsets = np.linspace(-step, step, 17)
        step = offsets[1] - offsets[0]

    w_sum = w.sum(axis=0)
    model = np.exp(2j * np.pi * np.outer(f, tau0) / LIGHT_SPEED)
    with np.errstate(divide='ignore', invalid='ignore'):
        coherence = (z * np.conj(model)).sum(axis=0).real / w_sum
        resid = np.where(w > 0, np.angle(z * np.conj(model)), np.nan)
        resid_rms = np.sqrt(np.nansum(resid**2, axis=0) / w_sum)
        # Cramer-Rao bound for the slope of a line through the origin
        delay_err = LIGHT_SPEED * resid_rms / (2 * np.pi * np.sqrt((w * f[:, None] ** 2).sum(axis=0)))
    fit |= {
        'delay': tau0.reshape(shape),
        'delay_ns': tau0.reshape(shape) / LIGHT_SPEED * 1e9,
        'phase0': np.zeros(shape),
        'coherence': coherence.reshape(shape),
        'resid': resid.reshape(len(f), *shape),
        'resid_rms': resid_rms.reshape(shape),
        'delay_err': delay_err.reshape(shape),
        'flags': fit['flags'] | ~(coherence.reshape(shape) >= min_coherence),
        'phase0_pinned': True,
    }
    return fit


def run_delay_fits(
    cal_files: list[str],
    outdir: str | Path,
    flag_freqs: list | None = None,
    ref_ant: int | str | None = MEAN_REF,
    min_coherence: float = DEFAULT_MIN_COHERENCE,
    sigma_thr: float = DEFAULT_SIGMA_THR,
    zero_phase0: bool = False,
) -> dict:
    """Fit delays to each calibration file and write the model as `{outdir}/{name}_delay.cal`.

    Args:
        cal_files (list): Multi-channel calibration files.
        outdir (str | Path): Output directory.
        flag_freqs (list): (start, stop) Quantity frequency ranges to leave out of the fits.
        ref_ant (int, str, or None): 'mean' (station-mean phase) or a reference antenna, see `fit_station_delays()`.
        min_coherence (float): Flag antennas with fit coherence below this.
        sigma_thr (float): Antenna and channel outlier threshold.
        zero_phase0 (bool): Pin the phase offset to 0 at 0 Hz, see `pin_phase0()`. (default: False)

    Returns:
        results (dict): Per file stem, a dict with the input 'file', its 'cal' and its 'method', the
            `fit_delays()` output 'fit', and the 'delay_cal' path.
    """
    results = {}
    for fn in cal_files:
        name = Path(fn).stem
        cal = read_cal(fn)
        check_channels(cal, fn)
        flags = _resolve_channel_flags(cal.gains.frequency.values * u.Hz, flag_freqs)
        fit = fit_station_delays(cal, flags, ref_ant=ref_ant, min_coherence=min_coherence, sigma_thr=sigma_thr)
        if zero_phase0:
            fit = pin_phase0(fit, cal.gains.frequency.values.astype('float64'), min_coherence)
        path = Path(outdir) / f'{name}_delay.cal'
        write_cal(delay_cal(cal, fit), str(path))
        results[name] = {'file': fn, 'cal': cal, 'method': cal.method, 'fit': fit, 'delay_cal': str(path)}
    return results


def antenna_positions(uvx_files: list[str]) -> dict:
    """ENU antenna positions per station name, as {name: {antenna identifier: (e, n, u)}}."""
    pos = {}
    for fn in uvx_files:
        uvx = read_station(fn)
        ids = uvx.antennas.attrs['identifier'].values.astype(str)
        pos[uvx.name] = dict(zip(ids, uvx.antennas.enu.values, strict=True))
    return pos


def _wrap_deg(phs: np.ndarray) -> np.ndarray:
    """Phase in rad wrapped to [-180, 180) deg."""
    return np.rad2deg(np.angle(np.exp(1j * phs)))


def _model_phase(f: np.ndarray, fit: dict) -> np.ndarray:
    """Model phase (N_freq, N_ant, 2) in rad."""
    return 2 * np.pi * f[:, None, None] * fit['delay'][None] / LIGHT_SPEED + fit['phase0'][None]


def _plot_phase_fits(name: str, res: dict, p_idx: int, plotdir: Path) -> str:
    """Grid of measured phase against frequency per antenna, with the delay model. Flagged antennas shaded."""
    fit, cal = res['fit'], res['cal']
    f = cal.gains.frequency.values
    model = _model_phase(f, fit)[..., p_idx]
    data = _wrap_deg(model + fit['resid'][..., p_idx])
    model = _wrap_deg(model)
    # Break the model line where it wraps
    model[1:][np.abs(np.diff(model, axis=0)) > 180] = np.nan
    ants = cal.gains.antenna.values
    n = int(np.ceil(np.sqrt(len(ants))))

    fig, axes = plt.subplots(n, n, figsize=(n * 1.25, n), sharex=True, sharey=True)
    for i, ax in enumerate(np.ravel(axes)):
        ax.set_xticks([])
        ax.set_yticks([])
        if i >= len(ants):
            ax.axis('off')
            continue
        ax.plot(f / 1e6, data[:, i], '.', ms=1, color='#333333')
        if fit['flags'][i, p_idx]:
            ax.set_facecolor('#f6d5d5')
        else:
            ax.plot(f / 1e6, model[:, i], color='#cc0000', lw=0.6)
        ax.set_title(f'{ants[i]} {fit["delay_ns"][i, p_idx]:.1f} ns', fontsize=6, pad=2)
    ax.set_ylim(-180, 180)
    ref = f', relative to {fit["ref_ant"]}' if fit['ref_ant'] else ''
    fig.suptitle(
        f'{name} {POLS[p_idx]}: phase vs frequency ({f.min() / 1e6:.0f}-{f.max() / 1e6:.0f} MHz){ref}', y=0.995
    )
    fig.tight_layout(pad=0.3, h_pad=0.3, w_pad=0.1)
    stem = f'{name}_phase_{POLS[p_idx]}'
    fig.savefig(plotdir / f'{stem}.png')
    plt.close(fig)
    return stem


def _plot_delay_spectra(name: str, res: dict, plotdir: Path) -> str:
    """Normalized delay spectrum |P(tau)| per antenna, X and Y."""
    fit = res['fit']
    tau_ns = fit['taus'] / LIGHT_SPEED * 1e9
    good = fit['delay_ns'][~fit['flags']]
    lim = min(np.abs(tau_ns).max(), 1.5 * np.abs(good).max() + 20) if good.size else np.abs(tau_ns).max()
    fig, axes = plt.subplots(1, 2, figsize=(12, 6), sharey=True)
    for p_idx, ax in enumerate(axes):
        im = ax.imshow(
            fit['power'][:, :, p_idx].T,
            aspect='auto',
            interpolation='nearest',
            extent=(tau_ns[0], tau_ns[-1], fit['power'].shape[1] - 0.5, -0.5),
            vmin=0,
            vmax=1,
        )
        ax.set_xlim(-lim, lim)
        ax.set_xlabel('Delay [ns]')
        ax.set_title(f'{name} {POLS[p_idx]}')
    axes[0].set_ylabel('Antenna index')
    fig.colorbar(im, ax=axes, label='Coherence |P(τ)| / N_chan')
    stem = f'{name}_delay_spectra'
    fig.savefig(plotdir / f'{stem}.png')
    plt.close(fig)
    return stem


def _plot_residuals(name: str, res: dict, plotdir: Path) -> str:
    """Residual phase (data - fit) per antenna and frequency, with its median over unflagged antennas."""
    fit = res['fit']
    f_mhz = res['cal'].gains.frequency.values / 1e6
    resid = np.rad2deg(np.where(fit['flags'][None], np.nan, fit['resid']))
    rms = np.rad2deg(fit['resid_rms'][~fit['flags']])
    lim = max(10, 3 * np.median(rms)) if rms.size else 45
    df = np.median(np.diff(f_mhz)) if len(f_mhz) > 1 else 1

    # The colorbar gets its own gridspec column, so the image and line panels share x extents
    fig = plt.figure(figsize=(12.5, 8))
    gs = fig.add_gridspec(2, 3, height_ratios=(3, 1), width_ratios=(1, 1, 0.04), wspace=0.15)
    axes = np.empty((2, 2), dtype=object)
    axes[0, 0] = fig.add_subplot(gs[0, 0])
    for r, c in ((0, 1), (1, 0), (1, 1)):
        axes[r, c] = fig.add_subplot(gs[r, c], sharex=axes[0, 0], sharey=axes[r, 0] if c else None)
    for p_idx in range(2):
        ax_img, ax_med = axes[:, p_idx]
        im = ax_img.imshow(
            resid[..., p_idx].T,
            aspect='auto',
            interpolation='nearest',
            cmap='RdBu_r',
            vmin=-lim,
            vmax=lim,
            extent=(f_mhz[0] - df / 2, f_mhz[-1] + df / 2, resid.shape[1] - 0.5, -0.5),
        )
        ax_img.set_title(f'{name} {POLS[p_idx]}')
        with np.errstate(invalid='ignore'), warnings.catch_warnings():
            warnings.filterwarnings('ignore', 'All-NaN slice')
            lo, med, hi = np.nanpercentile(resid[..., p_idx], (16, 50, 84), axis=1)
        ax_med.fill_between(f_mhz, lo, hi, color='#999999', alpha=0.4, lw=0, label='16-84%')
        ax_med.plot(f_mhz, med, color='#333333', lw=0.8, label='median')
        ax_med.axhline(0, color='#cc0000', lw=0.5)
        ax_med.set_ylim(-lim, lim)
        ax_med.set_xlabel('Frequency [MHz]')
    axes[0, 0].set_ylabel('Antenna index')
    axes[1, 0].set_ylabel('Residual [deg]')
    axes[1, 1].legend(loc='upper right', fontsize='small')
    for ax in axes.flat:
        ax.label_outer()
    fig.colorbar(im, cax=fig.add_subplot(gs[0, 2]), label='Residual phase [deg]')
    stem = f'{name}_residuals'
    fig.savefig(plotdir / f'{stem}.png')
    plt.close(fig)
    return stem


def _residual_caption(name: str, ref_ant: str | None) -> str:
    """Caption of the Residuals plot: what structure common to every antenna means for this reference."""
    cap = f'{name}: residual phase (data − fit). Flagged antennas and channels are blank.'
    if ref_ant == MEAN_REF_LABEL:
        return cap + ' Phases are relative to the station mean, so a phase common to every antenna is removed.'
    if ref_ant:
        return cap + f' Structure common to every antenna is the reference antenna ({ref_ant}), negated.'
    return cap


def _plot_delays(name: str, res: dict, positions: dict | None, plotdir: Path) -> str:
    """Delays at the antenna positions if known, otherwise against antenna index."""
    fit, cal = res['fit'], res['cal']
    ants = cal.gains.antenna.values.astype(str)
    enu = None
    if positions and cal.telescope in positions and all(a in positions[cal.telescope] for a in ants):
        enu = np.array([positions[cal.telescope][a] for a in ants])
    elif positions:
        logger.warning(f'{name}: there are no UVX antenna positions for station {cal.telescope}, so the plot is '
                       'against antenna index')

    good = ~fit['flags']
    vals = fit['delay_ns'][good]
    vlim = np.percentile(np.abs(vals), 98) if vals.size else 1
    fig, axes = plt.subplots(1, 2, figsize=(12, 5.5), sharex=True, sharey=True)
    for p_idx, ax in enumerate(axes):
        ok = good[:, p_idx]
        if enu is not None:
            ax.scatter(*enu[~ok, :2].T, marker='x', color='#999999', s=15, label='flagged')
            sc = ax.scatter(
                *enu[ok, :2].T, c=fit['delay_ns'][ok, p_idx], cmap='RdBu_r', vmin=-vlim, vmax=vlim, s=30
            )
            ax.set_aspect('equal')
            ax.set_xlabel('E [m]')
            axes[0].set_ylabel('N [m]')
        else:
            idx = np.arange(len(ants))
            sc = ax.scatter(
                idx[ok],
                fit['delay_ns'][ok, p_idx],
                c=fit['delay_ns'][ok, p_idx],
                cmap='RdBu_r',
                vmin=-vlim,
                vmax=vlim,
                s=10,
            )
            ax.scatter(
                idx[~ok], fit['delay_ns'][~ok, p_idx], marker='x', color='#999999', s=15, label='flagged'
            )
            ax.set_xlabel('Antenna index')
            axes[0].set_ylabel('Delay [ns]')
        ax.set_title(f'{name} {POLS[p_idx]}')
        ax.legend(loc='upper right', fontsize='small')
    fig.colorbar(sc, ax=axes, label='Delay [ns]')
    stem = f'{name}_delays'
    fig.savefig(plotdir / f'{stem}.png')
    plt.close(fig)
    return stem


def _summary_row(name: str, res: dict) -> tuple:
    fit = res['fit']
    good = ~fit['flags']
    n_ch = len(fit['channel_flags'])

    def per_pol(fn, fmt):
        return ' / '.join(fmt.format(fn(p)) if good[:, p].any() else '&ndash;' for p in range(2))

    return (
        name,
        res['method'],
        f'{n_ch - fit["channel_flags"].sum()} / {n_ch}',
        fit['ref_ant'] or '&ndash;',
        f'{fit["flags"][:, 0].sum()} / {fit["flags"][:, 1].sum()}',
        per_pol(lambda p: np.median(fit['coherence'][good[:, p], p]), '{:.3f}'),
        per_pol(lambda p: np.rad2deg(np.median(fit['resid_rms'][good[:, p], p])), '{:.1f}'),
        per_pol(lambda p: np.std(fit['delay_ns'][good[:, p], p]), '{:.2f}'),
        per_pol(lambda p: np.median(fit['delay_err'][good[:, p], p]) / LIGHT_SPEED * 1e12, '{:.0f}'),
    )


def _antenna_table(res: dict) -> str:
    fit = res['fit']
    err_ns = fit['delay_err'] / LIGHT_SPEED * 1e9
    rows = []
    for i, ant in enumerate(res['cal'].gains.antenna.values):
        cols = []
        for p in range(2):
            cols += [
                f'{fit["delay_ns"][i, p]:.3f} &plusmn; {err_ns[i, p]:.3f}',
                f'{np.rad2deg(fit["phase0"][i, p]):.1f}',
                f'{fit["coherence"][i, p]:.3f}',
                f'{np.rad2deg(fit["resid_rms"][i, p]):.1f}',
                'flagged' if fit['flags'][i, p] else '',
            ]
        rows.append((ant, *cols))
    header = ['Antenna'] + [
        f'{p} {h}' for p in POLS for h in ('delay [ns]', 'φ0 [deg]', 'coherence', 'resid rms [deg]', 'flag')
    ]
    return table(header, rows)


def delay_fit_report(
    results: dict,
    outdir: str | Path,
    positions: dict | None = None,
    extra_tabs: list | None = None,
    title: str = 'Delay fit report',
    cli_args: dict | None = None,
    info: list | None = None,
) -> Path:
    """Plot the delay fits from `run_delay_fits()` and render the report page.

    Args:
        results (dict): Output of `run_delay_fits()`.
        outdir (str | Path): Output directory; plots go in `plots/`.
        positions (dict): Antenna positions from `antenna_positions()`, keyed by station name. (default: None)
        extra_tabs (list): (id, label, html) tabs inserted after the delay tabs. (default: None)
        title (str): Page title.
        cli_args (dict): Command-line arguments for the Settings tab. (default: None)
        info (list): (label, value) rows shown before the delay fit's own, e.g. 'UTC start'. (default: None)

    Returns:
        index_fn (Path): The generated index.html.
    """
    outdir = Path(outdir)
    plotdir = outdir / 'plots'
    plotdir.mkdir(parents=True, exist_ok=True)

    summary = table(['Calibration', *SUMMARY_COLS], [_summary_row(name, res) for name, res in results.items()])

    cal_links = cal_files(
        [r['delay_cal'] for r in results.values()], outdir, [f'(from {r["file"]})' for r in results.values()]
    )
    ant_tables = ''.join(
        f'<details><summary>{name}</summary>{_antenna_table(res)}</details>' for name, res in results.items()
    )

    f_all = np.concatenate([r['cal'].gains.frequency.values for r in results.values()]) / 1e6
    fits = [r['fit'] for r in results.values()]
    info = [
        *(info or []),
        ('Calibrations', f'{len(results)}: {", ".join(results)}'),
        ('Frequency', f'{f_all.min():.1f}&ndash;{f_all.max():.1f} MHz'),
        (
            'Antennas flagged X / Y',
            ' / '.join(str(sum(ft['flags'][:, p].sum() for ft in fits)) for p in range(2)),
        ),
        (
            'Model',
            'g(f) = exp(i 2π f τ / c), φ0 pinned to 0'
            if all(ft.get('phase0_pinned') for ft in fits)
            else 'g(f) = exp(i (2π f τ / c + φ0))',
        ),
    ]
    tabs = [
        (
            'summary',
            'Summary',
            f'<div class="card"><h2>Delay fits</h2>{summary}'
            f'<h2>Delay-model calibration files</h2>{cal_links}</div>',
        ),
        # Plot tabs are guarded: a plot that fails shows its error, the rest of the report still renders
        guarded_tab(
            'phase',
            'Phase fits',
            lambda: figs(
                [_plot_phase_fits(n, r, p, plotdir) for n, r in results.items() for p in range(2)],
                captions=[
                    f'{n} {POLS[p]}: the measured phase is in black and the delay model in red.'
                    for n in results
                    for p in range(2)
                ],
            ),
        ),
        guarded_tab(
            'residuals',
            'Residuals',
            lambda: figs(
                [_plot_residuals(n, r, plotdir) for n, r in results.items()],
                captions=[
                    _residual_caption(n, results[n]['fit']['ref_ant'])
                    for n in results
                ],
            ),
        ),
        guarded_tab(
            'spectra',
            'Delay spectra',
            lambda: figs(
                [_plot_delay_spectra(n, r, plotdir) for n, r in results.items()],
                captions=[f'{n}: the plot shows the delay spectrum of each antenna.' for n in results],
            ),
        ),
        guarded_tab(
            'delays',
            'Delays',
            lambda: figs(
                [_plot_delays(n, r, positions, plotdir) for n, r in results.items()],
                captions=[f'{n}: fitted delays' for n in results],
            )
            + f'<div class="card"><h2>Per-antenna fits</h2>{ant_tables}</div>',
        ),
        *(extra_tabs or []),
    ]
    if cli_args:
        settings = args_table(cli_args)
        tabs.append(('settings', 'Settings', f'<div class="card"><h2>Runtime arguments</h2>{settings}</div>'))

    index_fn = outdir / 'index.html'
    write_report(index_fn, title, info, tabs, show_version())
    return index_fn


def _plot_delay_comparison(
    ref: str, run: str, ref_results: dict, run_results: dict, plotdir: Path
) -> str | None:
    """Grid of one run's fitted delays against the reference run's, per station, X and Y.

    Returns None, with no plot, if the runs have no station in common.
    """
    names = [n for n in ref_results if n in run_results]
    if not names:
        return None
    n = int(np.ceil(np.sqrt(len(names))))
    fig, axes = plt.subplots(n, n, figsize=(n * 3, n * 3), squeeze=False)
    for ax in axes.flat[len(names) :]:
        ax.axis('off')
    for ax, name in zip(axes.flat[: len(names)], names, strict=True):
        a, b = ref_results[name]['fit'], run_results[name]['fit']
        for p_idx in range(2):
            ok = ~(a['flags'][:, p_idx] | b['flags'][:, p_idx])
            x, y = a['delay_ns'][ok, p_idx], b['delay_ns'][ok, p_idx]
            ax.plot(x, y, '.', ms=3, color=f'C{p_idx}', label=f'{POLS[p_idx]}: rms diff {np.std(y - x):.2f} ns')
        ax.axline((0, 0), slope=1, color='#999999', lw=0.5)
        ax.set_title(name, fontsize='small')
        ax.set_xlabel(f'{ref} [ns]', fontsize='x-small')
        ax.set_ylabel(f'{run} [ns]', fontsize='x-small')
        ax.legend(loc='upper left', fontsize='xx-small')
    fig.tight_layout()
    stem = f'delays_{run}_vs_{ref}'
    fig.savefig(plotdir / f'{stem}.png')
    plt.close(fig)
    return stem


def load_delay_fits(rundir: Path) -> dict:
    """The delay fits of a run folder, from its `{station}_delay.cal` files.

    Returns:
        results (dict): Per station, a dict with the fit 'method' and the `fit_delays()` output 'fit'.
    """
    results = {}
    for path in sorted(rundir.glob('*_delay.cal'), key=lambda p: station_key(p.name)):
        dcal = read_cal(str(path))
        fit = dict(dcal.provenance['delay_fit'])
        if 'flags' not in fit:  # Written before the per-pol flags were stored
            fit['flags'] = np.repeat(dcal.flags.antenna.values[:, None], 2, axis=1)
        fit['ref_ant'] = fit.get('ref_ant') or None
        results[path.stem.removesuffix('_delay')] = {'method': fit.get('cal_method', ''), 'fit': fit}
    return results


def _plot_station_runs(name: str, fits: dict, plotdir: Path) -> str:
    """Delay, residual rms and coherence of each antenna of one station, one line per calibration run.

    Delays are relative to each run's reference antenna, so each run's median delay is removed.
    """
    fig, axes = plt.subplots(3, 2, figsize=(11, 8), sharex=True, squeeze=False)
    for i, (run, fit) in enumerate(fits.items()):
        for p_idx in range(2):
            y = {
                'delay': fit['delay_ns'][:, p_idx],
                'resid': np.rad2deg(fit['resid_rms'][:, p_idx]),
                'coherence': fit['coherence'][:, p_idx],
            }
            # The reference antenna is zero residual and unit coherence by construction
            bad = fit['flags'][:, p_idx] | (fit['resid_rms'][:, p_idx] == 0)
            if (~bad).any():
                y['delay'] = y['delay'] - np.median(y['delay'][~bad])
            for ax, v in zip(axes[:, p_idx], y.values(), strict=True):
                ax.plot(np.where(bad, np.nan, v), '.-', ms=3, lw=0.6, color=f'C{i}', label=run)
    labels = ('Delay - median [ns]', 'Residual rms [deg]', 'Coherence')
    for p_idx in range(2):
        axes[0, p_idx].set_title(f'{name} {POLS[p_idx]}')
        axes[-1, p_idx].set_xlabel('Antenna index')
        for ax, label in zip(axes[:, p_idx], labels, strict=True):
            ax.set_ylabel(label)
            ax.grid(alpha=0.3)
    axes[0, 0].legend(loc='upper right', fontsize='x-small')
    fig.tight_layout()
    stem = f'{name}_runs'
    fig.savefig(plotdir / f'{stem}.png')
    plt.close(fig)
    return stem


COMPARED = 'compared.json'  # In a comparison's folder: {'runs': names of the calibration runs it compares}


def delay_fit_summary(
    fitdir: str | Path, outdir: str | Path | None = None, compare: bool = False, runs: list[str] | None = None
) -> Path | None:
    """Write `outdir/index.html` listing the delay fits in fitdir's run folders, or redirecting to the only one.

    Args:
        fitdir (str | Path): Folder holding a folder of `{station}_delay.cal` per calibration run.
        outdir (str | Path): Where the page goes. (default: fitdir)
        compare (bool): Also plot the runs against each other, by station and per pair of runs; slow for many runs.
            Writes the names of the runs compared to `outdir/compared.json`.
        runs (list): Names of the run folders to list, in this order. (default: every run folder with a fit)

    Returns:
        index_fn (Path): The page, or None (and no page) if there are no runs.
    """
    fitdir = Path(fitdir)
    outdir = Path(outdir or fitdir)
    outdir.mkdir(parents=True, exist_ok=True)
    index_fn = outdir / 'index.html'
    run_dirs = [fitdir / r for r in runs] if runs is not None else sorted(fitdir.glob('*/'))
    run_dirs = [d for d in run_dirs if any(d.glob('*_delay.cal'))]

    def link(run: str) -> str:
        return Path(os.path.relpath(fitdir / run / 'index.html', outdir)).as_posix()

    compared_fn = outdir / COMPARED
    compared_fn.unlink(missing_ok=True)  # Rewritten below for a comparison of two or more runs
    if len(run_dirs) <= 1:
        if run_dirs:
            write_redirect(index_fn, link(run_dirs[0].name))
        else:
            index_fn.unlink(missing_ok=True)
        return index_fn if run_dirs else None
    runs = {d.name: load_delay_fits(d) for d in run_dirs}

    plotdir = outdir / 'plots'
    stations = sorted({s for results in runs.values() for s in results}, key=station_key)
    rows = [
        (s, f'<a href="{link(run)}">{run}</a>', *_summary_row(s, results[s])[1:])
        for s in stations
        for run, results in runs.items()
        if s in results
    ]
    summary = table(['Station', 'Calibration run', *SUMMARY_COLS], rows)

    def by_station():
        return cluster_tabs(
            'stations',
            {
                s: [
                    (
                        _plot_station_runs(s, {run: r[s]['fit'] for run, r in runs.items() if s in r}, plotdir),
                        f"{s}: the plots show the fitted delay (each run's median removed), residual rms and "
                        "coherence per antenna; "
                        'flagged and reference antennas are left out.',
                    )
                ]
                for s in stations
            },
        )

    def pairs():
        # A sub-tab per reference run, with every other run against it
        tabs = []
        for i, ref in enumerate(runs):
            stems = {
                run: _plot_delay_comparison(ref, run, runs[ref], runs[run], plotdir) for run in runs if run != ref
            }
            stems = {run: stem for run, stem in stems.items() if stem}
            captions = [
                f'{run} against {ref}: the points are the fitted delays of antennas unflagged in both. A '
                'constant offset comes '
                'from a different reference antenna.'
                for run in stems
            ]
            tabs.append((f'compare-{i}', ref, figs(list(stems.values()), captions=captions)))
        return subtabs(tabs)

    info = [
        ('Calibration runs', f'{len(runs)}: {", ".join(runs)}'),
        ('Stations', len(stations)),
    ]
    tabs = [('summary', 'Summary', f'<div class="card"><h2>Delay fits per station and run</h2>{summary}</div>')]
    if compare:
        plotdir.mkdir(exist_ok=True)
        for png in plotdir.glob('*.png'):  # Left by a comparison of other runs
            png.unlink()
        tabs += [guarded_tab('stations', 'By station', by_station), guarded_tab('compare', 'Delay comparison', pairs)]
    write_report(index_fn, 'Delay fit comparison' if compare else 'Delay fits', info, tabs, show_version())
    if compare:
        # Which runs this page compares, so a batch can tell which sets have calibration runs it lacks
        compared_fn.write_text(json.dumps({'runs': list(runs)}, indent=1))
    return index_fn


def parse_ref_ant(s: str) -> int | str | None:
    """'none' -> None, an integer -> antenna index, anything else -> antenna name, 'auto' or 'mean'."""
    if s.lower() == 'none':
        return None
    return int(s) if s.lstrip('-').isdigit() else s


def add_fit_args(p: argparse.ArgumentParser):
    """Add the delay fit options to a parser."""
    g = p.add_argument_group('delay fit')
    g.add_argument(
        '--ref-ant',
        default=MEAN_REF,
        help="Phase reference to fit against: 'mean' (station-mean phase, default), an antenna index or name, "
             "'auto' (the antenna "
        "valid in most channels) or 'none'",
    )
    g.add_argument(
        '--min-coherence',
        type=float,
        default=DEFAULT_MIN_COHERENCE,
        help='Flag antennas with fit coherence below this (1 = perfectly linear phase)',
    )
    g.add_argument(
        '--sigma-thr', type=float, default=DEFAULT_SIGMA_THR, help='Threshold above which antennas and channels '
                                                                   'count as outliers'
    )
    g.add_argument(
        '--zero-phase0',
        action='store_true',
        help='Pin the phase fits to have no offset (phase 0 at 0 MHz), fitting only a delay',
    )
    g.add_argument(
        '--flag-freqs',
        type=str,
        default='',
        help="Comma-separated MHz ranges to leave out, e.g. '87.5-108,137-138'",
    )


def fit_cal_runs(
    caldirs: list[str | Path],
    outdir: str | Path,
    datadir: str | Path | None,
    eb: str,
    args: argparse.Namespace,
    flag_freqs: list | None = None,
    stations: str = 'all',
) -> list[Path]:
    """Fit delays to the `{station}.cal` files of each calibration run folder, with its report page.

    Args:
        caldirs (list): Calibration run folders; each run is fitted into `outdir/<its name>/`.
        outdir (str | Path): Delay fit folder.
        datadir (str | Path): Folder of UVX station files, for the antenna positions in the report; None for none.
        eb (str): Glob pattern for the station files in datadir.
        args (argparse.Namespace): The add_fit_args() options; all of them are shown in each report's Settings tab.
        flag_freqs (list): MHz ranges to leave out, from parse_flag_freqs().
        stations (str): Stations to fit, as --stations.

    Returns:
        index_fns (list): Each run's report page.

    Raises:
        ValueError: if a run folder has no .cal files of the stations.
    """
    sel = parse_stations(stations)
    files = {}
    for d in caldirs:
        found = sorted(glob.glob(os.path.join(glob.escape(str(d)), '*.cal')), key=station_key)
        found = [f for f in found if sel is None or Path(f).stem in sel]
        if not found:
            raise ValueError(f'There are no .cal files in {d}; run run_stefcal.py first')
        files[Path(d).name] = found
    uvx = sorted(glob.glob(os.path.join(glob.escape(str(datadir)), f'{eb}.uvx'))) if datadir else []
    positions = antenna_positions(uvx)

    index_fns = []
    for run, run_files in files.items():
        rundir = Path(outdir) / run
        rundir.mkdir(parents=True, exist_ok=True)
        results = run_delay_fits(
            run_files,
            rundir,
            flag_freqs,
            parse_ref_ant(args.ref_ant),
            args.min_coherence,
            args.sigma_thr,
            args.zero_phase0,
        )
        index_fn = delay_fit_report(
            results, rundir, positions=positions, title=f'Delay fit report: {run}', cli_args=vars(args)
        )
        print(f'Wrote {index_fn}')
        index_fns.append(index_fn)
    return index_fns


def build_parser() -> argparse.ArgumentParser:
    """Command-line argument parser."""
    p = input_parser(__doc__, outdir='delay_fit', static_flags=False)
    io = p.add_argument_group('input and output')
    io.add_argument('--caldir', required=True, nargs='+', help='Calibration run folders that hold the {station}.cal files')
    add_fit_args(p)
    return p


def main():
    """CLI entry point: fit delays to the calibration files and generate the report."""
    p = build_parser()
    args = p.parse_args()
    flag_freqs = parse_flag_freqs(p, args.flag_freqs)
    if len({Path(d).name for d in args.caldir}) < len(args.caldir):
        p.error(f'Each --caldir needs a different folder name: {args.caldir}')
    try:
        fit_cal_runs(args.caldir, args.outdir, args.datadir, args.eb, args, flag_freqs, args.stations)
    except ValueError as e:
        p.error(str(e))
    # Lists every run fitted into outdir, including those from earlier runs of this script
    print(f'Wrote {delay_fit_summary(args.outdir)}')


if __name__ == '__main__':
    main()
