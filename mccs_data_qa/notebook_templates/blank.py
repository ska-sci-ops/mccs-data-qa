# Notebook template (jupytext percent format), filled in by the report UI's Notebook button: see notebooks.py.

# %% [markdown]
# # Blank
# The set loaded and nothing else: a starting point for your own analysis.

# %% tags=["parameters"]
SET_DIR = ''
RUN = None
CAL_RUN = None
STATIONS = []
DB_DIR = None

# %%
from mccs_data_qa.calset import open_set

s = open_set(SET_DIR)
s  # noqa: B018  (shown in the notebook)

# %% [markdown]
# `s.runs()`, `s.run(name)`, `s.cal(station, run)`, `s.cals(run)`, `s.delay_fits(run)`, `s.diagnose(table)`,
# `s.sensitivity()`, `s.station_data(station)` and `s.aa(station, cal=True)`: see `help(s)`.

# %%
