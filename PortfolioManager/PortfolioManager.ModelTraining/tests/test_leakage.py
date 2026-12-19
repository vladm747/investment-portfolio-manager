"""Leak tests: nothing from after day t may reach a feature or a training sample used on day t.

Run: python -m pytest -q tests     (no network, no downloaded data needed)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from risk_model.features import BASE_FEATURES, compute_features  # noqa: E402
from risk_model.targets import forward_targets  # noqa: E402
from risk_model.walkforward import training_rows  # noqa: E402

H = 63


def random_prices(n=900, m=4, seed=0):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2000-01-03", periods=n)
    r = rng.normal(0.0003, 0.015, size=(n, m))
    prices = pd.DataFrame(100 * np.exp(np.cumsum(r, axis=0)), index=dates, columns=[f"S{i}" for i in range(m)])
    index = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0002, 0.01, n))), index=dates)
    vix = pd.Series(rng.uniform(10, 40, n), index=dates)
    return prices, index, vix


def test_features_on_day_t_ignore_later_prices():
    prices, index, vix = random_prices()
    t = 700
    before = compute_features(prices, index, vix)
    changed_p, changed_i, changed_v = prices.copy(), index.copy(), vix.copy()
    changed_p.iloc[t + 1:] *= 3.0                       # a crash or a rally after day t
    changed_i.iloc[t + 1:] *= 0.5
    changed_v.iloc[t + 1:] = 80
    after = compute_features(changed_p, changed_i, changed_v)
    for name in BASE_FEATURES + ["vix"]:
        a = before[name].iloc[: t + 1].to_numpy()
        b = after[name].iloc[: t + 1].to_numpy()
        assert np.allclose(a, b, equal_nan=True), f"feature {name} on day {t} depends on later prices"
    assert np.isfinite(before["ret_252"].iloc[t]).all()


def test_last_training_sample_has_ended_before_decision():
    for t in (400, 401, 777, 2000):
        rows = training_rows(t, first_ok=260, horizon=H, sample_step=5)
        assert rows.size == 0 or rows.max() + H <= t, "a training target window runs past the decision date"
        later = training_rows(t + 21, first_ok=260, horizon=H, sample_step=5)
        assert set(rows) <= set(later), "the training grid must only grow over time"


def test_targets_use_exactly_days_t_plus_1_to_t_plus_h():
    prices, _, _ = random_prices(n=400, m=2, seed=1)
    t = 100
    base = forward_targets(prices, H, ("vol", "var95", "mdd"))
    later = prices.copy()
    later.iloc[t + H + 1:] *= 2.0                        # outside the window: no effect
    same = forward_targets(later, H, ("vol", "var95", "mdd"))
    inside = prices.copy()
    inside.iloc[t + H:] *= 0.7                           # the last day of the window: must change the target
    moved = forward_targets(inside, H, ("vol", "var95", "mdd"))
    for k in ("vol", "var95", "mdd"):
        assert np.allclose(base[k][t], same[k][t]), f"target {k} uses a day after t+H"
        assert not np.allclose(base[k][t, 0], moved[k][t, 0]), f"target {k} misses day t+H"
    earlier = prices.copy()
    earlier.iloc[: t] *= 1.5                             # before day t: no effect on returns of t+1..t+H
    unchanged = forward_targets(earlier, H, ("vol", "var95", "mdd"))
    for k in ("vol", "var95", "mdd"):
        assert np.allclose(base[k][t], unchanged[k][t]), f"target {k} uses a day before t"
