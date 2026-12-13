"""Shared command-line arguments and HTML report page (report_template.html.j2) for the report scripts."""

import argparse
import glob
import html
import inspect
import math
import os
import re
import traceback
from datetime import datetime, timezone
from pathlib import Path

import astropy.units as u
import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np
from jinja2 import Environment, FileSystemLoader
from loguru import logger
from mccs_data_qa.reports.mccs_cal import (
    MCCS_CAL,
    MCCS_EEPS,
    eep_files,
    is_grid_eep,
    mccs_cal_problem,
    mccs_calibrate_channel,
)

from ska_ost_low_uv.io import read_uvx
from ska_ost_low_uv.postx.aeps.eep_models import EEP_DIR_ENV, _eep_path
from ska_ost_low_uv.postx.calibration.flagging import (
    _resolve_channel_flags,
    apply_channel_flags,
    flag_antennas_multichannel,
    flag_channels,
    flag_channels_from_cal,
)
from ska_ost_low_uv.postx.calibration.simple_cal import simple_stefcal, simple_stefcal_4pol
from ska_ost_low_uv.postx.calibration.suncal import suncal
from ska_ost_low_uv.postx.sky_model import RadioSource
from ska_ost_low_uv.utils import get_resource_path

# Report folders under a calibration set's reports/ folder, in the order of the nav bar between them.
# calibration/ holds a folder per calibration run: one per stefcal option combination, and HOLO_RUN.
REPORTS = ('quicklook', 'calibration', 'delay_fit', 'delay_compare', 'sensitivity', 'diagnose')
HOLO_RUN = 'sun-holography'
# Report plots open full size in a modal, so are saved above matplotlib's 100 dpi
mpl.rcParams['savefig.dpi'] = 150
_ENV = Environment(loader=FileSystemLoader(Path(__file__).parent), trim_blocks=True, lstrip_blocks=True)
_SUNCAL_ARGS = ('sun_fwhm', 'n_flux_iter', 'min_gsm_snr', 'min_sun_alt')
_SUNCAL_DEFAULTS = {k: inspect.signature(suncal).parameters[k].default for k in _SUNCAL_ARGS}
_SUNCAL_HELP = {
    'sun_fwhm': (float, 'FWHM (deg) of the Gaussian that models the Sun'),
    'n_flux_iter': (int, 'Maximum number of Sun flux fits that suncal makes'),
    'min_gsm_snr': (float, 'GSM detection S/N needed for suncal to determine the Sun flux'),
    'min_sun_alt': (float, 'Sun elevation (deg) below which suncal calibrates against the sky model only'),
}
# The sky turns 0.25 deg in 60 s, small against the ~3 deg station beam
CHANNEL_TIME_TOL_S = 60
CAL_MODELS = ('sun+sky', 'sky', 'sun', 'sun-ext')
SUN_ONLY_MODELS = ('sun', 'sun-ext', 'mccs-sun', 'mccs-sunfast')  # Need the Sun up for the whole sweep
LEAKAGE = ('solve', 'none')
SKY_MODELS = ('gsm16', 'gsm08', 'lfsm', 'mckay25')
DEFAULT_SIGMA_THR = 5
# Default Sun-only StefCal baseline cut (m): sims of S8-1 at 150-300 MHz put the best cut at 10-18 m, and above
# ~20 m the central antennas lose all their baselines
SUN_MIN_BASELINE = 15.0
# Fixed 3x6 AA1 station layout, a row per cluster (s8, s9, s10): subplot (rows, cols, index) per station
AA1_GRID_ROWS, AA1_GRID_COLS = 3, 6
AA1_GRID = {f's{c}-{i}': (3, 6, r * 6 + i) for r, c in enumerate((8, 9, 10)) for i in range(1, 7)}


def _beams() -> dict:
    """--beam choices, e.g. 'aep-harp': element pattern kwargs per packaged AEP and per $POSTX_EEP_DIR EEP.

    EEP files are not packaged, so there are no EEP choices if $POSTX_EEP_DIR is unset. HEALPix EEP files are
    offered by their stem, e.g. 'eep-feko_hpx' for ska_low_feko_hpx.h5.
    """
    aeps = [p.stem for p in Path(get_resource_path('postx/data/aeps')).glob('*.h5') if '_jones' not in p.stem]
    # Gridded EEPs are MCCS-solver only (--mccs-eep gridded-*): the postx EEP beam reads spherical-harmonic and
    # HEALPix files
    eeps = [p.stem for p in eep_files() if not is_grid_eep(p)]
    beams = {f'aep-{n.removeprefix("ska_low_")}': {'aep': n} for n in aeps}
    beams |= {f'eep-{n.removeprefix("ska_low_")}': {'eep': n} for n in eeps}
    return dict(sorted(beams.items()))


BEAMS = _beams()  # Element pattern keyword arguments


def input_parser(description: str, outdir: str, static_flags: bool = True) -> argparse.ArgumentParser:
    """Argument parser with the input and output options shared by the report scripts.

    Args:
        description (str): Parser description, usually the script's module docstring.
        outdir (str): Default output directory.
        static_flags (bool): Add --ignore-static-flags, for scripts that use the UVX antenna flags.

    Returns:
        parser (argparse.ArgumentParser): Parser with --datadir, --eb and --outdir.
    """
    p = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    io = p.add_argument_group('input and output')
    io.add_argument('--datadir', required=True, help='Folder that holds the UVX station files')
    io.add_argument('--eb', default='eb-t0001-20260505-0000*', help='Glob pattern that selects the station files')
    io.add_argument('--outdir', default=outdir, help='Directory to write the report to')
    io.add_argument('--stations', default='all', help="Stations to use: 'all', or names, e.g. 's8-1, s8-2'")
    if static_flags:
        p.add_argument(
            '--ignore-static-flags',
            action='store_true',
            help='Ignore the static antenna flags stored in the UVX files',
        )
    return p


def base_parser(
    description: str, outdir: str, sigma_thr: float | None = None, mccs: bool = False
) -> argparse.ArgumentParser:
    """Argument parser with the input, output and calibration options shared by the report scripts.

    Args:
        description (str): Parser description, usually the script's module docstring.
        outdir (str): Default output directory.
        sigma_thr (float): Default stefcal/suncal antenna outlier threshold. None leaves out the
            calibration options other than --sky-model, for scripts that read an existing cal.
        mccs (bool): Also offer the MCCS solver's --cal-model choices, see `mccs_cal.MCCS_CAL`.

    Returns:
        parser (argparse.ArgumentParser): Parser with input, sky model and Sun calibration options.
    """
    p = input_parser(description, outdir)

    cal = p.add_argument_group('calibration')
    if sigma_thr is None:
        cal.add_argument(
            '--sky-model', choices=SKY_MODELS, default='gsm16',
            help='Diffuse sky model, which also sets the flux reference (mckay25 works above 60 MHz only)',
        )
        return p
    p.add_argument(
        '--sigma-thr',
        type=float,
        default=sigma_thr,
        help='Flag antennas with gain outliers beyond this many sigma',
    )
    cal.add_argument(
        '--cal-model',
        choices=CAL_MODELS + (tuple(MCCS_CAL) if mccs else ()),
        default='sun+sky',
        help='Model to calibrate against. sun+sky: the diffuse sky plus the Sun as an extended source when it '
             'is up (suncal); sky: the '
        'diffuse sky only; sun: the Sun only, as a point source (no flux scale); sun-ext: the Sun only, as a '
        'Gaussian of --sun-fwhm (no flux scale)'
        + (
            '; mccs-gsm, mccs-sun, mccs-sunfast: the MCCS station calibration solver with the SFT GSM, SUN and '
            'SUN_FAST settings (--leakage solve: polarized solve; --beam and --sky-model are not used; GSM and SUN '
            'need EEPs, see --mccs-eep)'
            if mccs
            else ''
        ),
    )
    cal.add_argument(
        '--sky-model', choices=SKY_MODELS, default='gsm16',
        help='Diffuse sky model, which also sets the flux reference (mckay25 works above 60 MHz only)',
    )
    cal.add_argument(
        '--leakage',
        choices=LEAKAGE,
        default='solve',
        help='Whether to solve for leakage. solve: full 2×2 Jones gains, with XY/YX leakage; none: diagonal X '
             'and Y gains only',
    )
    cal.add_argument(
        '--beam',
        choices=list(BEAMS),
        default='aep-harp',
        help='Element pattern and EM model to use for the sky model. aep: average, packaged; eep: per-antenna '
        f'embedded, from ${EEP_DIR_ENV} ({os.environ.get(EEP_DIR_ENV, "unset")})',
    )
    cal.add_argument(
        '--min-baseline',
        type=float,
        default=None,
        help='Leave out baselines shorter than this (m) from StefCal, where the unmodelled diffuse sky '
        f'dominates a Sun-only model. 0 uses every baseline. Default: {SUN_MIN_BASELINE:g} for sun and '
        'sun-ext, 0 for sky. It does not apply to sun+sky or the MCCS models',
    )
    if mccs:
        cal.add_argument(
            '--mccs-eep',
            choices=list(MCCS_EEPS),
            default='regular',
            help='EEPs to use for mccs-gsm and mccs-sun. regular: the solver\'s npz files from $EEP_PATH '
            f'({os.environ.get("EEP_PATH", "unset")}); compressed-<name>: spherical-harmonic <name>.h5, '
            f'gridded-<name>: gridded <name>_grid.h5, both from ${EEP_DIR_ENV} ({os.environ.get(EEP_DIR_ENV, "unset")}). '
            'HEALPix EEP files work with --beam only',
        )
    add_suncal_args(cal)
    return p


def add_suncal_args(group, names: tuple = _SUNCAL_ARGS):
    """Add suncal() options, with suncal()'s defaults, to a parser or argument group.

    Args:
        group: argparse parser or argument group.
        names (tuple): suncal() parameter names, a subset of 'sun_fwhm', 'n_flux_iter', 'min_gsm_snr' and
            'min_sun_alt'.
    """
    for k in names:
        typ, help_ = _SUNCAL_HELP[k]
        group.add_argument(f'--{k.replace("_", "-")}', type=typ, default=_SUNCAL_DEFAULTS[k], help=help_)


def read_station(fn: str, ignore_static_flags: bool = False):
    """Read a UVX station file, optionally clearing its static antenna flags."""
    uvx = read_uvx(fn)
    if ignore_static_flags:
        uvx.antennas.attrs['flags'][:] = False
    return uvx


def station_key(name: str) -> list:
    """Natural sort key, so s8-1 < s9-1 < s10-1. Works on station names and file names."""
    return [int(t) if t.isdigit() else t for t in re.split(r'(\d+)', name)]


def station_grid(names) -> tuple[dict, int, int]:
    """Subplot (rows, cols, index) per station, plus the grid's rows and cols.

    5+ AA1 stations use the fixed AA1 3x6 layout. Fewer stations, or any station outside AA1 (e.g. s13-3), use a
    compact grid in station order: 1x2 (1-2 stations), 2x2, or near-square beyond that.
    """
    names = sorted(names, key=station_key)
    if len(names) >= 5 and all(n in AA1_GRID for n in names):
        return {n: AA1_GRID[n] for n in names}, AA1_GRID_ROWS, AA1_GRID_COLS
    cols = 2 if len(names) <= 4 else math.ceil(math.sqrt(len(names)))
    rows = 1 if len(names) <= 2 else math.ceil(len(names) / cols)
    return {n: (rows, cols, i) for i, n in enumerate(names, 1)}, rows, cols


def parse_stations(s: str) -> set[str] | None:
    """Station names from --stations, e.g. 's8-1, s8-2' or 's8-1 s8-2'; None for 'all' or empty."""
    names = set(re.split(r'[,\s]+', s.strip())) - {''}
    return None if not names or names == {'all'} else names


def drop_repeated_stations(files: list[str], select=None) -> list[str]:
    """Keep one file per station, in station order (s8-1, ..., s10-6), warning about repeats.

    A repeated station keeps the file whose start time is closest to the mean start time of the
    non-repeated stations (or of all files, if every station repeats).

    Args:
        files (list): UVX files.
        select (set): Stations to keep, see `parse_stations()`. None keeps all.

    Raises:
        ValueError: If a station appears in more than two files, or a selected
            station is in no file.
    """
    by_name = {}
    for fn in files:
        uvx = read_uvx(fn)
        by_name.setdefault(uvx.name, []).append((fn, uvx.timestamps[0].unix))
    if select is not None:
        if missing := sorted(select - set(by_name), key=station_key):
            raise ValueError(f'These stations are not in the files: {missing}; the files hold '
                             f'{sorted(by_name, key=station_key)}')
        by_name = {n: v for n, v in by_name.items() if n in select}
    too_many = {n: [os.path.basename(fn) for fn, _ in v] for n, v in by_name.items() if len(v) > 2}
    if too_many:
        raise ValueError(f'These stations have more than two files (narrow --eb to select one scan): {too_many}')

    singles = [v[0][1] for v in by_name.values() if len(v) == 1]
    t_ref = np.mean(singles or [t for v in by_name.values() for _, t in v])
    keep = []
    for name, v in sorted(by_name.items(), key=lambda kv: station_key(kv[0])):
        best = min(v, key=lambda x: abs(x[1] - t_ref))[0]
        if len(v) > 1:
            dropped = [os.path.basename(fn) for fn, _ in v if fn != best]
            logger.warning(f'{name} has {len(v)} files: using {os.path.basename(best)}, ignoring {dropped}')
        keep.append(best)
    return keep


def find_station_files(parser: argparse.ArgumentParser, args: argparse.Namespace) -> list[str]:
    """UVX files matching --datadir and --eb, one per station, or exit with a parser error.

    Args:
        parser (argparse.ArgumentParser): Parser to report errors with.
        args (argparse.Namespace): Parsed arguments with `datadir` and `eb`.

    Returns:
        files (list): One file per station, in station order.
    """
    files = sorted(glob.glob(os.path.join(glob.escape(args.datadir), f'{args.eb}.uvx')))
    if not files:
        parser.error(f'No files match {os.path.join(args.datadir, args.eb)}.uvx')
    try:
        return drop_repeated_stations(files, parse_stations(args.stations))
    except ValueError as err:
        parser.error(str(err))


def parse_freq_ranges(s: str) -> list:
    """Parse comma-separated MHz ranges, e.g. '87.5-108,137-138', into (start, stop) Quantity pairs.

    Raises:
        ValueError: If a range is not two numbers separated by '-', or starts above its end.
    """
    ranges = [tuple(float(x) * u.MHz for x in r.split('-')) for r in s.split(',') if r.strip()]
    if any(len(r) != 2 or r[0] > r[1] for r in ranges):
        raise ValueError(f'Cannot parse frequency ranges {s!r}')
    return ranges


def parse_flag_freqs(parser: argparse.ArgumentParser, s: str) -> list:
    """`parse_freq_ranges()` of --flag-freqs, or exit with a parser error."""
    try:
        return parse_freq_ranges(s)
    except ValueError:
        parser.error(f'Cannot parse --flag-freqs {s!r}: give increasing ranges, e.g. 87.5-108,137-138')


def holo_run(eep: str | None = 'none') -> str:
    """Folder name of a Sun holography run: HOLO_RUN, plus its EEP correction, e.g. 'sun-holography_eep-feko'."""
    return HOLO_RUN if eep in (None, '', 'none') else f'{HOLO_RUN}_{eep}'


def cal_args_problem(
    cal_model: str, leakage: str, beam: str, mccs_eep: str = 'regular', min_baseline: float = 0
) -> str:
    """Why a combination of calibration options can't be run, or '' if it can."""
    if min_baseline and (cal_model == 'sun+sky' or cal_model in MCCS_CAL):
        return f'--min-baseline is for the StefCal models sky, sun and sun-ext, not {cal_model}.'
    if cal_model in MCCS_CAL:
        return mccs_cal_problem(cal_model, mccs_eep)
    if cal_model == 'sun+sky' and leakage == 'none':
        return 'sun+sky (suncal) solves full-Jones gains only: use --leakage solve, or another --cal-model.'
    if 'eep' in BEAMS.get(beam, {}):
        try:
            _eep_path(BEAMS[beam]['eep'])
        except FileNotFoundError as err:
            return str(err)
    return ''


def resolve_min_baseline(cal_model: str, min_baseline: float | str | None = None) -> float:
    """StefCal baseline cut in m: `min_baseline`, or if unset, `SUN_MIN_BASELINE` for sun and sun-ext, else 0."""
    if min_baseline in (None, ''):
        return SUN_MIN_BASELINE if cal_model in ('sun', 'sun-ext') else 0.0
    return float(min_baseline)


def check_cal_args(parser: argparse.ArgumentParser, args: argparse.Namespace):
    """Fill in the default --min-baseline, then exit with a parser error if the calibration options can't be
    run together."""
    if hasattr(args, 'min_baseline'):
        args.min_baseline = resolve_min_baseline(args.cal_model, args.min_baseline)
    problem = cal_args_problem(
        args.cal_model,
        args.leakage,
        args.beam,
        getattr(args, 'mccs_eep', 'regular'),
        getattr(args, 'min_baseline', 0),
    )
    if problem:
        parser.error(problem)


def cal_variant(
    cal_model: str,
    leakage: str,
    beam: str,
    sky_model: str = 'gsm16',
    nside: int = 128,
    mccs_eep: str = 'regular',
    min_baseline: float = 0,
) -> str:
    """Folder name of a stefcal run with these options, e.g. 'sun-gsm16_leakage_aep-harp'.

    A non-default NSIDE is appended, e.g. '_nside64', then a baseline cut, e.g. '_mb15'. An MCCS run has no
    beam or sky model, and only mccs-gsm uses the NSIDE, e.g. 'mccs-gsm_noleakage_nside64'. Non-regular EEPs
    of an MCCS run with EEPs are appended, e.g. 'mccs-gsm_noleakage_compressed-harp_nside64'.
    """
    if cal_model in MCCS_CAL:
        uses_eeps = not MCCS_CAL[cal_model].get('ignore_eeps')
        eep_part = f'_{mccs_eep}' if uses_eeps and mccs_eep != 'regular' else ''  # Regular keeps the old names
        nside_part = f'_nside{nside}' if cal_model == 'mccs-gsm' else ''
        return f'{cal_model}_{"leakage" if leakage == "solve" else "noleakage"}{eep_part}{nside_part}'
    model = {'sun+sky': f'sun-{sky_model}', 'sky': sky_model, 'sun': 'sun', 'sun-ext': 'sun-ext'}[cal_model]
    return (
        f'{model}_{"leakage" if leakage == "solve" else "noleakage"}_{beam}'
        + (f'_nside{nside}' if nside != 128 else '')
        + (f'_mb{min_baseline:g}' if min_baseline else '')
    )


def station_cal_model(aa, cal_model: str) -> str:
    """The model to calibrate a station with: sun+sky becomes sky when the Sun is down.

    Raises:
        ValueError: For a Sun-only cal with the Sun below the horizon.
    """
    if aa.coords.get_alt_az(aa.coords.get_sun()).alt.deg > 0 or cal_model == 'mccs-gsm':
        return cal_model  # mccs-gsm drops the Sun itself when it is down
    if cal_model in SUN_ONLY_MODELS:
        raise ValueError(f'{aa.name}: the Sun is below the horizon, so it cannot be calibrated on the Sun only')
    return 'sky'


def calibrate_channel(
    aa,
    cal_model: str,
    leakage: str,
    beam: str,
    sky_model: str,
    sigma_thr: float,
    antenna_flags=None,
    suncal_kwargs: dict | None = None,
    nside: int = 128,
    mccs_eep: str = 'regular',
    min_baseline: float = 0,
):
    """Calibrate the selected channel of a station.

    Args:
        aa (ApertureArray): Station to calibrate, at its selected channel.
        cal_model (str): 'sun+sky' (suncal), 'sky', 'sun' or 'sun-ext', see `station_cal_model()`.
        leakage (str): 'solve' for full-Jones gains, 'none' for diagonal gains.
        beam (str): Element pattern, a key of `BEAMS`.
        sky_model (str): Diffuse sky model.
        sigma_thr (float): Antenna gain outlier threshold.
        antenna_flags (np.ndarray): Antenna flags.
        suncal_kwargs (dict): suncal() options; 'sun_fwhm' also sets the 'sun-ext' Gaussian.
        nside (int): Healpix NSIDE of the sky model.
        mccs_eep (str): EEPs of an MCCS model, a key of `mccs_cal.MCCS_EEPS`.
        min_baseline (float): StefCal baseline cut in m for sky, sun and sun-ext; 0 for none.

    Returns:
        cal (UVXAntennaCal): The calibration.
        dg (float): Final StefCal convergence: dG for full-Jones gains, the larger of the two pols' z
            for diagonal gains. For an MCCS cal, the larger XX/YY residual rms relative to the model rms.
    """
    if cal_model in MCCS_CAL:
        cal, info = mccs_calibrate_channel(aa, cal_model, leakage, nside, antenna_flags, mccs_eep)
        return cal, float(np.max(info['rel_residual'][[0, 3]]))
    suncal_kwargs = suncal_kwargs or {}
    common = {'sigma_thr': sigma_thr, 'antenna_flags': antenna_flags, 'nside': nside, **BEAMS[beam]}
    if cal_model == 'sun+sky':
        cal = suncal(aa, diffuse_model=sky_model, **common, **suncal_kwargs)
    else:
        if cal_model == 'sun':
            model = {'sky_model': {'Sun': RadioSource(aa.coords.get_sun(), mag=1.0)}}  # Point source
        elif cal_model == 'sun-ext':
            fwhm = suncal_kwargs.get('sun_fwhm', _SUNCAL_DEFAULTS['sun_fwhm'])
            model = {'extended_model': {'Sun': RadioSource(aa.coords.get_sun(), mag=1.0, fwhm=fwhm)}}
        else:
            model = {'diffuse_model': sky_model}
        stefcal = simple_stefcal_4pol if leakage == 'solve' else simple_stefcal
        cal = stefcal(aa, diffuse_model_units='Jysr', min_baseline=min_baseline or None, **model, **common)
        if cal_model in ('sun', 'sun-ext'):
            # The Sun model is 1 Jy, so the gains have no flux scale
            cal.provenance.pop('unit', None)
    if 'stefcal_4pol' in cal.provenance:
        return cal, cal.provenance['stefcal_4pol']['dG']
    return cal, max(p['z'] for p in cal.provenance['stefcal'].values())


def calibrate_sweep(aa, calibrate, flag_freqs: list | None = None):
    """Flag antennas and RFI channels of a station sweep, calibrate it, then flag channels on the cal.

    Flagged channels are those with a bad timestamp (see `bad_channel_times()`), zero-filled by the converter
    (see `zero_filled_channels()`, these are not solved), in `flag_freqs`, already flagged in the cal returned by
    `calibrate`, or with RFI in the autocorrelation or gain spectra (see `flag_channels()` and
    `flag_channels_from_cal()`).

    Args:
        aa (ApertureArray): Station sweep.
        calibrate (callable): calibrate(aa, antenna_flags) returning the UVXAntennaCal of every channel.
            Per-channel StefCal convergence in its `provenance['sweep']['dG']`, if any, is used in the
            gain-spectrum channel flagging.
        flag_freqs (list): (start, stop) Quantity frequency ranges to flag, e.g. known RFI bands.

    Returns:
        cal (UVXAntennaCal): The cal, with flagged channels zeroed.
    """
    zeroed = zero_filled_channels(aa.uvx)
    # Not solved: calibrate()'s solver skips channels flagged here, zeroing and flagging their gains
    fl = aa.calibration.flagging
    fl.channel_flags = zeroed if fl.channel_flags is None else fl.channel_flags | zeroed
    ant_flags = flag_antennas_multichannel(aa)
    # Zero-filled channels are kept out of the RFI spectral fit
    rfi = flag_channels(aa, antenna_flags=ant_flags, initial_flags=_resolve_channel_flags(aa.f, flag_freqs) | zeroed)
    cal = calibrate(aa, ant_flags)
    bad = bad_channel_times(aa.uvx) | zeroed | rfi | cal.flags.channel.values
    dg = cal.provenance.get('sweep', {}).get('dG')
    bad |= flag_channels_from_cal(cal, dG=dg, initial_flags=bad)
    return apply_channel_flags(cal, bad)


def suncal_kwargs_from_args(args: argparse.Namespace) -> dict:
    """suncal() keyword arguments from parsed `base_parser()` arguments."""
    return {k: getattr(args, k) for k in _SUNCAL_ARGS}


def table(header: list, rows: list) -> str:
    """HTML table with one header row."""
    th = ''.join(f'<th>{h}</th>' for h in header)
    trs = ''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in row) + '</tr>' for row in rows)
    return f'<table><tr>{th}</tr>{trs}</table>'


def _runs(mask: np.ndarray, x: np.ndarray) -> str:
    """Contiguous True runs of a mask as 'a–b' ranges of x (MHz), e.g. '100.0, 150.8–152.3'."""
    idx = np.flatnonzero(mask)
    if not len(idx):
        return 'none'
    # Split where consecutive flagged indices jump
    parts = np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1)
    return ', '.join(f'{x[p[0]]:.1f}' if len(p) == 1 else f'{x[p[0]]:.1f}&ndash;{x[p[-1]]:.1f}' for p in parts)


def _value_html(v) -> str:
    """A provenance value: a nested table for a dict, a shape and range for an array, else its text."""
    if isinstance(v, dict):
        return table(['Key', 'Value'], [(html.escape(str(k)), _value_html(x)) for k, x in v.items()])
    if isinstance(v, np.ndarray) and v.size > 8:
        text = f'array {v.shape} {v.dtype}'
        a = np.abs(v) if np.iscomplexobj(v) else v
        if np.issubdtype(a.dtype, np.number) and np.isfinite(a).any():
            text += f', {"|x| " if np.iscomplexobj(v) else ""}min {np.nanmin(a):.4g}, median {np.nanmedian(a):.4g}, max {np.nanmax(a):.4g}'
        return text
    if isinstance(v, float | np.floating):
        return f'{v:.6g}'
    return html.escape(str(v.tolist() if isinstance(v, np.ndarray | np.generic) else v))


def cal_info(cal) -> str:
    """HTML summary of a UVXAntennaCal: shape, frequencies, flags and provenance."""
    g = cal.gains
    f_mhz = g.frequency.values / 1e6
    ant_flags = cal.flags.antenna.values
    ch_flags = cal.flags.channel.values
    ants = cal.flags.antenna.antenna.values
    rows = [
        ('Station', cal.telescope),
        ('Method', cal.method),
        ('Unit', cal.unit or '&ndash;'),
        ('Gains', ' &times; '.join(f'{n} {d}' for d, n in g.sizes.items()) + f' ({g.dtype})'),
        ('Polarizations', ', '.join(map(str, g.polarization.values))),
        ('Frequency', f'{f_mhz.min():.1f}&ndash;{f_mhz.max():.1f} MHz'),
        ('Flagged antennas', f'{int(ant_flags.sum())} / {len(ant_flags)}: {", ".join(ants[ant_flags]) or "none"}'),
        ('Flagged channels', f'{int(ch_flags.sum())} / {len(ch_flags)}, MHz: {_runs(ch_flags, f_mhz)}'),
    ]
    summary = table(['Field', 'Value'], rows)
    return f'{summary}<h3>Provenance</h3>{_value_html(cal.provenance)}'


def cal_files(paths: list, base: str | Path, notes: list | None = None) -> str:
    """List of cal files, each linked relative to `base`: the name opens a modal of `cal_info`, the icon downloads.

    Args:
        paths (list): Cal file paths.
        base (str | Path): Folder of the report page, which the links are relative to.
        notes (list | None): Text after each link, e.g. '(from x.uvx)'.
    """
    from ska_ost_low_uv.io import read_cal

    items = []
    for i, (p, note) in enumerate(zip(paths, notes or [''] * len(paths), strict=True)):
        href = html.escape(Path(p).resolve().relative_to(Path(base).resolve()).as_posix())
        # A cal that fails to read still gets its download link
        body, _ = guarded(f'{href} contents', lambda p=p: cal_info(read_cal(str(p))))
        download = f'<a href="{href}" download class="download" aria-label="Download {href}">&#x2913; Download</a>'
        items.append(
            f'<li><a href="{href}" data-dialog="cal-{i}" title="Show its contents">{href}</a> {download} {note}'
            f'<dialog id="cal-{i}" class="info-dialog"><button type="button" aria-label="Close" title="Close">'
            f'&times;</button><h2>{href} {download}</h2>{body}</dialog></li>'
        )
    return f'<ul class="cal-files">{"".join(items)}</ul>'


def args_table(args: dict) -> str:
    """Settings table of command-line arguments, from {dest: value}."""
    return table(
        ['Argument', 'Value'], [(f'--{k.replace("_", "-")}', html.escape(str(v))) for k, v in args.items()]
    )


def figs(names: list, prefix: str = 'plots/', captions: list | None = None) -> str:
    """Grid of linked PNG figures `{prefix}{name}.png`, captioned by name unless captions are given."""
    captions = captions or names
    items = ''.join(
        f'<figure><a href="{prefix}{n}.png"><img src="{prefix}{n}.png" alt="{n}" loading="lazy"></a>'
        f'<figcaption>{cap}</figcaption></figure>'
        for n, cap in zip(names, captions, strict=True)
    )
    return f'<div class="fig-grid">{items}</div>'


def guarded(label: str, build) -> tuple[str, bool]:
    """Run `build()` for a report section's HTML; if it raises, an error card takes its place.

    One failing plot (e.g. on NaN data) then costs that section, not the whole report. The traceback is
    logged, so it is also in the run's log, and any half-drawn figures are closed.

    Returns:
        html (str): The section's HTML, or the error card.
        ok (bool): False if `build()` raised.
    """
    try:
        return build(), True
    except Exception:
        tb = traceback.format_exc()
        logger.error(f'{label} failed:\n{tb}')
        plt.close('all')
        return f'<div class="card"><h2>{html.escape(label)} failed</h2><pre>{html.escape(tb)}</pre></div>', False


def guarded_tab(tab_id: str, label: str, build) -> tuple[str, str, str]:
    """A (id, label, html) report tab from `guarded()`, its label marked '(failed)' if `build()` raised."""
    body, ok = guarded(label, build)
    return tab_id, label if ok else f'{label} (failed)', body


def subtabs(tabs: list) -> str:
    """Tab row nested inside a report tab, from (id, label, html) per tab; the first is shown."""
    btns = ''.join(
        f'<button class="tab-btn{" active" if i == 0 else ""}" data-tab="{tid}">{label}</button>'
        for i, (tid, label, _) in enumerate(tabs)
    )
    panels = ''.join(
        f'<div class="tab-panel{" active" if i == 0 else ""}" id="{tid}">{body}</div>'
        for i, (tid, _, body) in enumerate(tabs)
    )
    return f'<div class="tabs">{btns}</div>{panels}'


def cluster_tabs(tab_id: str, items: dict) -> str:
    """Sub-tabs per station cluster (S8, S9, ...) from {station: [(stem, caption), ...]}."""
    groups = {}
    for name, stems in items.items():
        groups.setdefault(name.split('-')[0].upper(), []).extend(stems)
    return subtabs(
        [(f'{tab_id}-{g}', g, figs([s for s, _ in v], captions=[c for _, c in v])) for g, v in groups.items()]
    )


def obs_start(uvx) -> tuple[str, str]:
    """UTC and apparent LST of the first integration, as strings."""
    t0 = uvx.timestamps[0]
    lst = t0.sidereal_time('apparent', longitude=uvx.origin.lon)
    return t0.strftime('%Y-%m-%d %H:%M:%S'), lst.to_string(unit='hourangle', sep=':', precision=0, pad=True)


def channel_at(aa, freq_mhz: float) -> int:
    """Channel of a station nearest `freq_mhz`.

    Sweeps start at different frequencies, so a channel index is a different frequency on each station.
    Logs a warning if the nearest channel is more than a channel width away.
    """
    f = aa.f.to_value('MHz')
    idx = int(np.argmin(np.abs(f - freq_mhz)))
    width = np.median(np.abs(np.diff(f))) if len(f) > 1 else 0
    if abs(f[idx] - freq_mhz) > width:
        logger.warning(f'{aa.name}: no channel at {freq_mhz:g} MHz, so {f[idx]:.2f} MHz (channel {idx}) is used')
    return idx


def bad_channel_times(uvx, tol_s: float = CHANNEL_TIME_TOL_S) -> np.ndarray:
    """Channels of a frequency sweep whose timestamp is off the sweep's regular time step.

    Sweeps step through channels at a fixed interval. A channel more than `tol_s` from that line
    has a bad timestamp (e.g. the DAQ session start time), so its sky model is for the wrong time.
    Logs a warning listing any bad channels.

    Args:
        uvx (UVX): Station data. Without per-channel times (not a sweep), no channels are bad.
        tol_s (float): Allowed offset from the regular time step, in seconds.

    Returns:
        bad (np.ndarray): (n_freq,) boolean, True for channels with a bad timestamp.
    """
    n = uvx.data.sizes['frequency']
    if 'channel_unix' not in uvx.data.coords or n < 3:
        return np.zeros(n, dtype=bool)
    t = uvx.data.coords['channel_unix'].values.astype('float64')
    step = np.median(np.diff(t))
    idx = np.arange(n)
    t_fit = np.median(t - idx * step) + idx * step
    bad = np.abs(t - t_fit) > tol_s
    if bad.any():
        logger.warning(
            f'{uvx.name}: {bad.sum()} channel(s) have bad timestamps, off the sweep time step by '
            f'{np.round(t[bad] - t_fit[bad]).astype(int).tolist()} s: channels {np.flatnonzero(bad).tolist()}'
        )
    return bad


def zero_filled_channels(uvx) -> np.ndarray:
    """Channels the sweep converter zero-filled (an unreadable or short raw file), from `provenance['flagged_channels']`.

    Logs a warning listing any. Files converted before ska-ost-low-uv wrote that key give none.

    Args:
        uvx (UVX): Station data.

    Returns:
        bad (np.ndarray): (n_freq,) boolean, True for zero-filled channels.
    """
    bad = np.zeros(uvx.data.sizes['frequency'], dtype=bool)
    bad[np.asarray(uvx.provenance.get('flagged_channels', []), dtype=int)] = True
    if bad.any():
        logger.warning(f'{uvx.name}: {bad.sum()} zero-filled channel(s) are flagged: {np.flatnonzero(bad).tolist()}')
    return bad


def uvx_metadata(fname: str, uvx) -> dict:
    """Header metadata of a UVX file as {field: value}, for side-by-side comparison of stations."""
    d = uvx.data
    f_mhz = d.frequency.values / 1e6
    fa, ta = d.frequency.attrs, d.time.attrs
    utc0, lst0 = obs_start(uvx)
    loc = uvx.origin.to_geodetic()
    pc = uvx.phase_center
    meta = {'File': html.escape(os.path.basename(fname)), 'Name': uvx.name}
    meta |= {
        f'Context: {k}': html.escape(str(v))
        for k, v in uvx.context.items()
        if k != 'description' and not isinstance(v, dict)
    }
    meta |= {
        'UTC start': utc0,
        'UTC end': uvx.timestamps[-1].strftime('%Y-%m-%d %H:%M:%S'),
        'LST start': lst0,
        'Integrations': f'{d.sizes["time"]} × {ta.get("resolution", float("nan")):.3g} s',
        'Channels': f'{d.sizes["frequency"]}: {f_mhz.min():.2f}&ndash;{f_mhz.max():.2f} MHz',
        'Channel spacing / bandwidth [kHz]': (
            f'{fa.get("channel_spacing", float("nan")) / 1e3:.1f} / {fa.get("channel_bandwidth", float("nan")) / 1e3:.1f}'
        ),
        'Polarizations': ', '.join(d.polarization.values),
        'Antennas (flagged in file)': (
            f'{uvx.antennas.sizes["antenna"]} ({int(uvx.antennas.attrs["flags"].values.sum())})'
        ),
        'Data unit': d.attrs.get('unit', '?'),
        'Phase tracking applied': bool(d.attrs.get('phase_center_tracking_applied', False)),
        'Phase centre (RA, Dec) [deg]': f'{pc.ra.deg.ravel()[0]:.3f}, {pc.dec.deg.ravel()[0]:.3f}',
        'Origin (lat, lon) [deg], height [m]': f'{loc.lat.deg:.5f}, {loc.lon.deg:.5f}, {loc.height.value:.1f}',
        'Input files': len([k for k in uvx.provenance.get('input_files', {}) if k != 'description']),
        'Bad channel timestamps': ', '.join(map(str, np.flatnonzero(bad_channel_times(uvx)))) or 'none',
    }
    versions = uvx.provenance.get('ska_ost_low_uv_config', {})
    meta |= {f'Written with {k}': v for k, v in versions.items() if k != 'description'}
    return meta


def metadata_table(stations: list, files: list, uvxs: list) -> str:
    """Table of UVX header metadata, one column per station."""
    metas = [uvx_metadata(fn, u) for fn, u in zip(files, uvxs, strict=True)]
    fields = list(dict.fromkeys(k for m in metas for k in m))
    return table(['Field', *stations], [(k, *(m.get(k, '') for m in metas)) for k in fields])


def write_redirect(path: str | Path, target: str):
    """Write an HTML page at `path` that redirects to the relative URL `target`."""
    Path(path).write_text(
        f'<!DOCTYPE html><meta http-equiv="refresh" content="0; url={target}"><a href="{target}">{target}</a>'
    )


def write_report(path: str | Path, title: str, info: list, tabs: list, version: str, card_extra: str = ''):
    """Render the tabbed report page to `path`.

    A report written to `<set>/reports/<name>/`, or a run of it in `<set>/reports/<name>/<run>/`, gets a
    nav bar linking the other reports of the set.

    Args:
        path (str | Path): Output HTML file.
        title (str): Page title and heading.
        info (list): (label, value) pairs for the summary card.
        tabs (list): (id, label, html) per tab; the first is shown on load.
        version (str): Software version string for the subtitle.
        card_extra (str): HTML placed below the summary card's info grid.
    """
    path = Path(path).resolve()
    # Levels from the page's folder up to reports/
    up = next((i for i in (1, 2) if i < len(path.parents) and path.parents[i].name == 'reports'), None)
    html = _ENV.get_template('report_template.html.j2').render(
        nav=REPORTS if up else (),
        nav_prefix='../' * (up or 0),
        current=path.parents[up - 1].name if up else '',
        set_name=path.parents[up + 1].name if up else '',
        title=title,
        generated_at=datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
        version=version,
        info=info,
        tabs=tabs,
        card_extra=card_extra,
    )
    path.write_text(html)
