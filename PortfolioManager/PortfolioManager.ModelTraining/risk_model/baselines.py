"""Estimates the model is compared with, all computed from data up to and including day t.

    vol_system   sample volatility over all history up to t (what the system shows: quantstats on the whole
                 history; the system starts its history in 2010-07, before 2010 we use everything from 1990)
    vol_252      sample volatility over the last 252 days
    vol_ewma     EWMA volatility, lambda 0.94 (RiskMetrics)
    vol_garch    GARCH(1,1) fitted on the last 10 years, mean variance forecast over the next H days
    var_system   parametric VaR 95% over all history: -(mean + z_0.05 * sd), as quantstats.value_at_risk
    var_hist252  historical VaR 95% over the last 252 days
    mdd_hist     maximum drawdown over the last H days (same window length as the target)
    mdd_system   maximum drawdown over all history (what the system shows; not comparable, reported only)
"""
from __future__ import annotations

import warnings

import numpy as np
from scipy import stats

from .features import ANN

Z05 = stats.norm.ppf(0.05)
GARCH_YEARS = 10
GARCH_MIN_DAYS = 504


def classical(t: int, cols: np.ndarray, returns: np.ndarray, prices: np.ndarray, feats: dict, horizon: int) -> dict:
    """All non-GARCH baselines for the assets in `cols` at day t. returns/prices: (dates, assets) arrays."""
    hist = returns[1 : t + 1, cols]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        mean = np.nanmean(hist, axis=0)
        sd = np.nanstd(hist, axis=0, ddof=1)
        last = returns[t - 251 : t + 1, cols]
        var_h = -np.nanquantile(last, 0.05, axis=0)
        var_h[np.isnan(last).sum(axis=0) > 0] = np.nan
        p = prices[: t + 1, cols]
        run_max = np.fmax.accumulate(p, axis=0)
        mdd_sys = np.nanmax(1 - p / run_max, axis=0)
        win = prices[t - horizon : t + 1, cols]
        rel = win / win[:1]
        mdd_h = (1 - rel / np.maximum.accumulate(rel, axis=0)).max(axis=0)
    return {
        "vol_system": sd * np.sqrt(ANN),
        "vol_252": feats["vol_252"][t, cols].astype(float),
        "vol_ewma": feats["ewma_vol"][t, cols].astype(float),
        "var_system": -(mean + Z05 * sd),
        "var_hist252": var_h,
        "mdd_hist": mdd_h,
        "mdd_system": mdd_sys,
    }


def garch_vol(r: np.ndarray, horizon: int) -> float:
    """Annualised volatility forecast: sqrt of the mean GARCH(1,1) variance over the next `horizon` days."""
    from arch import arch_model

    r = r[np.isfinite(r)]
    if r.size < GARCH_MIN_DAYS or np.std(r) == 0:
        return np.nan
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model = arch_model(100 * r, vol="GARCH", p=1, q=1, mean="Constant", dist="normal", rescale=False)
            fit = model.fit(disp="off", show_warning=False)
            var = fit.forecast(horizon=horizon, reindex=False).variance.to_numpy()[-1]
        value = float(np.sqrt(var.mean() * ANN) / 100)
        return value if np.isfinite(value) and value > 0 else np.nan
    except Exception:
        return np.nan


def garch_all(t: int, cols: np.ndarray, returns: np.ndarray, horizon: int, n_jobs: int = -1) -> np.ndarray:
    window = returns[max(1, t + 1 - GARCH_YEARS * ANN) : t + 1, cols]
    if n_jobs == 1:
        return np.array([garch_vol(window[:, k], horizon) for k in range(len(cols))])
    from joblib import Parallel, delayed

    return np.array(Parallel(n_jobs=n_jobs, prefer="processes")(
        delayed(garch_vol)(window[:, k], horizon) for k in range(len(cols))
    ))
