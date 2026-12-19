"""Corrections estimated only from past forecasts whose target window has already ended (t' + H <= t),
over the last 5 years. Applied after the walk-forward, date by date in time order, so nothing from the future
enters a forecast.

    bias correction   a model trained on ln(vol) forecasts the median, not the mean: vol * exp(s^2 / 2), with s^2 the
                      variance of past log errors
    VaR scaling k_t   VaR * k_t, with k_t chosen so that on past forecasts exactly 5% of days broke the VaR
    80% intervals     forecast * [10th, 90th percentile of past actual / forecast]
"""
from __future__ import annotations

import numpy as np
import pandas as pd

YEARS = 5
MIN_DATES = 12            # fewer matured past decision dates than this: no correction yet (factor 1)
ANN_DAYS = 252


def future_matrix(df: pd.DataFrame, returns: np.ndarray, asset_index: dict[str, int], horizon: int) -> np.ndarray:
    """(records, H) daily returns over each record's target window."""
    t = df["t"].to_numpy()
    j = df["asset"].map(asset_index).to_numpy()
    idx = t[:, None] + np.arange(1, horizon + 1)[None, :]
    return returns[idx, j[:, None]]


def _pools(df: pd.DataFrame, horizon: int, years: int):
    """Yield (t, rows of that date, rows of the pool of matured past forecasts, number of pool dates)."""
    t_all = df["t"].to_numpy()
    for t in np.unique(t_all):
        now = np.flatnonzero(t_all == t)
        pool = np.flatnonzero((t_all + horizon <= t) & (t_all >= t - years * ANN_DAYS))
        yield t, now, pool, len(np.unique(t_all[pool]))


def calibrate(df: pd.DataFrame, future: np.ndarray, horizon: int, logvol_cols: list[str], var_cols: list[str],
              years: int = YEARS, min_dates: int = MIN_DATES) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Adds <col>_cal for bias-corrected log-volatility models and k-scaled VaR models. Returns (df, factors).

    `future` must be future_matrix(df, ...) for this same df (same row order)."""
    df = df.copy()
    y_vol = df["y_vol"].to_numpy()
    factors = []
    out = {f"{c}_cal": np.full(len(df), np.nan) for c in logvol_cols + var_cols}
    for t, now, pool, n_dates in _pools(df, horizon, years):
        row = {"t": int(t), "date": df.loc[now[0], "date"], "pool_dates": n_dates}
        for c in logvol_cols:
            f = df[c].to_numpy()
            s2 = 0.0
            if n_dates >= min_dates:
                e = np.log(y_vol[pool]) - np.log(f[pool])
                e = e[np.isfinite(e)]
                s2 = float(np.var(e, ddof=1)) if e.size > 10 else 0.0
            out[f"{c}_cal"][now] = f[now] * np.exp(s2 / 2)
            row[f"s2__{c}"] = s2
        for c in var_cols:
            f = df[c].to_numpy()
            k = 1.0
            if n_dates >= min_dates:
                z = -future[pool] / f[pool][:, None]
                z = z[np.isfinite(z)]
                k = float(np.quantile(z, 0.95)) if z.size > 100 else 1.0
            out[f"{c}_cal"][now] = f[now] * k
            row[f"k__{c}"] = k
        factors.append(row)
    for name, values in out.items():
        df[name] = values
    return df, pd.DataFrame(factors)


def add_blend(df: pd.DataFrame, model_col: str, garch_col: str = "vol_garch") -> str:
    """Average of a volatility model and GARCH (falls back to the model where GARCH did not converge)."""
    name = f"{model_col}_garch"
    g = df[garch_col] if garch_col in df else np.nan
    df[name] = np.where(np.isfinite(g), (df[model_col] + g) / 2, df[model_col])
    return name


def add_intervals(df: pd.DataFrame, col: str, target: str, horizon: int, years: int = YEARS,
                  min_dates: int = MIN_DATES, level: float = 0.80) -> pd.DataFrame:
    """<col>_lo / <col>_hi from the ratio actual / forecast on matured past forecasts. Returns the factors."""
    lo_q, hi_q = (1 - level) / 2, 1 - (1 - level) / 2
    f = df[col].to_numpy()
    y = df[f"y_{target}"].to_numpy()
    lo, hi = np.full(len(df), np.nan), np.full(len(df), np.nan)
    rows = []
    for t, now, pool, n_dates in _pools(df, horizon, years):
        if n_dates < min_dates:
            continue
        ratio = y[pool] / f[pool]
        ratio = ratio[np.isfinite(ratio)]
        if ratio.size < 50:
            continue
        a, b = np.quantile(ratio, [lo_q, hi_q])
        lo[now], hi[now] = f[now] * a, f[now] * b
        rows.append({"t": int(t), "lo_ratio": float(a), "hi_ratio": float(b)})
    df[f"{col}_lo"], df[f"{col}_hi"] = lo, hi
    return pd.DataFrame(rows)
