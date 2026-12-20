"""What each part of the model adds: the model against itself without the GARCH average, without the VIX feature and
without its calibration, on the same decision dates and assets as the reference run.

    python tools/ablation.py runs/2026-11-15-cloud runs/2026-12-20-no-vix          # print, write
                                                                                   # <no-vix run>/test/ablation.json
    python tools/ablation.py runs/2026-11-15-cloud runs/2026-12-20-no-vix --export  # write the no-VIX run log from its
                                                                                   # panel.parquet (needs the prices)

The variants:

- without GARCH: the reference run's calibrated LightGBM forecast before it is averaged with GARCH(1,1)
  (vol_lgbm_log_vix_cal);
- without calibration: the reference run's LightGBM forecast before the bias correction exp(s^2/2)
  (vol_lgbm_log_vix), averaged with the same GARCH(1,1) forecast; for VaR, the forecast before the scale k
  (var_lgbm_target_vix);
- without VIX: a second walk-forward of the same code on the same price snapshot with the VIX feature switched off and
  everything else equal (`train.py --mode test --chosen chosen-no-vix.json`, chosen.json with "vix": false). Its run
  log keeps only what the comparison needs: the no-VIX forecasts, the realised volatility and the GARCH forecast (both
  must equal the reference run's, which shows the two runs cover the same rows), and the daily VaR breach strings;
- LightGBM alone: neither the GARCH average nor the bias correction.

Each variant is compared with the model on the rows where both have a forecast, by the training code's
Diebold-Mariano test (risk_model/evaluate.py, Newey-West with the run's lags): QLIKE for volatility, absolute error
for VaR and drawdown. VaR breach rates come from the breach strings, as in tools/var_checks.py.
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
sys.path.insert(0, str(HERE / "tools"))

from runlog import read_forecasts  # noqa: E402
from tables import mz_joint  # noqa: E402
from var_checks import hits_matrix  # noqa: E402

from risk_model.evaluate import dm_test, point_metrics  # noqa: E402

MODEL = "vol_lgbm_log_vix_cal_garch"
VOL_VARIANTS = {
    MODEL: "Model: LightGBM with VIX, bias correction, averaged with GARCH(1,1)",
    "vol_lgbm_log_vix_cal": "Without GARCH(1,1)",
    "novix_vol": "Without VIX",
    "nocal_vol": "Without bias correction",
    "vol_lgbm_log_vix": "LightGBM alone (no GARCH, no bias correction)",
}
NO_VIX_COLUMNS = ["vol_lgbm_log", "vol_lgbm_log_cal", "vol_lgbm_log_cal_garch", "var_lgbm_target", "var_lgbm_target_cal",
                  "mdd_lgbm"]


def export(reference: Path, run: Path, data: Path, tickers: Path) -> None:
    """<run>/test/forecasts.csv.gz from <run>/test/panel.parquet: the no-VIX columns, the realised volatility, GARCH,
    and breach strings for the no-VIX VaR and for the reference model's VaR before its scale k."""
    from export_run import hit_strings

    from risk_model.calibration import future_matrix
    from risk_model.data import load_universe

    settings = json.loads((run / "test" / "settings.json").read_text())
    ref_settings = json.loads((reference / "test" / "settings.json").read_text())
    if settings["data"] != ref_settings["data"]:
        sys.exit(f"the runs were made on different price snapshots: {settings['data']} and {ref_settings['data']}")
    u = load_universe(data, tickers, 200, 100, "all")
    if u.data_fingerprint != settings["data"]:
        sys.exit(f"price snapshot {u.data_fingerprint} is not the run's {settings['data']}")
    returns = u.prices.pct_change(fill_method=None).to_numpy()
    asset_index = {a: i for i, a in enumerate(u.prices.columns)}

    df = pd.read_parquet(run / "test" / "panel.parquet").sort_values(["t", "asset"]).reset_index(drop=True)
    out = df[["t", "date", "asset", "kind", "y_vol", "vol_garch"] + NO_VIX_COLUMNS].copy()
    out["hits_novix"] = hit_strings(df["var_lgbm_target_cal"].to_numpy(), future_matrix(df, returns, asset_index, 63))

    ref = read_forecasts(reference).sort_values(["t", "asset"]).reset_index(drop=True)
    ref_future = future_matrix(ref, returns, asset_index, 63)
    uncal = pd.DataFrame({"t": ref["t"], "asset": ref["asset"],
                          "hits_uncal": hit_strings(ref["var_lgbm_target_vix"].to_numpy(), ref_future)})
    out = out.merge(uncal, on=["t", "asset"], how="left")
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    target = run / "test" / "forecasts.csv.gz"
    out.to_csv(target, index=False, float_format="%.7g", compression={"method": "gzip", "mtime": 0})
    print(f"{target}: {len(out)} rows, {len(out.columns)} columns, {target.stat().st_size / 1e6:.1f} MB")


def load(reference: Path, run: Path) -> tuple[pd.DataFrame, dict]:
    metrics = json.loads((reference / "test" / "metrics.json").read_text())
    cfg = json.loads((reference / "test" / "settings.json").read_text())["config"]
    lags = max(0, math.ceil(cfg["horizon"] / cfg["step"]) - 1)
    ref = read_forecasts(reference)
    abl = read_forecasts(run)
    df = ref.merge(abl.drop(columns=["date", "kind"]), on=["t", "asset"], how="left", suffixes=("", "_novix"),
                   validate="one_to_one")
    # the same rows: the realised volatility and the GARCH forecast of both runs must agree (log precision: 7 digits)
    for col in ("y_vol", "vol_garch"):
        a, b = df[col].to_numpy(), df[f"{col}_novix"].to_numpy()
        both = np.isfinite(a) & np.isfinite(b)
        if not np.array_equal(np.isfinite(a), np.isfinite(b)) or not np.allclose(a[both], b[both], rtol=1e-6):
            raise SystemExit(f"{col} differs between {reference.name} and {run.name}: not the same rows")
    df["novix_vol"] = df["vol_lgbm_log_cal_garch"]
    g = df["vol_garch"].to_numpy()
    df["nocal_vol"] = np.where(np.isfinite(g), (df["vol_lgbm_log_vix"].to_numpy() + g) / 2, df["vol_lgbm_log_vix"])
    test = df[df["date"] >= pd.Timestamp(metrics["test_start"])].reset_index(drop=True)
    return test, {"lags": lags, "test_start": metrics["test_start"], "crisis_years": metrics["var"]["crisis_years"]}


def vol_rows(frame: pd.DataFrame, lags: int, joint: bool) -> list[dict]:
    rows = []
    for col, label in VOL_VARIANTS.items():
        m = point_metrics(frame["y_vol"], frame[col], with_qlike=True)
        row = {"variant": label, "column": col, **{k: m[k] for k in ("n", "mae", "rmse", "qlike", "mz_b", "mz_r2")}}
        if joint:
            row["mz_joint_p"] = mz_joint(frame, col, lags)["p_value"]
        if col != MODEL:
            r = dm_test(frame, MODEL, col, "vol", "qlike", lags)
            row["model_vs_variant"] = {k: r[k] for k in ("dates", "relative", "dm_stat", "p_value")}
        rows.append(row)
    return rows


def breach_rates(frame: pd.DataFrame, column: str, crisis: list[int]) -> dict:
    H = hits_matrix(frame[column])
    in_crisis = frame["date"].dt.year.isin(crisis).to_numpy()
    return {"breach_rate": float(np.nanmean(H)), "crisis_breach_rate": float(np.nanmean(H[in_crisis])),
            "days": int(np.isfinite(H).sum())}


def build(reference: Path, run: Path) -> dict:
    T, info = load(reference, run)
    lags, crisis = info["lags"], info["crisis_years"]
    S, P = T[T["kind"] == "stock"], T[T["kind"] == "test_pf"]
    out: dict = {"reference": reference.name, "run": run.name, "test_start": info["test_start"], "lags": lags,
                 "dates": int(T["t"].nunique()), "stocks_vol": vol_rows(S, lags, joint=True),
                 "portfolios_vol": vol_rows(P, lags, joint=False)}

    var = {}
    for name, col, hits in [("model", "var_lgbm_target_vix_cal", "hits_model"), ("no_vix", "var_lgbm_target_cal", "hits_novix"),
                            ("no_calibration", "var_lgbm_target_vix", "hits_uncal")]:
        m = point_metrics(S["y_var95"], S[col], with_qlike=False)
        var[name] = {"column": col, "mae": m["mae"], **breach_rates(S, hits, crisis)}
        if name != "model":
            r = dm_test(S, "var_lgbm_target_vix_cal", col, "var95", "ae", lags)
            var[name]["model_vs_variant"] = {k: r[k] for k in ("dates", "relative", "dm_stat", "p_value")}
    out["stocks_var95"] = var

    mdd = {}
    for name, col in [("model", "mdd_lgbm_vix"), ("no_vix", "mdd_lgbm")]:
        mdd[name] = {"column": col, "mae": point_metrics(S["y_mdd"], S[col], with_qlike=False)["mae"]}
    r = dm_test(S, "mdd_lgbm_vix", "mdd_lgbm", "mdd", "ae", lags)
    mdd["no_vix"]["model_vs_variant"] = {k: r[k] for k in ("dates", "relative", "dm_stat", "p_value")}
    out["stocks_mdd"] = mdd
    return out


def show(out: dict) -> None:
    print(f"{out['reference']} against {out['run']}: {out['dates']} decision dates from {out['test_start']}, "
          f"DM lags {out['lags']}\n")
    for group in ("stocks_vol", "portfolios_vol"):
        print(f"volatility, {group.split('_')[0]}: QLIKE, MAE; the model's change of QLIKE against the variant")
        for r in out[group]:
            d = r.get("model_vs_variant")
            tail = f"   model {d['relative'] * 100:+6.1f}%  p {d['p_value']:.3f}" if d else ""
            mz = f"  MZ joint p {r['mz_joint_p']:.3f}" if "mz_joint_p" in r else ""
            print(f"  {r['variant']:<70} {r['qlike']:.4f}  {r['mae']:.4f}{mz}{tail}")
        print()
    print("VaR 95%, stocks: breach rate (crisis years), MAE")
    for name, v in out["stocks_var95"].items():
        d = v.get("model_vs_variant")
        tail = f"   model MAE {d['relative'] * 100:+6.1f}%  p {d['p_value']:.3f}" if d else ""
        print(f"  {name:<16} {v['breach_rate']:.2%} ({v['crisis_breach_rate']:.2%})  {v['mae']:.5f}{tail}")
    d = out["stocks_mdd"]["no_vix"]["model_vs_variant"]
    print(f"\nmax drawdown, stocks: MAE model {out['stocks_mdd']['model']['mae']:.4f}, without VIX "
          f"{out['stocks_mdd']['no_vix']['mae']:.4f}; model {d['relative'] * 100:+.1f}%  p {d['p_value']:.3f}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("reference", help="the reference run, e.g. runs/2026-11-15-cloud")
    p.add_argument("run", help="the walk-forward run without VIX, e.g. runs/2026-12-20-no-vix")
    p.add_argument("--export", action="store_true", help="write <run>/test/forecasts.csv.gz from its panel.parquet")
    p.add_argument("--data", default=str(HERE / "data" / "prices"))
    p.add_argument("--tickers", default=str(HERE / "tickers.csv"))
    args = p.parse_args()
    reference, run = Path(args.reference), Path(args.run)
    if args.export:
        export(reference, run, Path(args.data), Path(args.tickers))
        return
    out = build(reference, run)
    show(out)
    (run / "test" / "ablation.json").write_text(json.dumps(out, indent=1, default=float))


if __name__ == "__main__":
    main()
