"""GARCH(1,1) volatility forecast, the second half of risk-v1's volatility forecast (meta.json "garch_blend").

``garch_vol`` computes exactly what the training code's ``risk_model/baselines.garch_vol`` computes: the model's bias
correction and 80% intervals were estimated on the average of LightGBM and this GARCH forecast.
PortfolioManager.ModelTraining/tests/test_service_copies.py compares the two on simulated returns.

``garch_forecast`` also returns the optimiser's convergence flag, which training did not check. The forecast uses the
GARCH value whether or not the fit converged, as in the model's walk-forward test; the flag is only reported (in the
response and the log), so that a forecast resting on an unconverged fit can be seen.
"""

from __future__ import annotations

import warnings

import numpy as np

from .features import ANN

GARCH_YEARS = 10
GARCH_MIN_DAYS = 504


def garch_forecast(r: np.ndarray, horizon: int) -> tuple[float, bool | None]:
    """``garch_vol`` and whether the optimiser reported convergence (None when no fit was made or the fit failed)."""
    from arch import arch_model

    r = r[np.isfinite(r)]
    if r.size < GARCH_MIN_DAYS or np.std(r) == 0:
        return np.nan, None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model = arch_model(100 * r, vol="GARCH", p=1, q=1, mean="Constant", dist="normal", rescale=False)
            fit = model.fit(disp="off", show_warning=False)
            var = fit.forecast(horizon=horizon, reindex=False).variance.to_numpy()[-1]
        value = float(np.sqrt(var.mean() * ANN) / 100)
        converged = bool(fit.convergence_flag == 0)
        return (value if np.isfinite(value) and value > 0 else np.nan), converged
    except Exception:
        return np.nan, None


def garch_vol(r: np.ndarray, horizon: int) -> float:
    """Annualised volatility forecast: sqrt of the mean GARCH(1,1) variance over the next `horizon` days."""
    return garch_forecast(r, horizon)[0]
