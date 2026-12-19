"""Load a saved model (LightGBM text files + meta.json) and forecast risk for stocks or a portfolio.

This is the logic the service will run behind POST /v1/forecast; here it checks the saved model end to end.

    model = RiskModel("models/risk-v1")
    model.forecast_portfolio(stock_prices, {"AAPL": 0.5, "KO": 0.5}, index_close)
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .baselines import GARCH_YEARS, garch_vol
from .features import ANN, compute_features


class RiskModel:
    def __init__(self, model_dir: str | Path):
        import lightgbm as lgb

        self.dir = Path(model_dir)
        self.meta = json.loads((self.dir / "meta.json").read_text(encoding="utf-8"))
        self.features = self.meta["features"]
        self.horizon = int(self.meta["horizon_days"])
        self.boosters = {t: lgb.Booster(model_file=str(self.dir / self.meta[t]["file"])) for t in ("vol", "var95", "mdd")}

    def _last_features(self, prices: pd.DataFrame, index_close: pd.Series, vix: pd.Series | None) -> pd.DataFrame:
        feats = compute_features(prices, index_close, vix if self.meta["use_vix"] else None)
        return pd.DataFrame({f: feats[f].iloc[-1] for f in self.features})

    def forecast(self, prices: pd.DataFrame, index_close: pd.Series, vix: pd.Series | None = None) -> pd.DataFrame:
        """prices: dates x assets (at least 253 days, ending on the forecast date). One row per asset."""
        X = self._last_features(prices, index_close, vix)
        ok = X.notna().all(axis=1)
        out = pd.DataFrame(index=X.index)
        raw = {t: pd.Series(np.nan, index=X.index) for t in self.boosters}
        if ok.any():
            for t, booster in self.boosters.items():
                raw[t][ok] = booster.predict(X.loc[ok, self.features].to_numpy(dtype=np.float64))
        m = self.meta
        vol = np.exp(raw["vol"]) * np.exp(m["vol"]["bias_s2"] / 2) if m["vol"]["objective"] == "log" else raw["vol"]
        if m["vol"]["garch_blend"]:
            returns = prices.pct_change(fill_method=None).to_numpy()[-GARCH_YEARS * ANN:]
            g = np.array([garch_vol(returns[:, k], self.horizon) for k in range(prices.shape[1])])
            vol = pd.Series(np.where(np.isfinite(g), (vol.to_numpy() + g) / 2, vol.to_numpy()), index=X.index)
        if m["var95"]["method"] == "target":
            var = np.maximum(raw["var95"], 1e-6) * m["var95"]["k"]
        else:
            var = np.maximum(-raw["var95"], 1e-6)
        out["vol"], out["var95"], out["mdd"] = vol, var, np.maximum(raw["mdd"], 1e-6)
        for t in ("vol", "var95", "mdd"):
            ratios = m.get("intervals_80", {}).get(t)
            if ratios:
                out[f"{t}_lo"], out[f"{t}_hi"] = out[t] * ratios[0], out[t] * ratios[1]
        dom = m["feature_domain"]
        out["out_of_domain"] = [
            bool(any(not (dom[f]["min"] <= X.loc[a, f] <= dom[f]["max"]) for f in self.features if pd.notna(X.loc[a, f])))
            for a in X.index
        ]
        out["features_ok"] = ok
        return out

    def forecast_portfolio(self, stock_prices: pd.DataFrame, weights: dict[str, float], index_close: pd.Series,
                           vix: pd.Series | None = None) -> pd.DataFrame:
        """Forecast for each stock and for the portfolio (daily rebalanced to `weights`, as the system values it)."""
        w = pd.Series(weights, dtype=float)
        w = w / w.sum()
        px = stock_prices[w.index].dropna()
        r = px.pct_change(fill_method=None).iloc[1:]
        pf = pd.Series(np.concatenate([[1.0], np.cumprod(1 + r.to_numpy() @ w.to_numpy())]), index=px.index, name="PORTFOLIO")
        frame = pd.concat([px, pf], axis=1)
        return self.forecast(frame, index_close.reindex(frame.index), None if vix is None else vix.reindex(frame.index))
