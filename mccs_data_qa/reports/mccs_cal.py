"""mccs_cal.py: Calibrate a station channel with the MCCS station calibration solver (ska-low-mccs-calibration).

The `--cal-model` choices mccs-gsm, mccs-sun and mccs-sunfast are the GSM, SUN and SUN_FAST calibration types of
the SFT 06.Calibration notebook, with its solver settings. SUN and GSM model the visibilities with the MCCS
embedded element patterns (EEPs), chosen with `--mccs-eep`: `regular` is the solver's npz EEPs, set with
$EEP_PATH, $EEP_FILE_NAME and $EEP_SUFFIX as in the SFT notebooks; `compressed-<name>` is `<name>.h5` (healpy alm,
the ska-ost-low-uv EEP format) in $POSTX_EEP_DIR, e.g. compressed-harp for ska_low_harp.h5; `gridded-<name>` is a
gridded `.h5` there (dataset "grid", ska-ost-low-uv hdf5_to_eep_grid.py), e.g. gridded-feko for
ska_low_feko_grid.h5. `--beam` doesn't apply.
"""

import os
import warnings
from pathlib import Path

import h5py
import numpy as np
import pandas as pd
from ska_ost_low_uv.datamodel.cal import UVXAntennaCal, create_uvx_antenna_cal
from ska_ost_low_uv.io.mccs_cal import POL4, QA_KEYS
from ska_ost_low_uv.postx.aeps.eep_models import (
    EEP_DIR_ENV,
    _eep_path,
    eep_antenna_index,
)

try:
    from ska_ost_low_uv.postx.aeps.eep_models import eep_dirs
except ImportError:  # older ska-ost-low-uv: one folder in $POSTX_EEP_DIR

    def eep_dirs() -> list[str]:
        """Folders of $POSTX_EEP_DIR, split on os.pathsep."""
        return [d for d in os.environ.get(EEP_DIR_ENV, '').split(os.pathsep) if d]


with warnings.catch_warnings():
    # ska_sdp_datamodels.visibility raises a FutureWarning from xarray
    warnings.simplefilter('ignore', category=FutureWarning)
    from ska_low_mccs_calibration.calibration import calibrate_mccs_visibility
    from ska_low_mccs_calibration.utils import sdp_visibility_datamodel

# --cal-model: calibrate_mccs_visibility() options of the SFT CALIBRATION_TYPE
MCCS_CAL = {
    'mccs-gsm': {'skymodel': 'gsm', 'min_uv': 0},
    'mccs-sun': {'skymodel': 'sun', 'min_uv': 15},
    'mccs-sunfast': {'skymodel': 'sun', 'min_uv': 15, 'ignore_eeps': True},
}
# SFT solver settings, for every calibration type
SFT_KWARGS = {'refant': 1, 'niter': 10000, 'jones_niter': 500, 'gain_threshold': 0.25, 'adjust_solar_model': True}
# Regular (npz) EEP row of each antenna name, the same in every station: ska-ost-low-uv 0.6.0's eep_order.txt
# (removed in 0.7.0), with 0.7.0's fix of the swapped sb02-02/sb10-07 tmdata labels (202 <-> 251)
NPZ_EEP_ORDER = Path(__file__).with_name('npz_eep_order.txt')
EEP_DEFAULTS = {'EEP_FILE_NAME': 'HARP_SKALA41_randvogel_1m_256_elem_50ohm_', 'EEP_SUFFIX': '.npz'}


def eep_representation(path) -> str:
    """Representation of an EEP .h5 file by its main dataset: 'grid', 'hpx' (HEALPix maps) or 'shc' (spherical
    harmonics, also for unreadable files)."""
    try:
        with h5py.File(path, 'r') as h5:
            return next((rep for rep in ('grid', 'hpx') if rep in h5), 'shc')
    except OSError:
        return 'shc'


def is_grid_eep(path) -> bool:
    """Whether an EEP .h5 file is gridded (dataset "grid"); False if unreadable."""
    return eep_representation(path) == 'grid'


def float_grid(path) -> bool:
    """Whether a gridded EEP file stores float32 maps, as the MCCS solver reads them, rather than int32 maps
    quantised with dataset "step" (hdf5_to_eep_grid.py --codec zstd or lz4)."""
    with h5py.File(path, 'r') as h5:
        return h5['grid'].dtype.kind == 'f'


def eep_files() -> list[Path]:
    """EEP .h5 files in the folders of $POSTX_EEP_DIR, by name; for a name in several folders, the first."""
    files = {}
    for eep_dir in eep_dirs():
        for p in sorted(Path(eep_dir).glob('*.h5')):
            files.setdefault(p.stem, p)
    return [files[k] for k in sorted(files)]


def _mccs_eeps() -> dict:
    """--mccs-eep choices: 'regular' (npz, $EEP_PATH), and per .h5 in $POSTX_EEP_DIR its file stem, as
    'gridded-<name>' for gridded files and 'compressed-<name>' for spherical-harmonic ones. The MCCS solver
    can't read HEALPix files, so they are left out."""
    eeps = {'regular': None}
    for p in eep_files():
        rep = eep_representation(p)
        if rep == 'hpx':
            continue
        name = p.stem.removeprefix('ska_low_')
        key = f'gridded-{name.removesuffix("_grid")}' if rep == 'grid' else f'compressed-{name}'
        eeps[key] = p.stem
    return eeps


MCCS_EEPS = _mccs_eeps()


def eep_kwargs(mccs_eep: str = 'regular') -> dict:
    """calibrate_mccs_visibility() EEP file options for a --mccs-eep choice.

    regular: from $EEP_PATH, $EEP_FILE_NAME and $EEP_SUFFIX. compressed-*, gridded-*: the .h5 file in $POSTX_EEP_DIR.
    """
    if MCCS_EEPS.get(mccs_eep):
        try:
            eep_path = os.path.dirname(_eep_path(MCCS_EEPS[mccs_eep]))
        except FileNotFoundError:
            eep_path = (eep_dirs() or [''])[0]
        return {'eep_path': eep_path, 'eep_filebase': MCCS_EEPS[mccs_eep], 'eep_suffix': '.h5'}
    env = {k: os.environ.get(k, EEP_DEFAULTS.get(k, '')) for k in ('EEP_PATH', 'EEP_FILE_NAME', 'EEP_SUFFIX')}
    return {'eep_path': env['EEP_PATH'], 'eep_filebase': env['EEP_FILE_NAME'], 'eep_suffix': env['EEP_SUFFIX']}


def eep_missing(f_mhz, mccs_eep: str = 'regular', max_offset_mhz: float = 3.0) -> np.ndarray:
    """Bool (N_freq): channels with no EEP within max_offset_mhz in a compressed or gridded --mccs-eep file.

    The solver's load_eeps() raises for these, at its default 3 MHz limit, e.g. 247.5-277 MHz in ska_low_feko.h5.
    Regular (npz) EEPs are taken to cover the band; check their frequencies too if they ever have gaps.
    """
    f_mhz = np.atleast_1d(np.asarray(f_mhz, dtype=float))
    if not MCCS_EEPS.get(mccs_eep):
        return np.zeros(len(f_mhz), dtype=bool)
    kw = eep_kwargs(mccs_eep)
    with h5py.File(os.path.join(kw['eep_path'], kw['eep_filebase'] + '.h5'), 'r') as h5:
        # As load_eeps_h5(): ska-ost-low-uv >= 0.5.0 files (alm or grid) hold frequencies in Hz, older ones in MHz
        freqs = h5['coords/frequency'][:] / 1e6 if 'coords/frequency' in h5 else h5['frequency'][:]
    return np.abs(f_mhz[:, None] - freqs[None, :]).min(axis=1) > max_offset_mhz


def mccs_cal_problem(cal_model: str, mccs_eep: str = 'regular') -> str:
    """Why an MCCS --cal-model can't run here with these EEPs, or '' if it can."""
    if MCCS_CAL[cal_model].get('ignore_eeps'):
        return ''
    if mccs_eep not in MCCS_EEPS:
        return f'No {mccs_eep} EEPs: set ${EEP_DIR_ENV} to the folder of .h5 EEPs before starting.'
    kw = eep_kwargs(mccs_eep)
    if MCCS_EEPS[mccs_eep]:
        fn = os.path.join(kw['eep_path'], kw['eep_filebase'] + '.h5')
        if not os.path.isfile(fn):
            return f'{mccs_eep}: {fn} not found.'
        if mccs_eep.startswith('gridded-') and not float_grid(fn):
            return (
                f'{mccs_eep}: {fn} holds quantized (int32) maps, which the MCCS solver reads as float32. '
                'Make it with hdf5_to_eep_grid.py --codec sz3.'
            )
        return ''
    if not os.path.isdir(kw['eep_path']):
        return (
            f'{cal_model} needs the MCCS EEPs: set $EEP_PATH ({kw["eep_path"] or "unset"}), use a compressed '
            f'--mccs-eep from ${EEP_DIR_ENV}, or use mccs-sunfast.'
        )
    return ''


def eep_order(aa, mccs_eep: str | None = 'regular') -> np.ndarray:
    """0-based EEP file row of each antenna, in correlator order, matched by antenna name.

    compressed-* and gridded-* EEPs name their rows (coords/antenna_name). The regular (npz) EEPs don't: their
    rows are in `NPZ_EEP_ORDER`. With no EEPs (None, as mccs-sunfast) the solver doesn't care, so antennas keep
    correlator order.

    Raises:
        ValueError: If an antenna isn't in the EEP file or `NPZ_EEP_ORDER`.
    """
    if mccs_eep is None:
        return np.arange(aa.n_ant)
    names = aa.uvx.antennas.attrs['identifier'].values.astype(str)
    if MCCS_EEPS.get(mccs_eep):
        return eep_antenna_index(MCCS_EEPS[mccs_eep], names)
    rows = pd.read_csv(NPZ_EEP_ORDER, sep=' ', index_col='name')['eep_index']
    if missing := sorted(set(names) - set(rows.index)):
        raise ValueError(f'{aa.name}: antennas {missing[:5]} ({len(missing)} in all) are not in {NPZ_EEP_ORDER}')
    return rows[names].values


def to_sdp_vis(aa, eep_idx: np.ndarray):
    """The selected channel and time of a station as an ska-sdp-datamodels Visibility, antennas in EEP order.

    The UVX convention is the solver's: against a diffuse GSM at night, it fits with ~2x lower residuals than
    the raw HDF5 convention (UVX conjugated with XY and YX swapped). A baseline whose antennas swap order in
    EEP order is the reversed baseline, so it is conjugated with XY and YX swapped.

    Args:
        aa (ApertureArray): Station, at its selected channel and time.
        eep_idx (np.ndarray): EEP row of each antenna, see `eep_order()`.

    Returns:
        vis (xarray.Dataset): Visibility of one time and channel.
    """
    v = aa.uvx.data[aa.idx['t'], aa.idx['f']].values
    e1 = eep_idx[aa.uvx.data.coords['ant1'].values]
    e2 = eep_idx[aa.uvx.data.coords['ant2'].values]
    vis = np.where((e1 > e2)[:, None], np.conj(v[:, [0, 2, 1, 3]]), v)
    ant1, ant2 = np.minimum(e1, e2), np.maximum(e1, e2)
    order = np.lexsort((ant2, ant1))
    vis, ant1, ant2 = vis[order], ant1[order], ant2[order]
    bad = ~np.isfinite(vis)
    vis[bad] = 0

    enu = np.empty_like(aa.xyz_enu)
    enu[eep_idx] = aa.xyz_enu
    return sdp_visibility_datamodel(
        vis=vis.astype('complex64'),
        flags=bad,
        uvw=enu[ant1] - enu[ant2],
        ant1=ant1,
        ant2=ant2,
        location=aa.earthloc,
        antpos_enu=enu,
        time=aa._ws('t'),  # The channel's own capture time in a sweep
        int_time=1.0,  # Not used in calibration
        frequency_mhz=aa._ws('f').to_value('MHz'),
        station_name=aa.name,
        antenna_names=list(aa.ant_names.values[np.argsort(eep_idx)]),
    )


def mccs_calibrate_channel(
    aa,
    cal_model: str,
    leakage: str = 'solve',
    nside: int = 64,
    antenna_flags: np.ndarray | None = None,
    mccs_eep: str = 'regular',
) -> tuple[UVXAntennaCal, dict]:
    """Calibrate the selected channel of a station with the MCCS solver, as the SFT does.

    The solver's gains G (V_obs = G_i V G_j^H, EEP order) become the corrections C = G^-1 in correlator order
    that UVXAntennaCal holds, as in `ska_ost_low_uv.io.mccs_cal.read_mccs_cal()`. Antennas the solver masked
    get C = 0, and are flagged.

    Args:
        aa (ApertureArray): Station, at its selected channel.
        cal_model (str): A key of `MCCS_CAL`.
        leakage (str): 'solve' for the polarised (full-Jones) solve, 'none' for X and Y gains and an XY phase.
        nside (int): Healpix NSIDE of the GSM sky model.
        antenna_flags (np.ndarray): Bool (N_ant) antenna flags, added to the UVX static flags.
        mccs_eep (str): A key of `MCCS_EEPS`, see `eep_kwargs()`.

    Returns:
        cal (UVXAntennaCal): Full-Jones cal of the channel.
        info (dict): The solver's calibration info (corrcoeff, residual_std, xy_phase, ...), see `QA_KEYS`, and
            rel_residual, the residual rms relative to the model rms; per polarisation where the solver's is.
    """
    eep_idx = eep_order(aa, None if MCCS_CAL[cal_model].get('ignore_eeps') else mccs_eep)
    flags = aa.antenna_flags if antenna_flags is None else aa.antenna_flags | np.asarray(antenna_flags)
    with warnings.catch_warnings():
        # As in the SFT: the Sun-only model raises RuntimeWarnings, and sdp datamodels FutureWarnings
        warnings.simplefilter('ignore', category=RuntimeWarning)
        warnings.simplefilter('ignore', category=FutureWarning)
        gt, model, calibrated, masked, info = calibrate_mccs_visibility(
            to_sdp_vis(aa, eep_idx),
            masked_antennas=eep_idx[flags],
            nside=nside,
            jones_solve=leakage == 'solve',
            eep_rotation_deg=float(aa.uvx.antennas.attrs['array_rotation_angle'].values),
            **MCCS_CAL[cal_model],
            **SFT_KWARGS,
            **eep_kwargs(mccs_eep),
        )
    g = gt.gain.values[0, eep_idx, 0]  # (N_ant, 2, 2), correlator order
    bad = np.isin(eep_idx, masked) | ~np.isfinite(g).all(axis=(1, 2)) | (np.abs(np.linalg.det(g)) == 0)
    c = np.zeros_like(g)
    c[~bad] = np.linalg.inv(g[~bad])
    # corrcoeff, residual_std and residual_max are per polarisation
    info = {k: np.asarray(getattr(info, k), dtype=float) for k in QA_KEYS if hasattr(info, k)}
    # Residual rms relative to the model rms, per polarisation: a convergence measure for any sky model
    ok = ~calibrated.flags.values[0, :, 0]
    m, r = model.vis.values[0, :, 0], calibrated.vis.values[0, :, 0] - model.vis.values[0, :, 0]
    with np.errstate(divide='ignore', invalid='ignore'):  # NaN for cross-pols with no model (no EEPs)
        info['rel_residual'] = np.sqrt(np.nanmean(np.where(ok, np.abs(r) ** 2, np.nan), axis=0)) / np.sqrt(
            np.nanmean(np.where(ok, np.abs(m) ** 2, np.nan), axis=0)
        )
    cal = create_uvx_antenna_cal(
        telescope=aa.name,
        method=cal_model.replace('-', '_'),
        antenna_gains_arr=c.reshape(1, -1, 4),
        antenna_flags_arr=bad,
        f=aa.f[aa.idx['f'] : aa.idx['f'] + 1],
        a=aa.ant_names,
        p=POL4,
        provenance={'mccs': info},
    )
    return cal, info
