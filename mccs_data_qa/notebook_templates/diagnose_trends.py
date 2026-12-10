# Notebook template (jupytext percent format), filled in by the report UI's Notebook button: see notebooks.py.

# %% [markdown]
# # Diagnose trends across sets
# Diagnose's per-antenna tables of every set in the database folder: failures per set and check, and one
# measured value of this set's stations over time.

# %% tags=["parameters"]
SET_DIR = ''
RUN = None
CAL_RUN = None
STATIONS = []
DB_DIR = None  # Folder holding diagnose/antennas/<set>.parquet

# %%
from pathlib import Path

import matplotlib.pyplot as plt

from mccs_data_qa.calset import diagnose_trends

df = diagnose_trends(DB_DIR)
this_set = Path(SET_DIR).name
grades = [c for c in df.columns if c.startswith('grade_')]
print(f'{df["set"].nunique()} sets, {len(df)} rows; checks: {[g.removeprefix("grade_") for g in grades]}')

# %% [markdown]
# ## Failed antenna-pols per set and check

# %%
fails = (df[grades] == 2).groupby(df['set']).sum().rename(columns=lambda c: c.removeprefix('grade_'))
fails  # noqa: B018  (shown in the notebook)

# %% [markdown]
# ## One measured value over time, for this set's stations
# Set VALUE to any measured column; each line is one antenna.

# %%
VALUE = 'bp_level_dex'
for station in sorted(set(STATIONS) & set(df['station'])):
    for pol in ('X', 'Y'):
        sel = df.query('station == @station and pol == @pol')
        if VALUE not in sel or sel[VALUE].isna().all():
            continue
        ax = sel.pivot_table(VALUE, 'obs_utc_start', 'antenna').plot(legend=False, figsize=(10, 3), alpha=0.5)
        this = sel.loc[sel['set'] == this_set, 'obs_utc_start']
        if len(this):
            ax.axvline(this.iloc[0], color='k', ls='--', label=this_set)
        ax.set(title=f'{station} {pol}: {VALUE}', ylabel=VALUE)
        plt.show()
