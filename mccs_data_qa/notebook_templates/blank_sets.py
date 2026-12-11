# Notebook template (jupytext percent format), filled in by the Browse sets page's Analyse button: see notebooks.py.

# %% [markdown]
# # Blank, several sets
# The picked sets opened, and nothing else.

# %% tags=["parameters"]
SET_DIRS = []  # Set folders, in set order
STATIONS = []  # Stations every set has
DB_DIR = None

# %%
from mccs_data_qa.calset import open_set

sets = [open_set(d) for d in SET_DIRS]
sets  # noqa: B018  (shown in the notebook)
