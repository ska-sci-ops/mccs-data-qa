"""Cut one station of a real set down to a small sweep, for tests/test_real_sweep.py.

Keeps a few channels spread across the band at one timestep, so the tests run the real ApertureArray,
calibration and delay fit code instead of fakes. Only commit data cleared as Unrestricted.

Run where the set is, then copy the output to tests/data/sweep.uvx:
    uv run python tests/make_fixture.py <set>/<eb>_s8-1.uvx sweep.uvx
"""

import argparse
import dataclasses

import numpy as np

from ska_ost_low_uv.io import read_uvx, write_uvx
from ska_ost_low_uv.postx import ApertureArray


def cut(uv, n_chan: int = 8, step: int = 4, i_time: int | None = None):
    """The UVX at n_chan channels, every step-th, from the middle of the band, at one timestep (default: the middle).

    A short block, not channels spread over the band: delay fit aliases beyond c / (2 * channel spacing), which
    for 8 channels across 50-350 MHz is only a few ns.
    """
    i_time = uv.data.sizes['time'] // 2 if i_time is None else i_time
    start = max(0, (uv.data.sizes['frequency'] - (n_chan - 1) * step) // 2)
    # Slices, as h5py allows only one list index
    data = uv.data.isel(time=slice(i_time, i_time + 1), frequency=slice(start, start + n_chan * step, step)).load()
    return dataclasses.replace(uv, data=data, timestamps=uv.timestamps[i_time : i_time + 1])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('infile', help='UVX station sweep')
    p.add_argument('outfile')
    p.add_argument('--channels', type=int, default=8, help='Channels to keep (default: 8)')
    p.add_argument('--step', type=int, default=4, help='Keep every step-th channel (default: 4)')
    p.add_argument('--time', type=int, default=None, help='Timestep index to keep (default: the middle one)')
    p.add_argument(
        '--quantise', type=float, default=0.5, help='write_uvx quantise step, 0 for lossless (default: 0.5)'
    )
    args = p.parse_args()

    uv = cut(read_uvx(args.infile), args.channels, args.step, args.time)
    # The tests calibrate on the Sun, so it must be up at every kept channel
    aa = ApertureArray(uv)
    alt = aa.coords.get_alt_az(aa.coords.get_sun()).alt.deg
    if np.min(alt) <= 10:
        p.error(f'Sun at {np.min(alt):.0f} deg, too low to calibrate on: pick a daytime set or --time')
    try:
        write_uvx(uv, args.outfile, quantise=args.quantise or None)
    except ValueError as err:  # No channel spacing or integration time to quantise with
        print(f'Not quantised ({err}), writing lossless')
        write_uvx(uv, args.outfile)
    f = uv.data.frequency.values / 1e6
    print(f'Wrote {args.outfile}: {uv.name}, {len(f)} channels {f.min():.1f}-{f.max():.1f} MHz, Sun at {np.min(alt):.0f} deg')


if __name__ == '__main__':
    main()
