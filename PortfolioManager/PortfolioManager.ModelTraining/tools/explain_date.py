"""Walk through one forecast of a test run: what the model knew on the decision date and how the number was built.

    python tools/explain_date.py runs/2026-11-15-cloud --date 2008-09-15 --asset AAPL

Uses only the run log (forecasts.csv.gz, calibration_factors.csv). For the decision day t it shows

1. the training data: the last training sample is day t - 63, whose 63-day target window ends on day t itself
   (risk_model/walkforward.training_rows), so no training target reaches past t;
2. the calibration pool: forecasts made on days t' with t' + 63 <= t over the last 5 years (risk_model/calibration),
   i.e. only forecasts whose target window had ended by t; the last of them and the day its window ended;
3. the bias correction s^2 recomputed from that pool, the LightGBM forecast exp(prediction) * exp(s^2 / 2), and the
   average with GARCH(1,1), each checked against the value the run stored;
4. the VaR scale k_t the run used (from calibration_factors.csv; recomputing it needs the daily returns of the pool),
   and the realised values of the next 63 days next to the forecasts.

Trading days are counted as in the run (t is the row of the price table). Decision dates are 21 trading days apart,
so day t - 63 is itself a decision date and its calendar date is in the log.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from risk_model.calibration import ANN_DAYS, MIN_DATES, YEARS  # noqa: E402

RAW, CAL, MODEL, VAR = "vol_lgbm_log_vix", "vol_lgbm_log_vix_cal", "vol_lgbm_log_vix_cal_garch", "var_lgbm_target_vix_cal"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", help="run folder, e.g. runs/2026-11-15-cloud")
    p.add_argument("--date", default="2008-09-15", help="decision date (the nearest one on or after it is used)")
    p.add_argument("--asset", default="AAPL", help="a stock or a test portfolio (PF_TEST_000 ... PF_TEST_099)")
    args = p.parse_args()

    run = Path(args.run)
    settings = json.loads((run / "test" / "settings.json").read_text())
    H = settings["config"]["horizon"]
    df = pd.read_csv(run / "test" / "forecasts.csv.gz", parse_dates=["date"], low_memory=False)
    factors = pd.read_csv(run / "test" / "calibration_factors.csv").set_index("t")
    day = df.loc[df["date"] >= pd.Timestamp(args.date), ["t", "date"]].sort_values("t").iloc[0]
    t, date = int(day["t"]), day["date"].date()
    row = df[(df["t"] == t) & (df["asset"] == args.asset)]
    if row.empty:
        sys.exit(f"{args.asset} has no forecast on {date}")
    row = row.iloc[0]
    calendar = df.drop_duplicates("t").set_index("t")["date"]

    def on(day_index: int) -> str:
        return str(calendar[day_index].date()) if day_index in calendar.index else f"day {day_index}"

    print(f"Decision date {date} (trading day t = {t}), asset {args.asset}, horizon {H} trading days, "
          f"data snapshot {settings['data']}\n")
    print("1. Training data")
    print(f"   training samples s = first valid day ... t - {H} = {t - H} ({on(t - H)}), every "
          f"{settings['config']['sample_step']} days; the last sample's target window is days {t - H + 1} ... {t}, "
          f"which ends on the decision date itself. Rows used: {int(row['train_rows'])}.")

    t_all = df["t"].to_numpy()
    pool = (t_all + H <= t) & (t_all >= t - YEARS * ANN_DAYS)
    pool_dates = np.unique(t_all[pool])
    print("\n2. Calibration pool (forecasts whose target window had ended)")
    print(f"   {len(pool_dates)} past decision dates from {on(int(pool_dates[0]))} to {on(int(pool_dates[-1]))}; "
          f"the last one's window covers days {int(pool_dates[-1]) + 1} ... {int(pool_dates[-1]) + H} "
          f"and ends on {on(int(pool_dates[-1]) + H)} <= {date}. Minimum to calibrate: {MIN_DATES} dates.")

    e = np.log(df.loc[pool, "y_vol"].to_numpy()) - np.log(df.loc[pool, RAW].to_numpy())
    e = e[np.isfinite(e)]
    s2 = float(np.var(e, ddof=1)) if len(pool_dates) >= MIN_DATES and e.size > 10 else 0.0
    stored_s2 = float(factors.loc[t, f"s2__{RAW}"])
    cal = row[RAW] * np.exp(s2 / 2)
    blend = (cal + row["vol_garch"]) / 2 if np.isfinite(row["vol_garch"]) else cal
    print("\n3. Volatility forecast (annualised)")
    print(f"   s^2 = variance of ln(actual) - ln(forecast) over {e.size} pool rows = {s2:.6f} (run: {stored_s2:.6f})")
    print(f"   LightGBM median {row[RAW]:.4f} x exp(s^2/2) = {cal:.4f} (run: {row[CAL]:.4f})")
    print(f"   GARCH(1,1) on 10 years: {row['vol_garch']:.4f}; average = {blend:.4f} (run: {row[MODEL]:.4f})")
    print(f"   80% interval {row[MODEL + '_lo']:.4f} ... {row[MODEL + '_hi']:.4f}; EWMA {row['vol_ewma']:.4f}, "
          f"whole-history estimate of the old system {row['vol_system']:.4f}")
    for name, mine, theirs in [("s2", s2, stored_s2), ("calibrated", cal, row[CAL]), ("model", blend, row[MODEL])]:
        if not np.isclose(mine, theirs, rtol=1e-5):
            sys.exit(f"{name}: {mine} recomputed, {theirs} in the run")

    k = float(factors.loc[t, f"k__{RAW.replace('vol_lgbm_log', 'var_lgbm_target')}"])
    print("\n4. VaR 95% (one day) and maximum drawdown")
    print(f"   VaR = LightGBM {row['var_lgbm_target_vix']:.4f} x k_t {k:.4f} = {row[VAR]:.4f}; historical 252 days "
          f"{row['var_hist252']:.4f}")
    print(f"   maximum drawdown forecast {row['mdd_lgbm_vix']:.4f}; drawdown of the last 63 days {row['mdd_hist']:.4f}")
    hits = row["hits_model"]
    print(f"\n   What happened over days {t + 1} ... {t + H} (up to {on(t + H)}): volatility {row['y_vol']:.4f}, "
          f"VaR-like 5% quantile {row['y_var95']:.4f}, drawdown {row['y_mdd']:.4f}; the model's VaR was broken on "
          f"{hits.count('1')} of {len(hits) - hits.count('.')} days: {hits}")
    print("\nAll recomputed values match the run.")


if __name__ == "__main__":
    main()
