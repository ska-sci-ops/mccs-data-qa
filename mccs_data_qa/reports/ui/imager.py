"""imager: all-sky images of one station of a set, for the report UI's Imager dialog (imager_dialog.py).

Loads a station's UVX file as an ApertureArray (CalSet.aa(), with a calibration run's cal applied if one is
picked), makes an orthographic image (make_image) or a HEALPix map (make_healpix) at one channel, and draws it with
postx's viewer (orthview, orthview_4pol, mollview, mollview_4pol) on a pyplot figure.

Images are always made in the linear basis (XX, Re XY, Im XY, YY) and cached, so switching between Stokes I, Stokes
IQUV and the instrumental panels only redraws. Loaded arrays and images are kept in small LRU caches; `forget()`
drops a set's entries before its files are deleted.

pyplot and the postx viewers draw on global figure state, so making and drawing run under one lock.
"""

from __future__ import annotations

import gc
import threading
import time
import warnings
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import h5py
import matplotlib
import numpy as np

matplotlib.use('Agg')  # Figures are drawn in worker threads and sent to the browser, never shown in a window
import matplotlib.pyplot as plt

from mccs_data_qa.calset import CalSet

LOCK = threading.RLock()
N_AA = 2  # Loaded arrays kept: the visibilities are read lazily, so each is small
N_IMG = 16  # Images kept, over every loaded array

PROJECTIONS = {'orth': 'Orthographic', 'healpix': 'HEALPix (Mollweide)'}
# view: (label, postx basis, four panels)
VIEWS = {
    'I': ('Stokes I', 'stokes', False),
    'stokes4': ('Stokes IQUV', 'stokes', True),
    'inst4': ('Instrumental', 'linear', True),
}
N_PIX = (128, 256, 512)
N_SIDE = (32, 64, 128)
GRIDS = {'icrs': 'RA / Dec', 'galactic': 'Galactic', 'altaz': 'Alt / Az'}
CMAPS = ('viridis', 'inferno', 'magma', 'skao', 'gray')
CLIP_PERCENT = (0.5, 99.5)
DEFAULT_MHZ = 160.0

# Figure size in inches per (projection, four panels)
FIGSIZE = {
    ('orth', False): (6.4, 7.0),
    ('orth', True): (9.6, 10.4),
    ('healpix', False): (9.0, 5.8),
    ('healpix', True): (11.0, 7.4),
}

_AA: OrderedDict[tuple, object] = OrderedDict()
_IMG: OrderedDict[tuple, object] = OrderedDict()
_COMPILED: set[str] = set()  # Projections imaged at least once in this process: the first call compiles jax code


@dataclass(frozen=True)
class Settings:
    """What the Imager draws."""

    station: str
    cal_run: str | None = None  # Calibration run folder name, or None for no cal (static flags only)
    f_mhz: float = DEFAULT_MHZ
    projection: str = 'orth'
    view: str = 'I'
    n_pix: int = 256
    n_side: int = 64
    overlay_srcs: bool = False
    grid: str = 'icrs'
    cmap: str = 'viridis'
    clip: bool = True  # Colour scale of each panel from its 0.5th to 99.5th percentile


@dataclass
class Result:
    """What one render drew, for the dialog's caption."""

    station: str
    channel: int
    f_mhz: float
    utc: str
    lst: str
    cal_run: str | None
    n_ant: int
    n_ant_total: int
    seconds: float
    loaded: bool  # The array was loaded from disk for this render
    imaged: bool  # The image was made for this render, not taken from the cache

    @property
    def caption(self) -> str:
        cal = self.cal_run or 'no calibration'
        return (
            f'{self.station} · ch {self.channel} · {self.f_mhz:.3f} MHz · {self.utc} UTC · LST {self.lst} · '
            f'{cal} · {self.n_ant}/{self.n_ant_total} antennas'
        )


@contextmanager
def quiet():
    """Hide numpy's RuntimeWarnings from NaN pixels outside the horizon and astropy's angle formatting."""
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        yield


# --- What a set offers ---


def stations(set_dir: Path) -> dict[str, Path]:
    """{station: UVX file} of a set, in station order."""
    return CalSet(set_dir).uvx_files


def frequencies_mhz(uvx: Path) -> np.ndarray:
    """Channel frequencies of a UVX file in MHz, read without loading any visibilities."""
    return _frequencies(Path(uvx), Path(uvx).stat().st_mtime_ns)


@lru_cache(maxsize=64)
def _frequencies(uvx: Path, mtime: int) -> np.ndarray:
    with h5py.File(uvx, 'r') as h:
        return np.asarray(h['visibilities/coords/frequency'][:], dtype=float) / 1e6


def nearest_channel(freqs: np.ndarray, f_mhz: float) -> int:
    """Index of the channel nearest `f_mhz`."""
    return int(np.argmin(np.abs(np.asarray(freqs) - f_mhz)))


def channel_step(freqs: np.ndarray) -> float:
    """Typical spacing of the channels in MHz (the median), or 1 for a single channel."""
    return float(np.median(np.abs(np.diff(freqs)))) if len(freqs) > 1 else 1.0


def cal_choices(set_dir: Path, station: str) -> list[tuple[str, bool]]:
    """[(calibration run name, whether it has a cal file for `station`)], newest first."""
    return [(r.dir.name, (r.dir / f'{station}.cal').is_file()) for r in CalSet(set_dir).cal_runs]


def default_cal(choices: list[tuple[str, bool]]) -> str | None:
    """The newest calibration run with a cal file for the station, or None."""
    return next((name for name, ok in choices if ok), None)


# --- Loading and imaging ---


def _aa_key(set_dir: Path, station: str, cal_run: str | None) -> tuple:
    uvx = stations(set_dir)[station]
    key = (str(uvx), uvx.stat().st_mtime_ns, None, None)
    if cal_run:
        cal = CalSet(set_dir).cal_path(station, cal_run)
        key = (*key[:2], str(cal), cal.stat().st_mtime_ns)
    return key


def load_aa(set_dir: Path, station: str, cal_run: str | None = None) -> tuple[object, tuple, bool]:
    """A station's ApertureArray with the calibration run's cal applied, from the cache if loaded before.

    Returns:
        (aa, cache key, whether it was loaded from disk now)
    """
    key = _aa_key(set_dir, station, cal_run)
    with LOCK:
        if key in _AA:
            _AA.move_to_end(key)
            return _AA[key], key, False
        aa = CalSet(set_dir).aa(station, cal=cal_run or False)
        _AA[key] = aa
        while len(_AA) > N_AA:
            old, _ = _AA.popitem(last=False)
            for k in [k for k in _IMG if k[0] == old]:
                del _IMG[k]
        return aa, key, True


def stage(set_dir: Path, s: Settings) -> str:
    """What a render of these settings will have to do first: 'load', 'compile', 'image' or 'draw'."""
    try:
        key = _aa_key(set_dir, s.station, s.cal_run)
    except (KeyError, OSError, LookupError):
        return 'load'
    with LOCK:
        aa = _AA.get(key)
        if aa is None:
            return 'load'
        chan = nearest_channel(aa.f.to_value('MHz'), s.f_mhz)
        res = s.n_pix if s.projection == 'orth' else s.n_side
        if (key, chan, s.projection, res) in _IMG:
            return 'draw'
    return 'image' if s.projection in _COMPILED else 'compile'


def make(set_dir: Path, s: Settings) -> tuple[object, object, int, bool, bool]:
    """Make (or take from the cache) the linear-basis image for these settings.

    Returns:
        (aa, image, channel, array loaded now, image made now). The array is left at the image's channel.
    """
    with LOCK:
        aa, key, loaded = load_aa(set_dir, s.station, s.cal_run)
        chan = nearest_channel(aa.f.to_value('MHz'), s.f_mhz)
        aa.set_idx(f=chan, t=0)
        res = s.n_pix if s.projection == 'orth' else s.n_side
        img_key = (key, chan, s.projection, res)
        if img_key in _IMG:
            _IMG.move_to_end(img_key)
            return aa, _IMG[img_key], chan, loaded, False
        # Without a cal file, aa.cal is a unity cal holding the static flags, so 'cal' still drops flagged antennas
        if s.projection == 'orth':
            img = aa.imaging.make_image(n_pix=res, update=False, vis='cal', mode='linear')
        else:
            img = aa.imaging.make_healpix(n_side=res, vis='cal', mode='linear')
        _IMG[img_key] = img
        _COMPILED.add(s.projection)
        while len(_IMG) > N_IMG:
            _IMG.popitem(last=False)
        return aa, img, chan, loaded, True


def title(aa, s: Settings, chan: int) -> str:
    """Figure title: station, frequency, UTC, LST and calibration."""
    t = aa._ws('t')  # The channel's capture time: sweeps have one time per channel
    lst = t.sidereal_time('apparent', longitude=aa.earthloc.lon)
    f = aa.f.to_value('MHz')[chan]
    cal = s.cal_run or 'no calibration'
    return (
        f'{s.station}  ·  {f:.3f} MHz  ·  {t.strftime("%Y-%m-%d %H:%M:%S")} UTC  ·  '
        f'LST {lst.to_string(unit="hourangle", sep=":", precision=0, pad=True)}\n{cal}'
    )


def clip_plane(plane):
    """An image plane clipped at CLIP_PERCENT of its finite pixels, so a bright source doesn't set the scale.

    Keeps the plane's type: a HEALPix plane stays masked with a NaN fill, which healpy greys out.
    """
    a = np.ma.filled(np.ma.asarray(plane, dtype=float), np.nan)
    vals = a[np.isfinite(a)]
    if not vals.size:
        return plane
    lo, hi = np.percentile(vals, CLIP_PERCENT)
    return np.clip(plane, lo, hi) if hi > lo else plane  # NaN pixels stay NaN


def draw(fig, aa, img, s: Settings, chan: int):
    """Draw an image on a pyplot figure with postx's viewer, replacing what was on it."""
    _, mode, four = VIEWS[s.view]
    fig.clf()
    fig.set_size_inches(*FIGSIZE[(s.projection, four)])
    plt.figure(fig)  # The viewer draws on the current figure (reuse_fig=True)
    kw = {'mode': mode, 'overlay_srcs': s.overlay_srcs, 'colorbar': True, 'cmap': s.cmap, 'reuse_fig': True}
    if s.clip:
        kw['sfunc'] = clip_plane  # Applied to each panel on its own
    with quiet():
        head = title(aa, s, chan)
        if s.projection == 'orth':
            kw['overlay_coords'] = s.grid
            if four:
                aa.viewer.orthview_4pol(img, **kw)
                fig.suptitle(head, fontsize=11)
            else:
                aa.viewer.orthview(img, pol_idx=0, title=head, **kw)
        else:
            if four:
                aa.viewer.mollview_4pol(img, **kw)
                for ax in fig.axes:  # healpy fills the figure: leave room for the title
                    p = ax.get_position()
                    ax.set_position([p.x0, p.y0 * 0.9, p.width, p.height * 0.9])
                fig.suptitle(head, fontsize=11)
            else:
                aa.viewer.mollview(img, pol_idx=0, title=head, **kw)


def render(fig, set_dir: Path, s: Settings) -> Result:
    """Make the image for these settings and draw it on `fig`."""
    from ska_ost_low_uv.postx.imaging.aa_imaging import unflagged_antennas

    t0 = time.perf_counter()
    with LOCK, quiet():
        aa, img, chan, loaded, imaged = make(set_dir, s)
        draw(fig, aa, img, s, chan)
        t = aa._ws('t')
        lst = t.sidereal_time('apparent', longitude=aa.earthloc.lon)
        return Result(
            station=s.station,
            channel=chan,
            f_mhz=float(aa.f.to_value('MHz')[chan]),
            utc=t.strftime('%Y-%m-%d %H:%M:%S'),
            lst=lst.to_string(unit='hourangle', sep=':', precision=0, pad=True),
            cal_run=s.cal_run,
            n_ant=int(np.sum(unflagged_antennas(aa))),
            n_ant_total=int(aa.n_ant),
            seconds=time.perf_counter() - t0,
            loaded=loaded,
            imaged=imaged,
        )


def png_bytes(fig, dpi: int = 150) -> bytes:
    """The figure as PNG."""
    with LOCK, quiet(), BytesIO() as buf:
        fig.savefig(buf, format='png', dpi=dpi, bbox_inches='tight')
        return buf.getvalue()


def png_name(set_name: str, s: Settings, f_mhz: float) -> str:
    """Download name of an image, e.g. set_2026-11-27_122_s8-1_160.156MHz_sun-gsm_orth_I.png."""
    cal = s.cal_run or 'nocal'
    return f'{set_name}_{s.station}_{f_mhz:.3f}MHz_{cal}_{s.projection}_{s.view}.png'


def forget(set_dir: Path):
    """Drop a set's loaded arrays and images, closing their UVX files, before the files are deleted."""
    root = Path(set_dir).resolve()
    with LOCK:
        # A set's UVX files are in its top folder; the file itself may be a link to elsewhere
        gone = [k for k in _AA if Path(k[0]).parent.resolve() == root]
        for k in gone:
            del _AA[k]
        for k in [k for k in _IMG if k[0] in gone]:
            del _IMG[k]
    if gone:
        gc.collect()


def clear():
    """Drop every loaded array and image."""
    with LOCK:
        _AA.clear()
        _IMG.clear()
    gc.collect()

