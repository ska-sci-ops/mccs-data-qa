"""holo_suncal.py: Calibrate station frequency sweeps on the Sun by self-holography, then fit delays.

Runs JishnuCal self-holography (Thekkeppattu et al. 2024) on every channel of each UVX sweep, with the
Sun as the calibrator. This is a calibration run like those of run_stefcal.py: `{station}.cal` goes in
`<outdir>/sun-holography/`, and `<outdir>/index.html` compares it with the other runs there. Delays are
then fitted to the gain phases (see delay_fit_report.py), written to the run's `delay/` folder, and the
report adds aperture illumination images and far-field beam cuts at --freq-mhz, before calibration,
with the holography cal, and with the delay-model cal, grouped by station cluster (S8, S9, S10).
With --eep, each antenna's embedded element response toward the Sun is divided out of the gains, and the run
goes in `<outdir>/sun-holography_<eep>/`.

Usage:
    python -m mccs_data_qa.reports.holo_suncal --datadir DIR --eb 'eb-t0001-20260505-0000*' --outdir calibration
"""

import argparse
import os
from pathlib import Path

import numpy as np
import pylab as plt
from mccs_data_qa.reports.delay_fit_report import (
    add_fit_args,
    antenna_positions,
    delay_fit_report,
    parse_ref_ant,
    run_delay_fits,
)
from loguru import logger
from mccs_data_qa.reports.report import (
    BEAMS,
    calibrate_sweep,
    channel_at,
    cluster_tabs,
    find_station_files,
    guarded,
    holo_run,
    input_parser,
    obs_start,
    parse_flag_freqs,
    read_station,
)
from mccs_data_qa.reports.resources import WORKER_RAM_GIB, limit_workers
from mccs_data_qa.reports.run_stefcal import write_summary

from ska_ost_low_uv.io import read_cal, write_cal
from ska_ost_low_uv.parallelize import run_in_parallel, task
from ska_ost_low_uv.postx import ApertureArray

DEFAULT_FREQ_MHZ = 160.0  # MHz; clear of the 240-270 MHz milsat band
MIN_SUN_ALT = 20  # deg; below this the Sun no longer dominates the diffuse sky in every channel
PHASE_RANGES = (5, 10, 15, 30, 45, 90, 180)  # deg; aperture phase colour scales to choose from
# m; JishnuCal baseline cut against the diffuse sky. Longer cuts bias the gain amplitudes, as central antennas
# lose more partners in the reference beam than edge ones (~20% rms at 15 m on S8-1)
HOLO_MIN_BASELINE = 6


def aperture_phase_range(holo_dict: dict, pct: float = 95) -> tuple[float, float]:
    """A symmetric phase colour scale, in degrees, for the aperture images of `plot_aperture_xy()`.

    The library draws phase on +-180 deg, which leaves a well-calibrated aperture one flat colour. This picks
    the smallest of PHASE_RANGES that holds the given percentile of |phase| over the pixels the plot shows
    unmasked (the central 1 / oversample_factor of the image, within 20 dB of each pol's peak), using X and
    Y together so that the two pols share a scale. A percentile rather than the maximum lets a few bad
    antennas saturate, and so stand out, instead of widening the scale for every other antenna.

    Args:
        holo_dict (dict): Output of `run_selfholo()`, with 'aperture_img' and 'oversample_factor'.
        pct (float): Percentile of |phase| the scale must hold.

    Returns:
        phs_range (tuple): (-s, s) in degrees; (-180, 180) if no pixel is unmasked.
    """
    img = holo_dict['aperture_img'][..., (0, 3)]
    c, half = img.shape[0] // 2, img.shape[0] // (2 * holo_dict['oversample_factor'])
    img = img[c - half : c + half + 1, c - half : c + half + 1]
    with np.errstate(divide='ignore'):
        db = 10 * np.log10(np.abs(img))
    shown = db >= db.max(axis=(0, 1)) - 20  # plot_aperture() masks phase below -20 dB
    if not shown.any():
        return (-180, 180)
    # The 95th percentile is a heuristic knob; raise pct if real phase errors are clipped
    p = np.percentile(np.abs(np.angle(img[shown], deg=True)), pct)
    s = next((r for r in PHASE_RANGES if r >= p), 180)
    return (-s, s)


def _holo_sweep(
    fn: str,
    outdir: str,
    reuse: bool = False,
    ignore_static_flags: bool = False,
    flag_freqs: list | None = None,
    eep: str = 'none',
) -> str:
    """Run JishnuCal, without baselines under HOLO_MIN_BASELINE, on every channel of a station sweep; write
    `{outdir}/{station}.cal`.

    Antennas flagged by `flag_antennas_multichannel()` are flagged in the cal. Channels with a bad
    timestamp, in `flag_freqs`, or with RFI in the autocorrelation or gain spectra are flagged.

    Args:
        fn (str): UVX station sweep file.
        outdir (str): Output directory.
        reuse (bool): Keep an existing cal file instead of recalibrating.
        ignore_static_flags (bool): Ignore the static antenna flags stored in the UVX file.
        flag_freqs (list): (start, stop) Quantity frequency ranges to flag, e.g. known RFI bands.
        eep (str): EEPs to divide out of the gains, a key of `BEAMS` such as 'eep-feko', or 'none'.

    Returns:
        cal_path (str): The cal file.
    """
    aa = ApertureArray(read_station(fn, ignore_static_flags))
    aa.set_task_verbosity('silent')
    cal_path = os.path.join(outdir, f'{aa.name}.cal')
    if reuse and os.path.exists(cal_path):
        logger.info(f'{aa.name}: using existing {cal_path}')
        return cal_path

    sun_alt = []
    for i in (0, len(aa.f) - 1):
        with aa.select(f=i):
            sun_alt.append(float(aa.coords.get_alt_az(aa.coords.get_sun()).alt.deg))
    if min(sun_alt) < MIN_SUN_ALT:
        logger.warning(f'{aa.name}: the Sun altitude runs from {sun_alt[0]:.1f} to {sun_alt[1]:.1f} deg across the sweep')

    def calibrate(aa, ant_flags):
        # The Sun's ICRS position barely moves during a sweep; each channel is phased at its own time
        aa.calibration.holography.set_cal_src(aa.coords.get_sun())
        logger.info(f'{aa.name}: JishnuCal on {len(aa.f)} channels')
        # eep only when set: ska-ost-low-uv releases without jishnu_cal(eep=...) still run the default
        eep_kw = {} if eep == 'none' else {'eep': BEAMS[eep]['eep']}
        cal = aa.calibration.holography.run_jishnucal(
            channel_range='all', min_baseline_len=HOLO_MIN_BASELINE, **eep_kw
        )
        cal.flags.antenna.values[ant_flags] = True
        return cal

    cal = calibrate_sweep(aa, calibrate, flag_freqs)
    write_cal(cal, cal_path)
    logger.info(f'{aa.name}: wrote {cal_path}')
    return cal_path


def _plot_apertures(fn: str, cal_paths: dict, freq_mhz: float, plotdir: Path, ignore_static_flags: bool) -> tuple:
    """Aperture illumination and far-field beam before calibration and with each cal in `cal_paths`.

    Uses the channel nearest freq_mhz that is unflagged in every cal.

    Args:
        fn (str): UVX station sweep file.
        cal_paths (dict): {label: cal file path}.
        freq_mhz (float): Frequency (MHz) to plot.
        plotdir (Path): Output directory for the PNGs.
        ignore_static_flags (bool): Ignore the static antenna flags stored in the UVX file.

    Returns:
        name (str): Station name.
        apertures (list): (stem, caption) per aperture illumination plot.
        farfields (list): (stem, caption) per far-field beam plot.
    """
    cals = {label: read_cal(path) for label, path in cal_paths.items()}
    aa = ApertureArray(read_station(fn, ignore_static_flags))
    aa.set_task_verbosity('silent')
    freq_idx = channel_at(aa, freq_mhz)
    ok = np.flatnonzero(~np.any([c.flags.channel.values for c in cals.values()], axis=0))
    if ok.size and freq_idx not in ok:
        new_idx = int(ok[np.argmin(np.abs(ok - freq_idx))])
        logger.info(f'Channel {freq_idx} is flagged, so channel {new_idx} is used for the aperture images')
        freq_idx = new_idx
    aa.set_idx(f=freq_idx)
    holo = aa.calibration.holography
    holo.set_cal_src(aa.coords.get_sun())
    f_mhz = aa.f[freq_idx].to('MHz').value

    apertures, farfields = [], []
    for label, cal in {'uncalibrated': None, **cals}.items():
        aa.set_cal(cal)
        holo.run_selfholo(vis='data' if cal is None else 'cal')
        holo.plot_aperture_xy(show_flags=True, phs_range=aperture_phase_range(holo.holo_dict))
        plt.suptitle(f'{aa.name} aperture illumination, {f_mhz:.1f} MHz, {label}')
        stem = f'{aa.name}_aperture_{label.replace(" ", "_")}'
        plt.savefig(plotdir / f'{stem}.png', bbox_inches='tight')
        plt.close('all')
        apertures.append((stem, f'{aa.name}: {label}. Flagged antennas are circled in red.'))

        holo.plot_farfield_beam_pattern()
        plt.title(f'{aa.name} far-field beam, {f_mhz:.1f} MHz, {label}')
        stem = f'{aa.name}_farfield_{label.replace(" ", "_")}'
        plt.savefig(plotdir / f'{stem}.png', bbox_inches='tight')
        plt.close('all')
        farfields.append((stem, f'{aa.name}: {label}. The grey dashed line is the simulated array factor.'))
    return aa.name, apertures, farfields


def holo_suncal(
    files: list[str],
    outdir: str = 'calibration',
    freq_mhz: float = DEFAULT_FREQ_MHZ,
    n_jobs: int = 4,
    reuse_cal: bool = False,
    ignore_static_flags: bool = False,
    flag_freqs: list | None = None,
    ref_ant: int | str | None = 'mean',
    min_coherence: float = 0.5,
    sigma_thr: float = 5,
    zero_phase0: bool = False,
    eep: str = 'none',
    cli_args: dict | None = None,
) -> Path:
    """Holography cal of each station sweep, delay fits, and the report webpage, in `outdir/<holo_run(eep)>/`.

    Then `outdir/index.html` is rewritten to compare every calibration run in `outdir`.

    Args:
        files (list): UVX sweep files, one per station.
        outdir (str): Parent folder of the calibration run folders.
        freq_mhz (float): Frequency (MHz) of the aperture illumination images: each station's nearest channel.
        n_jobs (int): Stations calibrated in parallel.
        reuse_cal (bool): Keep existing `{station}.cal` files in the run folder instead of recalibrating.
        ignore_static_flags (bool): Ignore the static antenna flags stored in the UVX files.
        flag_freqs (list): (start, stop) Quantity frequency ranges to flag, e.g. known RFI bands.
        ref_ant (int, str, or None): Phase reference for the delay fits, see `fit_station_delays()`.
        min_coherence (float): Flag antennas with delay fit coherence below this.
        sigma_thr (float): Delay fit antenna and channel outlier threshold.
        zero_phase0 (bool): Pin the delay fit phase offsets to 0 at 0 Hz.
        eep (str): EEPs to divide out of the gains, a key of `BEAMS` such as 'eep-feko', or 'none'.
        cli_args (dict): Command-line arguments for the Settings tab. (default: None)

    Returns:
        index_fn (Path): The run's index.html.
    """
    rundir = Path(outdir) / holo_run(eep)
    plotdir = rundir / 'plots'
    plotdir.mkdir(parents=True, exist_ok=True)
    # Kept out of the run folder, whose *.cal files are read as the station cals
    (rundir / 'delay').mkdir(exist_ok=True)

    # Holography runs on the CPU, so the workers keep off the GPU
    n_jobs = limit_workers(n_jobs, len(files), gpu_gib=None, ram_gib=WORKER_RAM_GIB)
    tasks = [task(_holo_sweep)(fn, str(rundir), reuse_cal, ignore_static_flags, flag_freqs, eep) for fn in files]
    cal_paths = run_in_parallel(tasks, n_workers=n_jobs, verbose=True)
    results = run_delay_fits(cal_paths, rundir / 'delay', flag_freqs, ref_ant, min_coherence, sigma_thr, zero_phase0)

    apertures, farfields, errors = {}, {}, ''
    for fn, res in zip(files, results.values(), strict=True):
        cals = {'holography cal': res['file'], 'delay-model cal': res['delay_cal']}
        # One station's plot failing shows as an error card, not a lost report
        body, ok = guarded(
            f'Aperture plots of {Path(fn).name}',
            lambda fn=fn, cals=cals: _plot_apertures(fn, cals, freq_mhz, plotdir, ignore_static_flags),
        )
        if ok:
            name, apertures[name], farfields[name] = body
        else:
            errors += body
    extra_tabs = [
        ('aperture', 'Aperture', errors + cluster_tabs('aperture', apertures)),
        ('farfield', 'Beam pattern', errors + cluster_tabs('farfield', farfields)),
    ]

    utc0, lst0 = obs_start(read_station(files[0], ignore_static_flags))
    index_fn = delay_fit_report(
        results,
        rundir,
        positions=antenna_positions(files),
        extra_tabs=extra_tabs,
        title='Sun holography calibration report',
        cli_args=cli_args,
        info=[('UTC start', utc0), ('LST start', lst0)],
    )
    write_summary(outdir)
    return index_fn


def build_parser() -> argparse.ArgumentParser:
    """Command-line argument parser."""
    p = input_parser(__doc__, outdir='calibration')
    io = p.add_argument_group('input and output')
    io.add_argument(
        '--n-jobs',
        type=int,
        default=4,
        help='Number of stations to calibrate in parallel, on the CPU; it is reduced to what fits in host '
             'memory (~4 GB each)',
    )
    io.add_argument(
        '--reuse-cal',
        action='store_true',
        help='Keep existing {station}.cal files in the run folder instead of recalibrating',
    )
    io.add_argument(
        '--freq-mhz', type=float, default=DEFAULT_FREQ_MHZ, help='Frequency (MHz) at which to make the aperture images'
    )
    p.add_argument(
        '--eep',
        choices=['none', *(b for b in BEAMS if b.startswith('eep-'))],
        default='none',
        help='Divide each antenna\'s embedded element response toward the Sun out of the gains, with these EEPs '
        'from $POSTX_EEP_DIR. Channels with no EEP within 2 MHz are flagged',
    )
    add_fit_args(p)
    return p


def main():
    """CLI entry point: parse args, calibrate and generate the report."""
    p = build_parser()
    args = p.parse_args()
    flag_freqs = parse_flag_freqs(p, args.flag_freqs)
    files = find_station_files(p, args)

    index_fn = holo_suncal(
        files,
        outdir=args.outdir,
        freq_mhz=args.freq_mhz,
        n_jobs=args.n_jobs,
        reuse_cal=args.reuse_cal,
        ignore_static_flags=args.ignore_static_flags,
        flag_freqs=flag_freqs,
        ref_ant=parse_ref_ant(args.ref_ant),
        min_coherence=args.min_coherence,
        sigma_thr=args.sigma_thr,
        zero_phase0=args.zero_phase0,
        eep=args.eep,
        cli_args=vars(args),
    )
    print(f'Wrote {index_fn}')


if __name__ == '__main__':
    main()
