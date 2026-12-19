"""Rebuild the evaluation tables of a test run from its run log alone (no prices, no training).

    python tools/tables.py runs/2026-11-15-cloud            # print the tables, write <run>/test/tables.json
    python tools/tables.py runs/2026-11-15-cloud --check    # also fail unless the run's own dm_tests.csv and
                                                            # metrics_vol.csv come out again from forecasts.csv.gz

Everything is computed from <run>/test/forecasts.csv.gz with the training code's own functions (risk_model/evaluate.py),
on the evaluation period that starts at the run's test_start. Beyond what `train.py --mode test` reports it adds:

- LightGBM without GARCH: the model's calibrated LightGBM forecast before it is averaged with GARCH(1,1)
  (column vol_lgbm_log_vix_cal), on the same dates and assets, to show what the GARCH half contributes;
- how often the model's volatility had no GARCH half (GARCH gave no value where LightGBM did);
- the joint Mincer-Zarnowitz test (intercept 0 and slope 1 together) with a Driscoll-Kraay covariance: the scores are
  summed over all assets of a date, so assets falling together on one date count once, and Newey-West weights over
  neighbouring dates cover the overlap of the 63-day windows;
- portfolio methods on their common sample (rows where every method has a forecast), so ratios of the printed means
  are the relative changes;
- the portfolio method chosen on the first half of the test (2000-2012) and evaluated on the second (2013 on).

The relative change of a Diebold-Mariano row is the training code's: the mean over dates of the cross-sectional mean
loss difference, divided by the baseline's mean loss over the same rows.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from risk_model.evaluate import dm_test, point_metrics, qlike  # noqa: E402

MODEL = "vol_lgbm_log_vix_cal_garch"
LGBM = "vol_lgbm_log_vix_cal"
VOL_METHODS = {
    MODEL: "Model (LightGBM + GARCH)",
    LGBM: "LightGBM without GARCH",
    "vol_garch": "GARCH(1,1), 10 years",
    "vol_ewma": "EWMA, lambda 0.94",
    "vol_252": "Sample, 252 days",
    "vol_system": "Sample, whole history (system before)",
}
PF_METHODS = {MODEL: "Model, direct", "vol_cov": "Model via stock covariance", LGBM: "LightGBM without GARCH, direct",
              "vol_garch": "GARCH(1,1)", "vol_ewma": "EWMA", "vol_system": "Sample, whole history"}
PERIODS = [("2000-01-01", "2009-12-31"), ("2010-01-01", "2019-12-31"), ("2020-01-01", "2100-12-31")]


def load(run: Path) -> tuple[pd.DataFrame, dict]:
    settings = json.loads((run / "test" / "settings.json").read_text())
    metrics = json.loads((run / "test" / "metrics.json").read_text())
    df = pd.read_csv(run / "test" / "forecasts.csv.gz", parse_dates=["date"], low_memory=False)
    cfg = settings["config"]
    lags = max(0, math.ceil(cfg["horizon"] / cfg["step"]) - 1)
    test = df[df["date"] >= pd.Timestamp(metrics["test_start"])].reset_index(drop=True)
    return test, {"lags": lags, "test_start": metrics["test_start"], "data": settings["data"]}


def mz_joint(df: pd.DataFrame, col: str, lags: int) -> dict:
    """y = a + b f; H0: a = 0 and b = 1; Driscoll-Kraay covariance (scores summed by date, Newey-West over dates)."""
    ok = np.isfinite(df["y_vol"]) & np.isfinite(df[col]) & (df[col] > 0)
    d = df[ok]
    X = np.column_stack([np.ones(len(d)), d[col].to_numpy()])
    y = d["y_vol"].to_numpy()
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    u = y - X @ beta
    scores = pd.DataFrame(X * u[:, None]).groupby(d["t"].to_numpy()).sum().sort_index().to_numpy()
    S = scores.T @ scores
    for lag in range(1, lags + 1):
        w = 1 - lag / (lags + 1)
        G = scores[lag:].T @ scores[:-lag]
        S += w * (G + G.T)
    XtX_inv = np.linalg.inv(X.T @ X)
    V = XtX_inv @ S @ XtX_inv
    diff = beta - np.array([0.0, 1.0])
    wald = float(diff @ np.linalg.solve(V, diff))
    se = np.sqrt(np.diag(V))
    return {"a": float(beta[0]), "b": float(beta[1]), "se_a": float(se[0]), "se_b": float(se[1]),
            "wald": wald, "p_value": float(1 - stats.chi2.cdf(wald, 2)),
            "p_b_equals_1": float(2 * (1 - stats.norm.cdf(abs((beta[1] - 1) / se[1])))), "dates": int(scores.shape[0])}


def vol_table(df: pd.DataFrame, methods: dict, lags: int, joint: bool) -> list[dict]:
    rows = []
    for col, label in methods.items():
        m = point_metrics(df["y_vol"], df[col], with_qlike=True)
        row = {"method": label, "column": col, **{k: m[k] for k in ("n", "mae", "rmse", "qlike", "mz_a", "mz_b", "mz_r2")}}
        if joint:
            j = mz_joint(df, col, lags)
            row.update({"mz_joint_wald": j["wald"], "mz_joint_p": j["p_value"], "mz_b_se": j["se_b"],
                        "mz_p_b_equals_1": j["p_b_equals_1"]})
        rows.append(row)
    return rows


def dm(df: pd.DataFrame, a: str, b: str, target: str, loss: str, lags: int) -> dict:
    r = dm_test(df, a, b, target, loss, lags)
    return {k: r[k] for k in ("model", "baseline", "loss", "dates", "mean_diff", "relative", "dm_stat", "p_value")}


def common(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    ok = np.isfinite(df["y_vol"]) & (df["y_vol"] > 0)
    for c in cols:
        ok &= np.isfinite(df[c]) & (df[c] > 0)
    return df[ok]


def build(run: Path) -> dict:
    T, info = load(run)
    lags = info["lags"]
    S, P = T[T["kind"] == "stock"], T[T["kind"] == "test_pf"]
    out: dict = {"run": run.name, "data": info["data"], "test_start": info["test_start"], "lags": lags,
                 "dates": int(T["t"].nunique())}

    out["stocks_vol"] = vol_table(S, VOL_METHODS, lags, joint=True)
    out["stocks_vol_periods"] = [
        {"period": f"{a[:4]}-{min(int(b[:4]), int(S['date'].max().year))}",
         **{col: point_metrics(S.loc[(S["date"] >= a) & (S["date"] <= b), "y_vol"],
                               S.loc[(S["date"] >= a) & (S["date"] <= b), col], True)["qlike"] for col in VOL_METHODS}}
        for a, b in PERIODS
    ]

    tests = {
        # the run's own tests (train.py), in its order
        "vol_vs_ewma_qlike": (S, MODEL, "vol_ewma", "vol", "qlike"),
        "vol_vs_system_qlike": (S, MODEL, "vol_system", "vol", "qlike"),
        "vol_vs_system_ae": (S, MODEL, "vol_system", "vol", "ae"),
        "vol_vs_252_qlike": (S, MODEL, "vol_252", "vol", "qlike"),
        "var_vs_hist252_ae": (S, "var_lgbm_target_vix_cal", "var_hist252", "var95", "ae"),
        "var_vs_system_ae": (S, "var_lgbm_target_vix_cal", "var_system", "var95", "ae"),
        "mdd_vs_hist_ae": (S, "mdd_lgbm_vix", "mdd_hist", "mdd", "ae"),
        "vol_vs_garch_qlike": (S, MODEL, "vol_garch", "vol", "qlike"),
        "portfolio_vol_vs_ewma_qlike": (P, MODEL, "vol_ewma", "vol", "qlike"),
        "portfolio_vol_vs_system_qlike": (P, MODEL, "vol_system", "vol", "qlike"),
        "portfolio_cov_vs_direct_qlike": (P, "vol_cov", MODEL, "vol", "qlike"),
        # added: what the GARCH half contributes, and the portfolio model against GARCH
        "vol_vs_lgbm_qlike": (S, MODEL, LGBM, "vol", "qlike"),
        "lgbm_vs_garch_qlike": (S, LGBM, "vol_garch", "vol", "qlike"),
        "lgbm_vs_ewma_qlike": (S, LGBM, "vol_ewma", "vol", "qlike"),
        "portfolio_vol_vs_garch_qlike": (P, MODEL, "vol_garch", "vol", "qlike"),
        "portfolio_vol_vs_lgbm_qlike": (P, MODEL, LGBM, "vol", "qlike"),
        "portfolio_lgbm_vs_garch_qlike": (P, LGBM, "vol_garch", "vol", "qlike"),
    }
    out["dm"] = {name: dm(frame, a, b, target, loss, lags) for name, (frame, a, b, target, loss) in tests.items()}

    has_lgbm = np.isfinite(T[LGBM])
    out["garch_missing"] = {kind: {"rows_with_lightgbm": int((has_lgbm & (T["kind"] == kind)).sum()),
                                   "without_garch": int((has_lgbm & (T["kind"] == kind) & ~np.isfinite(T["vol_garch"])).sum())}
                            for kind in ("stock", "test_pf")}

    pc = common(P, list(PF_METHODS))
    out["portfolios_common"] = {"rows": int(len(pc)), "rows_all": int(len(P)),
                                "table": vol_table(pc, PF_METHODS, lags, joint=False)}
    q = {c: float(np.mean(qlike(pc["y_vol"].to_numpy(), pc[c].to_numpy()))) for c in ("vol_cov", MODEL)}
    out["portfolios_common"]["cov_vs_direct_ratio"] = q["vol_cov"] / q[MODEL] - 1

    split = {}
    for name, a, b in [("select_2000_2012", "2000-01-01", "2012-12-31"), ("evaluate_2013_on", "2013-01-01", "2100-12-31")]:
        part = common(P[(P["date"] >= a) & (P["date"] <= b)], ["vol_cov", MODEL, "vol_garch", "vol_ewma"])
        split[name] = {
            "dates": int(part["t"].nunique()),
            "qlike": {c: float(np.mean(qlike(part["y_vol"].to_numpy(), part[c].to_numpy())))
                      for c in (MODEL, "vol_cov", "vol_garch", "vol_ewma")},
            "cov_vs_direct": dm(part, "vol_cov", MODEL, "vol", "qlike", lags),
            "direct_vs_garch": dm(part, MODEL, "vol_garch", "vol", "qlike", lags),
            "direct_vs_ewma": dm(part, MODEL, "vol_ewma", "vol", "qlike", lags),
        }
    split["chosen_on_first_half"] = ("direct" if split["select_2000_2012"]["qlike"][MODEL]
                                     < split["select_2000_2012"]["qlike"]["vol_cov"] else "covariance")
    out["portfolio_method_split"] = split
    return out


def check(run: Path, out: dict) -> None:
    """The run log must give back the run's own numbers."""
    ref = pd.read_csv(run / "test" / "dm_tests.csv").set_index("test")
    for name, r in ref.iterrows():
        mine = out["dm"][name]
        for k in ("mean_diff", "relative", "dm_stat", "p_value"):
            if not np.isclose(mine[k], r[k], rtol=1e-6, atol=1e-9):
                raise SystemExit(f"{name}.{k}: {mine[k]} from forecasts.csv.gz, {r[k]} in dm_tests.csv")
    vol = pd.read_csv(run / "test" / "metrics_vol.csv")
    vol = vol[vol["group"] == "stocks"].set_index("method")
    for row in out["stocks_vol"]:
        if row["column"] in vol.index:
            for k in ("n", "mae", "rmse", "qlike", "mz_b", "mz_r2"):
                if not np.isclose(row[k], vol.loc[row["column"], k], rtol=1e-6):
                    raise SystemExit(f"{row['column']}.{k}: {row[k]} from forecasts.csv.gz, {vol.loc[row['column'], k]} in metrics_vol.csv")
    print(f"check passed: {len(ref)} Diebold-Mariano tests and the stock volatility metrics of {run.name} come out again")


def show(out: dict) -> None:
    print(f"run {out['run']}, data {out['data']}, {out['dates']} decision dates from {out['test_start']}, DM lags {out['lags']}\n")
    print("Volatility of stocks")
    print(pd.DataFrame(out["stocks_vol"]).drop(columns="column").round(4).to_string(index=False))
    print("\nQLIKE of stocks by period")
    print(pd.DataFrame(out["stocks_vol_periods"]).rename(columns=VOL_METHODS).round(3).to_string(index=False))
    print("\nDiebold-Mariano tests (Newey-West)")
    print(pd.DataFrame([{"test": k, **v} for k, v in out["dm"].items()])
          [["test", "dates", "relative", "dm_stat", "p_value"]].round(4).to_string(index=False))
    print("\nForecasts without the GARCH half:", json.dumps(out["garch_missing"]))
    pc = out["portfolios_common"]
    print(f"\nPortfolios, common sample ({pc['rows']} of {pc['rows_all']} rows); covariance vs direct "
          f"{pc['cov_vs_direct_ratio']:+.2%}")
    print(pd.DataFrame(pc["table"]).drop(columns="column").round(4).to_string(index=False))
    sp = out["portfolio_method_split"]
    print(f"\nPortfolio method chosen on 2000-2012: {sp['chosen_on_first_half']}")
    for part in ("select_2000_2012", "evaluate_2013_on"):
        s = sp[part]
        print(f"  {part}: {s['dates']} dates, QLIKE " + ", ".join(f"{k} {v:.4f}" for k, v in s["qlike"].items())
              + f"; cov vs direct {s['cov_vs_direct']['relative']:+.1%} (p {s['cov_vs_direct']['p_value']:.3f}),"
              f" direct vs GARCH {s['direct_vs_garch']['relative']:+.1%} (p {s['direct_vs_garch']['p_value']:.3f})")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", help="run folder, e.g. runs/2026-11-15-cloud")
    p.add_argument("--check", action="store_true", help="fail unless the run's own test numbers come out again")
    args = p.parse_args()
    run = Path(args.run)
    out = build(run)
    if args.check:
        check(run, out)
    (run / "test" / "tables.json").write_text(json.dumps(out, indent=1, default=float) + "\n")
    show(out)


if __name__ == "__main__":
    main()
