"""Forward targets: what actually happened over trading days t+1 .. t+H.

    vol    standard deviation of daily returns, annualised (sqrt 252)
    var95  minus the empirical 5th percentile of the H daily returns (a positive daily loss)
    mdd    maximum drawdown of the price path from day t to day t+H, as a positive fraction
    ret    mean daily return, annualised (only for the Black-Litterman experiment)

A target is NaN when any return in the window is missing, when the window runs past the data, or when the
window has stale quotes (more than 20% of days without a price change).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from .features import ANN, STALE_ZERO_SHARE

TARGETS = ("vol", "var95", "mdd", "ret")


def forward_targets(prices: pd.DataFrame, horizon: int, which=TARGETS) -> dict[str, np.ndarray]:
    """Arrays of shape (dates, assets); row t holds the metric of days t+1 .. t+H. Computed one asset at a time
    on strided views, so memory stays at a few arrays of (dates, assets)."""
    p_all = prices.to_numpy(dtype=np.float64)
    r_all = prices.pct_change(fill_method=None).to_numpy(dtype=np.float64)
    n, m = p_all.shape
    out = {name: np.full((n, m), np.nan) for name in which}
    if n <= horizon:
        return out
    with np.errstate(invalid="ignore", divide="ignore"):
        for j in range(m):
            win = sliding_window_view(r_all[1:, j], horizon)               # win[s] = r[s+1 .. s+H]
            ok = np.isfinite(win).all(axis=1) & ((win == 0).mean(axis=1) <= STALE_ZERO_SHARE)
            rows = np.flatnonzero(ok)
            if rows.size == 0:
                continue
            w = win[rows]
            if "vol" in which:
                out["vol"][rows, j] = w.std(axis=1, ddof=1) * np.sqrt(ANN)
            if "var95" in which:
                out["var95"][rows, j] = -np.quantile(w, 0.05, axis=1)
            if "ret" in which:
                out["ret"][rows, j] = w.mean(axis=1) * ANN
            if "mdd" in which:
                path = sliding_window_view(p_all[:, j], horizon + 1)[rows]  # p[s .. s+H]
                rel = path / path[:, :1]
                out["mdd"][rows, j] = (1 - rel / np.maximum.accumulate(rel, axis=1)).max(axis=1)
    return out


def future_returns(returns: np.ndarray, t: int, horizon: int) -> np.ndarray:
    """Daily returns of days t+1 .. t+H for all assets: shape (H, assets)."""
    return returns[t + 1 : t + 1 + horizon]
