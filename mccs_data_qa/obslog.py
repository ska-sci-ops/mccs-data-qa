"""obslog.py: The observation log, `<db>/latest.parquet`: one row per observation mccs-spider found.

Read and written here only, so the spider, mccs-analyse and the report UI agree on the file. A `latest.csv` from before
the log moved to Parquet is still read (by latest()), until the next mccs-spider or mccs-analyse writes the Parquet.
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pyarrow as pa

NAME = 'latest.parquet'
# pb-ids are numeric strings: read from a CSV as str or they come back as floats ('1.79e+12')
CSV_DTYPE = {'pb-id': str, 'pb_id': str}


def latest(db: str | Path) -> Path:
    """The log in a database folder: latest.parquet, else the old latest.csv if only that is there, else where
    latest.parquet will be written."""
    p = Path(db) / NAME
    old = p.with_suffix('.csv')
    return old if old.exists() and not p.exists() else p


def read(path: str | Path, columns: list[str] | None = None, **csv_kw) -> pd.DataFrame:
    """The log (only `columns`, if given); csv_kw go to pd.read_csv when `path` is an old latest.csv."""
    if Path(path).suffix == '.csv':
        return pd.read_csv(path, usecols=columns, **{'dtype': CSV_DTYPE, 'low_memory': False} | csv_kw)
    return pd.read_parquet(path, columns=columns)


def write(df: pd.DataFrame, path: str | Path):
    """Write the log as Parquet. Written beside it, then swapped in, so the report UI (which polls the file) never
    reads it half-written."""
    df = df.copy()
    for c in df.columns[df.dtypes == object]:
        try:
            pa.array(df[c])
        except (pa.ArrowInvalid, pa.ArrowTypeError):  # Mixed types, e.g. numbers and text: keep them as text
            df[c] = df[c].where(df[c].isna(), df[c].astype(str))
    tmp = f'{path}.tmp'
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)
