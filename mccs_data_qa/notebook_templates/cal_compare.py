# Notebook template (jupytext percent format), filled in by the report UI's Notebook button: see notebooks.py.

# %% [markdown]
# # Compare calibration runs
# The gains of one station in every calibration run of the set: median amplitude, and each run's amplitude and
# phase relative to a reference run.

# %% tags=["parameters"]
SET_DIR = ''
RUN = None
CAL_RUN = None  # Reference calibration run; None for the newest
STATIONS = []
DB_DIR = None

# %%
import warnings

import matplotlib.pyplot as plt
import numpy as np

from mccs_data_qa.calset import open_set

warnings.filterwarnings('ignore', 'All-NaN slice', RuntimeWarning)  # Channels flagged on every antenna
s = open_set(SET_DIR)
STATION = STATIONS[0] if STATIONS else s.stations[0]  # Change to look at another station
ref_run = s.run(CAL_RUN)
print(f'{STATION}: {len(s.cal_runs)} calibration runs; reference {ref_run.name}')


# %%
def gains(run, pol):
    """(f_mhz, gains (channel, antenna)) of STATION, NaN where flagged."""
    cal = s.cal(STATION, run)
    g = cal.gains.sel(polarization=pol).values.astype(complex)
    g[cal.flags.channel.values] = np.nan
    g[:, cal.flags.antenna.values] = np.nan
    return cal.gains.frequency.values / 1e6, g


fig, axes = plt.subplots(3, 2, figsize=(13, 10), sharex=True)
for j, pol in enumerate(('XX', 'YY')):
    f_ref, g_ref = gains(ref_run, pol)
    for r in s.cal_runs:
        f, g = gains(r, pol)
        axes[0, j].plot(f, np.nanmedian(np.abs(g), axis=1), label=r.name.split('/', 1)[1])
        if r != ref_run and np.array_equal(f, f_ref):
            ratio = g / g_ref
            axes[1, j].plot(f, np.nanmedian(np.abs(ratio), axis=1))
            axes[2, j].plot(f, np.degrees(np.nanmedian(np.angle(ratio), axis=1)))
    axes[0, j].set(title=f'{STATION} {pol}', ylabel='Median |g|', yscale='log')
    axes[1, j].set(ylabel='Median |g / g_ref|')
    axes[2, j].set(ylabel='Median phase(g / g_ref) (deg)', xlabel='Frequency (MHz)')
axes[0, 1].legend(fontsize='small')
plt.tight_layout()
