# Notebook template (jupytext percent format), filled in by the Browse sets page's Analyse button: see notebooks.py.

# %% [markdown]
# # Compare sets
# The picked sets side by side: their observations, QA and report runs, the gains of one station in each set's
# newest calibration run, and Diagnose's findings per set.

# %% tags=["parameters"]
SET_DIRS = []  # Set folders, in set order
STATIONS = []  # Stations every set has
DB_DIR = None  # Folder holding set_tags.json and diagnose/

# %%
import warnings

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from mccs_data_qa.calset import diagnose_trends, open_set

warnings.filterwarnings('ignore', 'All-NaN slice', RuntimeWarning)  # Channels flagged on every antenna
sets = [open_set(d) for d in SET_DIRS]
print(f'{len(sets)} sets; stations in all of them: {STATIONS}')


# %%
def summary(s):
    """One row about a set: when, QA and its calibration runs."""
    d = s.details()
    first = d.iloc[0] if len(d) else {}
    cal = s.cal_runs
    return {
        'set': s.name,
        'date (UTC)': str(first.get('Date (UTC)', ''))[:10],
        'LST (h)': first.get('LST (hr)'),
        'day/night': first.get('Day/Night (AWST)'),
        'stations': len(s.stations),
        'QA': s.qa.get('status'),
        'tags': ' '.join(f'#{t}' for t in s.tags(DB_DIR)) if DB_DIR else '',
        'cal runs': len(cal),
        'newest cal run': cal[0].name.split('/', 1)[1] if cal else None,
    }


pd.DataFrame([summary(s) for s in sets]).set_index('set')

# %% [markdown]
# ## Gains of one station, per set
# Median gain amplitude over the unflagged antennas, from each set's newest calibration run; flagged channels left
# out. The lower row is each set's median relative to the first set with a calibration run.

# %%
STATION = STATIONS[0] if STATIONS else sets[0].stations[0]  # Change to look at another station


def gains(s, pol):
    """(f_mhz, gains (channel, antenna)) of STATION in the set's newest calibration run, NaN where flagged."""
    cal = s.cal(STATION)
    g = cal.gains.sel(polarization=pol).values.astype(complex)
    g[cal.flags.channel.values] = np.nan
    g[:, cal.flags.antenna.values] = np.nan
    return cal.gains.frequency.values / 1e6, g


fig, axes = plt.subplots(2, 2, figsize=(13, 7), sharex=True)
colors = dict(zip([s.name for s in sets], plt.rcParams['axes.prop_cycle'].by_key()['color'] * len(sets)))
for j, pol in enumerate(('XX', 'YY')):
    ref = None
    for s in sets:
        try:
            f, g = gains(s, pol)
        except (LookupError, FileNotFoundError) as err:
            print(f'{s.name}: {err}') if j == 0 else None
            continue
        med = np.nanmedian(np.abs(g), axis=1)
        axes[0, j].plot(f, med, color=colors[s.name], label=s.name)
        if ref is None:
            ref = (f, med)
        elif np.array_equal(f, ref[0]):
            axes[1, j].plot(f, med / ref[1], color=colors[s.name])
    axes[0, j].set(title=f'{STATION} {pol}', ylabel='Median |g|', yscale='log')
    axes[1, j].set(ylabel='Median |g| / first set', xlabel='Frequency (MHz)')
axes[0, 1].legend(fontsize='small')
plt.tight_layout()

# %% [markdown]
# ## Diagnose's findings per set
# Antenna-pols Diagnose flagged, per set and check, from each set's diagnose run (its issues.csv).

# %%
issues = []
for s in sets:
    try:
        issues.append(s.diagnose('issues').assign(set=s.name))
    except (LookupError, FileNotFoundError) as err:
        print(f'{s.name}: {err}')
if issues:
    issues = pd.concat(issues, ignore_index=True)
    display(issues.groupby(['set', 'check']).size().unstack(fill_value=0))  # noqa: F821  (IPython)
    display(issues.groupby(['set', 'station']).size().unstack(fill_value=0))  # noqa: F821

# %% [markdown]
# ## Diagnose's measured values across the sets
# From the database's diagnose tables (DB_DIR/diagnose/antennas), when they hold these sets: failed antenna-pols
# (grade 2) per set and check.

# %%
try:
    df = diagnose_trends(DB_DIR, sets=[s.name for s in sets]) if DB_DIR else None
except FileNotFoundError as err:
    print(err)
    df = None
if df is not None:
    grades = [c for c in df.columns if c.startswith('grade_')]
    fails = (df[grades] == 2).groupby(df['set']).sum().rename(columns=lambda c: c.removeprefix('grade_'))
    display(fails)  # noqa: F821
