"""Forecast evaluation: losses, Diebold-Mariano with Newey-West, VaR coverage tests, intervals, success criteria.

Losses are computed per record (asset x decision date). For Diebold-Mariano the loss difference is averaged over
assets on each decision date and the resulting time series is tested with a Newey-West variance (overlapping
target windows make neighbouring dates correlated: with H = 63 and a 21-day step, 2 lags).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats

ANN = 252


# ---------------- losses ----------------
def qlike(y, f):
    """Patton's QLIKE on variances: robust to the noise in realised volatility as a proxy."""
    ratio = (np.asarray(y, float) ** 2) / (np.asarray(f, float) ** 2)
    return ratio - np.log(ratio) - 1


def abs_err(y, f):
    return np.abs(np.asarray(y, float) - np.asarray(f, float))


LOSSES = {"ae": abs_err, "qlike": qlike}


def point_metrics(y, f, with_qlike: bool) -> dict:
    y, f = np.asarray(y, float), np.asarray(f, float)
    ok = np.isfinite(y) & np.isfinite(f) & (f > 0)
    y, f = y[ok], f[ok]
    if y.size < 10:
        return {"n": int(y.size)}
    out = {
        "n": int(y.size),
        "mae": float(np.mean(np.abs(y - f))),
        "rmse": float(np.sqrt(np.mean((y - f) ** 2))),
        "bias": float(np.mean(f - y)),
        "spearman": float(stats.spearmanr(f, y).statistic),
    }
    if with_qlike:
        out["qlike"] = float(np.mean(qlike(y[y > 0], f[y > 0])))
    b, a = np.polyfit(f, y, 1)                         # Mincer-Zarnowitz: y = a + b f; unbiased forecast: a=0, b=1
    out.update({"mz_a": float(a), "mz_b": float(b), "mz_r2": float(np.corrcoef(f, y)[0, 1] ** 2)})
    return out


# ---------------- Diebold-Mariano with Newey-West ----------------
def newey_west_var(d: np.ndarray, lags: int) -> float:
    d = d - d.mean()
    T = len(d)
    v = d @ d / T
    for lag in range(1, lags + 1):
        w = 1 - lag / (lags + 1)
        v += 2 * w * (d[lag:] @ d[:-lag]) / T
    return v


def dm_test(df: pd.DataFrame, col_a: str, col_b: str, target: str, loss: str, lags: int) -> dict:
    """H0: equal expected loss. mean_diff < 0 means `col_a` is more accurate than `col_b`."""
    y, a, b = df[f"y_{target}"], df[col_a], df[col_b]
    ok = np.isfinite(y) & np.isfinite(a) & np.isfinite(b) & (a > 0) & (b > 0) & (y > 0)
    fn = LOSSES[loss]
    d = pd.Series(fn(y[ok], a[ok]) - fn(y[ok], b[ok]), index=df.index[ok])
    series = d.groupby(df.loc[ok, "t"]).mean().to_numpy()
    T = len(series)
    if T < 10:
        return {"model": col_a, "baseline": col_b, "loss": loss, "dates": T}
    var = newey_west_var(series, lags)
    stat = series.mean() / math.sqrt(var / T) if var > 0 else np.nan
    p = 2 * (1 - stats.norm.cdf(abs(stat))) if np.isfinite(stat) else np.nan
    base_loss = float(np.mean(fn(y[ok], b[ok])))
    return {
        "model": col_a, "baseline": col_b, "loss": loss, "dates": T,
        "mean_diff": float(series.mean()), "relative": float(series.mean() / base_loss) if base_loss else np.nan,
        "dm_stat": float(stat), "p_value": float(p),
    }


# ---------------- VaR coverage ----------------
def non_overlapping_dates(df: pd.DataFrame, horizon: int, step: int) -> np.ndarray:
    dates = np.sort(df["t"].unique())
    gap = max(1, math.ceil(horizon / step))
    return dates[::gap]


def kupiec(breaches: int, n: int, p: float = 0.05) -> float:
    if n == 0:
        return np.nan
    x = breaches
    pi = x / n
    ll0 = (n - x) * math.log(1 - p) + x * math.log(p)
    ll1 = ((n - x) * math.log(1 - pi) if pi < 1 else 0) + (x * math.log(pi) if pi > 0 else 0)
    return float(1 - stats.chi2.cdf(-2 * (ll0 - ll1), 1))


def christoffersen(hit_sequences: list[np.ndarray]) -> float:
    """Independence test: is a breach more likely the day after a breach?"""
    n00 = n01 = n10 = n11 = 0
    for h in hit_sequences:
        h = h[np.isfinite(h)].astype(int)
        if h.size < 2:
            continue
        prev, nxt = h[:-1], h[1:]
        n00 += int(((prev == 0) & (nxt == 0)).sum())
        n01 += int(((prev == 0) & (nxt == 1)).sum())
        n10 += int(((prev == 1) & (nxt == 0)).sum())
        n11 += int(((prev == 1) & (nxt == 1)).sum())
    if min(n00 + n01, n10 + n11) == 0:
        return np.nan

    def ll(a, b, p):
        return (a * math.log(1 - p) if p < 1 else 0) + (b * math.log(p) if p > 0 else 0)

    pi0, pi1 = n01 / (n00 + n01), n11 / (n10 + n11)
    pi = (n01 + n11) / (n00 + n01 + n10 + n11)
    lr = -2 * (ll(n00 + n10, n01 + n11, pi) - ll(n00, n01, pi0) - ll(n10, n11, pi1))
    return float(1 - stats.chi2.cdf(lr, 1))


def var_coverage(df: pd.DataFrame, future: np.ndarray, col: str, horizon: int, step: int) -> dict:
    """Breach = a day in the target window with return below -VaR. Expected share: 5%."""
    f = df[col].to_numpy()
    hits = future < -f[:, None]
    valid = np.isfinite(future) & np.isfinite(f)[:, None]
    hits = np.where(valid, hits, np.nan)
    rate = float(np.nanmean(hits)) if valid.any() else np.nan
    keep = df["t"].isin(non_overlapping_dates(df, horizon, step)).to_numpy()
    sub = hits[keep]
    n = int(np.isfinite(sub).sum())
    x = int(np.nansum(sub))
    seqs = []
    sub_df = df.loc[keep, ["asset", "t"]].reset_index(drop=True)
    for _, idx in sub_df.groupby("asset").groups.items():
        order = sub_df.loc[idx, "t"].sort_values().index
        seqs.append(sub[order].reshape(-1))
    return {
        "breach_rate": rate,
        "days": int(valid.sum()),
        "non_overlapping_days": n,
        "non_overlapping_breach_rate": x / n if n else np.nan,
        "kupiec_p": kupiec(x, n),
        "christoffersen_p": christoffersen(seqs),
    }


def crisis_years(index_close: pd.Series, threshold: float = 0.20) -> list[int]:
    """Calendar years in which the S&P 500 fell at least 20% from a high within the same year."""
    years = []
    for year, s in index_close.groupby(index_close.index.year):
        if (1 - s / s.cummax()).max() >= threshold:
            years.append(int(year))
    return years


# ---------------- portfolio volatility via covariance ----------------
def covariance_method(df: pd.DataFrame, vol_col: str, weights: dict, returns: pd.DataFrame) -> pd.Series:
    """sigma_p = sqrt(w' D C D w): D = forecast stock vols on the date, C = Ledoit-Wolf correlation of the
    last 252 daily returns of all stocks with full data. Only for test portfolios."""
    from sklearn.covariance import LedoitWolf

    out = pd.Series(np.nan, index=df.index)
    stock_rows = df[df["kind"] == "stock"]
    pf_rows = df[df["kind"] == "test_pf"]
    for t, rows in pf_rows.groupby("t"):
        window = returns.iloc[t - 251 : t + 1]
        window = window.loc[:, window.notna().all()]
        if window.shape[1] < 2:
            continue
        cov = LedoitWolf().fit(window.to_numpy()).covariance_
        sd = np.sqrt(np.diag(cov))
        corr = pd.DataFrame(cov / np.outer(sd, sd), index=window.columns, columns=window.columns)
        vols = stock_rows[stock_rows["t"] == t].set_index("asset")[vol_col]
        for i, row in rows.iterrows():
            w = pd.Series(weights[row["asset"]])
            if not set(w.index) <= set(corr.index) or vols.reindex(w.index).isna().any():
                continue
            d = vols.reindex(w.index).to_numpy() * w.to_numpy()
            out[i] = float(np.sqrt(d @ corr.loc[w.index, w.index].to_numpy() @ d))
    return out


# ---------------- tables ----------------
def period_masks(df: pd.DataFrame, start: str, pilot20: list[str]) -> dict[str, np.ndarray]:
    d = df["date"]
    base = d >= pd.Timestamp(start)
    masks = {
        "stocks": (base & (df["kind"] == "stock")).to_numpy(),
        "test_portfolios": (base & (df["kind"] == "test_pf")).to_numpy(),
        "stocks_pilot20": (base & df["asset"].isin(pilot20)).to_numpy(),
    }
    for a, b in [("2000", "2009"), ("2010", "2019"), ("2020", "2100")]:
        name = f"stocks_{a}_{b if b != '2100' else 'now'}"
        masks[name] = (base & (df["kind"] == "stock") & (d >= pd.Timestamp(f"{a}-01-01")) & (d <= pd.Timestamp(f"{b}-12-31"))).to_numpy()
    return masks


def metric_table(df: pd.DataFrame, masks: dict, target: str, cols: list[str]) -> pd.DataFrame:
    rows = []
    for group, m in masks.items():
        for c in cols:
            if c not in df:
                continue
            res = point_metrics(df.loc[m, f"y_{target}"], df.loc[m, c], with_qlike=(target == "vol"))
            if res["n"]:  # e.g. the covariance method exists only for portfolios
                rows.append({"group": group, "method": c, **res})
    return pd.DataFrame(rows)


def interval_coverage(df: pd.DataFrame, col: str, target: str) -> float:
    lo, hi, y = df.get(f"{col}_lo"), df.get(f"{col}_hi"), df[f"y_{target}"]
    if lo is None:
        return np.nan
    ok = np.isfinite(lo) & np.isfinite(hi) & np.isfinite(y)
    return float(((y[ok] >= lo[ok]) & (y[ok] <= hi[ok])).mean()) if ok.any() else np.nan


def check_criteria(r: dict) -> dict:
    """The success criteria fixed in the plan (section «Еталони і критерії успіху»)."""
    out = {}
    v_ewma, v_garch = r["dm"]["vol_vs_ewma_qlike"], r["dm"].get("vol_vs_garch_qlike")
    out["vol_beats_ewma_qlike"] = {
        "rule": "QLIKE lower than EWMA, Diebold-Mariano p < 0.05",
        "passed": bool(v_ewma.get("mean_diff", 0) < 0 and v_ewma.get("p_value", 1) < 0.05),
        "detail": v_ewma,
    }
    if v_garch:
        out["vol_not_worse_than_garch"] = {
            "rule": "not significantly worse than GARCH at 5%",
            "passed": bool(not (v_garch.get("mean_diff", 0) > 0 and v_garch.get("p_value", 1) < 0.05)),
            "detail": v_garch,
        }
    cov = r["var"]["model"]
    crisis_model, crisis_hist = r["var"]["model_crisis"]["breach_rate"], r["var"]["hist252_crisis"]["breach_rate"]
    out["var_coverage"] = {
        "rule": "breaches 4-6% over the test; in crisis years no more often than historical VaR 252",
        "passed": bool(0.04 <= cov["breach_rate"] <= 0.06 and crisis_model <= crisis_hist),
        "detail": {"breach_rate": cov["breach_rate"], "crisis_model": crisis_model, "crisis_hist252": crisis_hist,
                   "crisis_years": r["var"]["crisis_years"]},
    }
    m = r["dm"]["mdd_vs_hist_ae"]
    out["mdd_beats_hist"] = {
        "rule": "MAE lower than the drawdown of the last H days, Diebold-Mariano p < 0.05",
        "passed": bool(m.get("mean_diff", 0) < 0 and m.get("p_value", 1) < 0.05),
        "detail": m,
    }
    ints = r["intervals"]
    out["intervals_80"] = {
        "rule": "80% intervals contain the actual value 75-85% of the time",
        "passed": bool(all(0.75 <= v <= 0.85 for v in ints.values() if np.isfinite(v))),
        "detail": ints,
    }
    if "portfolio" in r:
        out["portfolio_method"] = {
            "rule": "the portfolio volatility method with the lower QLIKE goes into the system",
            "passed": True,
            "detail": r["portfolio"],
        }
    return out
