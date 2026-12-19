"""Load the per-ticker price files and build the asset panel the model is trained on.

Assets are of three kinds:
    stock       the 50 stocks from tickers.csv
    train_pf    synthetic portfolios used in training (seed 11)
    test_pf     synthetic portfolios kept out of training and used only for evaluation (seed 12)

A synthetic portfolio holds 2-15 stocks with Dirichlet(1) weights and is rebalanced daily, which is how the
system values a user's current portfolio. Its daily return is sum_i w_i r_i; its "price" is the cumulative
product, so it goes through exactly the same features and targets as a stock.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

TRAIN_PF_SEED = 11
TEST_PF_SEED = 12
PF_MIN_STOCKS, PF_MAX_STOCKS = 2, 15


def file_name(symbol: str) -> str:
    return f"INDEX_{symbol[1:]}.csv" if symbol.startswith("^") else f"{symbol}.csv"


def read_close(prices_dir: Path, symbol: str) -> pd.Series:
    path = Path(prices_dir) / file_name(symbol)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run download_yahoo.py first")
    frame = pd.read_csv(path, index_col="Date", parse_dates=["Date"])
    close = frame["Close"].astype(float)
    close = close[~close.index.duplicated(keep="last")].sort_index()
    return close.rename(symbol)


@dataclass
class Universe:
    prices: pd.DataFrame                  # dates x assets (stocks + synthetic portfolios), NaN before an asset exists
    kinds: pd.Series                      # asset -> "stock" | "train_pf" | "test_pf"
    index_close: pd.Series                # ^GSPC on the same dates (market features)
    vix: pd.Series | None                 # ^VIX on the same dates, or None
    benchmark: pd.Series | None           # ^SP500TR on the same dates, or None
    sectors: dict[str, str] = field(default_factory=dict)
    pilot20: list[str] = field(default_factory=list)
    portfolio_weights: dict[str, dict[str, float]] = field(default_factory=dict)
    data_fingerprint: str = ""

    @property
    def stocks(self) -> list[str]:
        return list(self.kinds.index[self.kinds == "stock"])

    def assets_of(self, *kinds: str) -> list[str]:
        return list(self.kinds.index[self.kinds.isin(kinds)])


def synthetic_portfolios(stock_returns: pd.DataFrame, n: int, seed: int, prefix: str):
    """n fixed portfolios of 2-15 stocks with Dirichlet(1) weights, rebalanced daily.

    Returns (prices, weights). A portfolio starts on the first day all its stocks have a return.
    """
    rng = np.random.default_rng(seed)
    names = list(stock_returns.columns)
    values = stock_returns.to_numpy()
    prices, weights = {}, {}
    for k in range(n):
        size = int(rng.integers(PF_MIN_STOCKS, PF_MAX_STOCKS + 1))
        members = rng.choice(len(names), size=size, replace=False)
        w = rng.dirichlet(np.ones(size))
        r = values[:, members] @ w                       # NaN while any member has no return yet
        price = np.full(len(r), np.nan)
        ok = np.isfinite(r)
        if ok.any():
            # r[first] is the first return, measured from the close of day first-1, which is the base (price 1).
            # A member with a missing day later on (rare) leaves a NaN return: the price stays flat that day.
            first = int(np.argmax(ok))
            price[first - 1] = 1.0
            price[first:] = np.cumprod(1.0 + np.nan_to_num(r[first:], nan=0.0))
        name = f"{prefix}{k:03d}"
        prices[name] = price
        weights[name] = {names[i]: round(float(wi), 6) for i, wi in zip(members, w)}
    return pd.DataFrame(prices, index=stock_returns.index), weights


def fingerprint(prices_dir: Path) -> str:
    """SHA-256 of manifest.json, so every result can be traced back to the exact data snapshot."""
    manifest = Path(prices_dir) / "manifest.json"
    if not manifest.exists():
        return "no-manifest"
    return hashlib.sha256(manifest.read_bytes()).hexdigest()[:16]


def load_universe(
    prices_dir: str | Path,
    tickers_csv: str | Path,
    n_train_portfolios: int = 200,
    n_test_portfolios: int = 100,
    universe: str = "all",
) -> Universe:
    prices_dir = Path(prices_dir)
    tickers = pd.read_csv(tickers_csv, keep_default_na=False)
    stocks = tickers[tickers["role"] == "stock"]
    if universe == "pilot20":
        stocks = stocks[stocks["in_pilot"].astype(int) == 1]
    symbols = list(stocks["symbol"])

    index_close = read_close(prices_dir, "^GSPC")
    calendar = index_close.index
    stock_prices = pd.concat([read_close(prices_dir, s) for s in symbols], axis=1).reindex(calendar)

    def optional(symbol: str) -> pd.Series | None:
        try:
            return read_close(prices_dir, symbol).reindex(calendar).ffill(limit=3)
        except FileNotFoundError:
            return None

    vix = optional("^VIX")
    benchmark = optional("^SP500TR")

    stock_returns = stock_prices.pct_change(fill_method=None)
    stock_returns.iloc[0] = np.nan
    train_pf, train_w = synthetic_portfolios(stock_returns, n_train_portfolios, TRAIN_PF_SEED, "PF_TRAIN_")
    test_pf, test_w = synthetic_portfolios(stock_returns, n_test_portfolios, TEST_PF_SEED, "PF_TEST_")

    prices = pd.concat([stock_prices, train_pf, test_pf], axis=1)
    kinds = pd.Series(
        ["stock"] * len(symbols) + ["train_pf"] * train_pf.shape[1] + ["test_pf"] * test_pf.shape[1],
        index=prices.columns,
    )
    return Universe(
        prices=prices,
        kinds=kinds,
        index_close=index_close,
        vix=vix,
        benchmark=benchmark,
        sectors=dict(zip(stocks["symbol"], stocks["sector"])),
        pilot20=list(tickers.loc[tickers["in_pilot"].astype(str) == "1", "symbol"]),
        portfolio_weights={**train_w, **test_w},
        data_fingerprint=fingerprint(prices_dir),
    )


def save_portfolios(universe: Universe, path: Path) -> None:
    path.write_text(json.dumps(universe.portfolio_weights, indent=1), encoding="utf-8")
