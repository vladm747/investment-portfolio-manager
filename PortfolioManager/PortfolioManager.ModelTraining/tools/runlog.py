"""Reading the run log written by tools/export_run.py."""
from __future__ import annotations

from pathlib import Path

import pandas as pd


def read_forecasts(run: Path) -> pd.DataFrame:
    """forecasts.csv.gz with its breach strings kept as text.

    A breach string (hits_*) has one character per day of the target window, e.g. '0001000...'. Left to type
    inference, pandas 3 reads a string of digits as a Python integer, which drops the leading zeros, so those
    columns are read as str explicitly."""
    path = run / "test" / "forecasts.csv.gz"
    hits = [c for c in pd.read_csv(path, nrows=0).columns if c.startswith("hits_")]
    return pd.read_csv(path, parse_dates=["date"], low_memory=False, dtype={c: str for c in hits})
