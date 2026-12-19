"""VaR 95% checks of a test run from its run log alone (forecasts.csv.gz with the daily breach strings).

    python tools/var_checks.py runs/2026-11-15-cloud           # print, write <run>/test/var_checks.json

Stocks over the evaluation period, for the model and the two VaR methods it is compared with:

- breach rate over all windows (the 5.07% of the thesis) and its 95% interval from a moving-block bootstrap over
  decision dates: all stocks of a date stay together (they fall together), and blocks of consecutive dates keep the
  dependence over time (12 dates = about a year; 6 and 24 are shown too);
- the same rate stock by stock (its spread over the 100 stocks);
- Kupiec (rate) and Christoffersen (independence) tests for each stock on its own chronological series of
  non-overlapping 63-day windows, as the run counts them: one stock's last day is never followed by another stock's
  first day. With 100 stocks about 5 rejections at 5% are expected by chance even for a perfect VaR;
- the pooled tests of the run, for comparison.

A breach string has one character per day of the 63-day target window: '1' the return broke the VaR, '0' it did not,
'.' no return that day.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from risk_model.evaluate import christoffersen, kupiec  # noqa: E402

METHODS = ("model", "hist252", "system")
BLOCKS = (6, 12, 24)
REPS = 9999
SEED = 20261219


def hits_matrix(strings: pd.Series) -> np.ndarray:
    codes = np.frombuffer("".join(strings).encode(), dtype=np.uint8).reshape(len(strings), -1)
    return np.where(codes == ord("."), np.nan, (codes == ord("1")).astype(float))


def block_bootstrap(breaches: np.ndarray, days: np.ndarray, block: int, rng: np.random.Generator) -> tuple[float, float]:
    """Percentile interval of sum(breaches) / sum(days), resampling blocks of consecutive dates (circular)."""
    n = len(days)
    k = math.ceil(n / block)
    starts = rng.integers(0, n, size=(REPS, k))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(REPS, -1)[:, :n] % n
    rates = breaches[idx].sum(axis=1) / days[idx].sum(axis=1)
    lo, hi = np.quantile(rates, [0.025, 0.975])
    return float(lo), float(hi)


def method_checks(S: pd.DataFrame, method: str, keep_dates: np.ndarray, rng: np.random.Generator) -> dict:
    H = hits_matrix(S[f"hits_{method}"])
    valid = np.isfinite(H)
    by_date = pd.DataFrame({"t": S["t"].to_numpy(), "x": np.nansum(H, axis=1), "n": valid.sum(axis=1)}).groupby("t").sum()
    rate = float(by_date["x"].sum() / by_date["n"].sum())
    intervals = {str(b): block_bootstrap(by_date["x"].to_numpy(), by_date["n"].to_numpy(), b, rng) for b in BLOCKS}

    keep = S["t"].isin(keep_dates).to_numpy()
    per_stock, seqs = [], []
    for asset, rows in S[keep].groupby("asset"):
        order = rows.sort_values("t").index
        seq = H[S.index.get_indexer(order)].reshape(-1)
        seqs.append(seq)
        s = seq[np.isfinite(seq)]
        x, n = int(s.sum()), int(s.size)
        all_rows = S.index[S["asset"] == asset]
        a = H[S.index.get_indexer(all_rows)]
        per_stock.append({"asset": asset, "rate_all": float(np.nanmean(a)), "rate_non_overlapping": x / n if n else np.nan,
                          "days": n, "kupiec_p": kupiec(x, n), "christoffersen_p": christoffersen([seq])})
    ps = pd.DataFrame(per_stock)
    pooled = np.concatenate(seqs)
    pooled = pooled[np.isfinite(pooled)]
    return {
        "breach_rate": rate,
        "bootstrap_95": intervals,
        "non_overlapping_rate": float(pooled.mean()),
        "pooled_kupiec_p": kupiec(int(pooled.sum()), int(pooled.size)),
        "pooled_christoffersen_p": christoffersen(seqs),
        "stocks": int(len(ps)),
        "rate_by_stock": {q: float(ps["rate_all"].quantile(v)) for q, v in
                          [("min", 0), ("p10", 0.1), ("median", 0.5), ("p90", 0.9), ("max", 1)]},
        "stocks_rate_4_to_6": int(((ps["rate_all"] >= 0.04) & (ps["rate_all"] <= 0.06)).sum()),
        "kupiec_rejected_5pct": int((ps["kupiec_p"] < 0.05).sum()),
        "christoffersen_rejected_5pct": int((ps["christoffersen_p"] < 0.05).sum()),
        "per_stock": ps.round(6).to_dict(orient="records"),
    }


def build(run: Path) -> dict:
    metrics = json.loads((run / "test" / "metrics.json").read_text())
    settings = json.loads((run / "test" / "settings.json").read_text())
    horizon, step = settings["config"]["horizon"], settings["config"]["step"]
    df = pd.read_csv(run / "test" / "forecasts.csv.gz", parse_dates=["date"], low_memory=False)
    test = df[df["date"] >= pd.Timestamp(metrics["test_start"])]
    S = test[test["kind"] == "stock"].reset_index(drop=True)
    P = test[test["kind"] == "test_pf"].reset_index(drop=True)
    dates = np.sort(S["t"].unique())
    keep = dates[:: max(1, math.ceil(horizon / step))]          # as risk_model.evaluate.non_overlapping_dates
    rng = np.random.default_rng(SEED)
    out = {"run": run.name, "test_start": metrics["test_start"], "dates": int(len(dates)),
           "non_overlapping_dates": int(len(keep)), "bootstrap_reps": REPS, "crisis_years": metrics["var"]["crisis_years"]}
    for m in METHODS:
        out[m] = method_checks(S, m, keep, rng)
        crisis = S[S["date"].dt.year.isin(out["crisis_years"])]
        out[m]["crisis_rate"] = float(np.nanmean(hits_matrix(crisis[f"hits_{m}"])))
    out["model_portfolios_rate"] = float(np.nanmean(hits_matrix(P["hits_model"])))
    return out


def show(out: dict) -> None:
    print(f"run {out['run']}: {out['dates']} decision dates from {out['test_start']}, "
          f"{out['non_overlapping_dates']} with non-overlapping windows; crisis years {out['crisis_years']}\n")
    rows = []
    for m in METHODS:
        r = out[m]
        rows.append({"method": m, "rate": r["breach_rate"], **{f"ci{b}": "%.2f-%.2f%%" % tuple(100 * x for x in r["bootstrap_95"][str(b)]) for b in BLOCKS},
                     "crisis": r["crisis_rate"], "min": r["rate_by_stock"]["min"], "median": r["rate_by_stock"]["median"],
                     "max": r["rate_by_stock"]["max"], "4-6%": r["stocks_rate_4_to_6"],
                     "kupiec_rej": r["kupiec_rejected_5pct"], "christ_rej": r["christoffersen_rejected_5pct"],
                     "pooled_kupiec_p": r["pooled_kupiec_p"], "pooled_christ_p": r["pooled_christoffersen_p"]})
    print(pd.DataFrame(rows).round(4).to_string(index=False))
    print(f"\nmodel, test portfolios: {out['model_portfolios_rate']:.2%}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", help="run folder, e.g. runs/2026-11-15-cloud")
    args = p.parse_args()
    run = Path(args.run)
    out = build(run)
    (run / "test" / "var_checks.json").write_text(json.dumps(out, indent=1, default=float) + "\n")
    show(out)


if __name__ == "__main__":
    main()
