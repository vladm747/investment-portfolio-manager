"""The math service carries copies of two pieces of this code; they must compute the same, or the service no longer
forecasts the way the model was tested (see PortfolioManager.MathModule/app/forecast).

features.py is the same file. The service's GARCH also reports the optimiser's convergence flag, so its source differs;
it is checked on simulated returns instead, for exactly the same numbers."""
import ast
import importlib
import sys
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parents[1]
SERVICE_ROOT = HERE.parent / "PortfolioManager.MathModule"
SERVICE = SERVICE_ROOT / "app" / "forecast"
sys.path.insert(0, str(HERE))

from risk_model.baselines import garch_vol  # noqa: E402


def after_docstring(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    body = ast.parse(text).body
    first_line = body[1].lineno if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) else 1
    return "\n".join(text.splitlines()[first_line - 1 :])


def test_features_are_the_same_code():
    assert after_docstring(SERVICE / "features.py") == after_docstring(HERE / "risk_model" / "features.py")


def service_garch():
    sys.path.insert(0, str(SERVICE_ROOT))
    try:
        return importlib.import_module("app.forecast.garch")
    finally:
        sys.path.remove(str(SERVICE_ROOT))


def simulated_returns(days: int, seed: int) -> np.ndarray:
    """GARCH(1,1) daily returns with a fat-tailed shock, about 25% a year."""
    rng = np.random.default_rng(seed)
    omega, alpha, beta = 2e-6, 0.08, 0.90
    var, out = omega / (1 - alpha - beta), np.empty(days)
    for t in range(days):
        out[t] = 2e-4 + np.sqrt(var) * rng.standard_t(6) / np.sqrt(1.5)
        var = omega + alpha * (out[t] - 2e-4) ** 2 + beta * var
    return out


@pytest.mark.parametrize(
    ("days", "seed", "horizon"),
    [(2520, 1, 63), (2520, 2, 21), (700, 3, 63), (504, 4, 63), (503, 5, 63)],
)
def test_garch_gives_the_same_numbers(days, seed, horizon):
    r = simulated_returns(days, seed)
    r[::97] = np.nan  # missing days are dropped by both
    service = service_garch()

    value, converged = service.garch_forecast(r, horizon)

    expected = garch_vol(r, horizon)
    if days - r[::97].size < 504:  # fewer than 504 returns left: no value in either
        assert np.isnan(expected) and np.isnan(value) and converged is None
    else:
        assert value == expected  # the same arithmetic, so the same bits
        assert isinstance(converged, bool)
        assert service.garch_vol(r, horizon) == expected


def test_returns_without_variance_give_no_garch_value_in_either():
    r = np.zeros(800)
    value, converged = service_garch().garch_forecast(r, 63)

    assert np.isnan(garch_vol(r, 63)) and np.isnan(value) and converged is None
