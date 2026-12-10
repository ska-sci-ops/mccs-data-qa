# Notebook template (jupytext percent format), filled in by the report UI's Notebook button: see notebooks.py.

# %% [markdown]
# # Set overview
# The set's observations and report runs, the gains of a calibration run on every station, and Diagnose's
# failures.

# %% tags=["parameters"]
SET_DIR = ''
RUN = None  # Report run shown in the UI, '<task>' or '<task>/<run>'
CAL_RUN = None  # Calibration run name; None for the newest
STATIONS = []
DB_DIR = None

# %%
import warnings

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from mccs_data_qa.calset import open_set

warnings.filterwarnings('ignore', 'All-NaN slice', RuntimeWarning)  # Channels flagged on every antenna
s = open_set(SET_DIR)
s  # noqa: B018  (shown in the notebook)

# %%
s.details()

# %% [markdown]
# ## Report runs

# %%
pd.DataFrame(
    [
        {'run': r.name, 'ok': r.ok, 'qa': r.qa.get('status'), 'started': pd.to_datetime(r.started, unit='s')}
        for r in s.runs()
    ]
)

# %% [markdown]
# ## Gains of a calibration run
# Median gain amplitude over the unflagged antennas, per station; flagged channels left out.

# %%
cal_run = s.run(CAL_RUN)
cals = s.cals(cal_run)
fig, axes = plt.subplots(1, 2, figsize=(13, 4), sharey=True)
for station, cal in cals.items():
    f_mhz = cal.gains.frequency.values / 1e6
    good = ~cal.flags.antenna.values
    for ax, pol in zip(axes, ('XX', 'YY')):
        amp = np.abs(cal.gains.sel(polarization=pol).values[:, good])
        amp[cal.flags.channel.values] = np.nan
        ax.plot(f_mhz, np.nanmedian(amp, axis=1), label=station)
        ax.set(title=f'{pol}, {cal_run.name}', xlabel='Frequency (MHz)', yscale='log')
axes[0].set_ylabel('Median |g|')
axes[1].legend(fontsize='small')
plt.tight_layout()

# %% [markdown]
# ## Diagnose's failures

# %%
try:
    issues = s.diagnose('issues')
except (LookupError, FileNotFoundError) as err:
    print(f'No diagnose run: {err}')
else:
    display(issues.groupby(['station', 'check']).size().unstack(fill_value=0))  # noqa: F821  (IPython)
    display(issues)  # noqa: F821
