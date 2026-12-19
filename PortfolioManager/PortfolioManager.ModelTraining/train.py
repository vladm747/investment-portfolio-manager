"""Train and evaluate the risk-forecasting model (volatility, VaR 95%, max drawdown over the next 63 trading days).

Run the modes in order (each saves its results; an interrupted run continues where it stopped):

    python train.py --mode quick      # smoke test, ~10 min: small universe, 1997-2001; checks that everything runs
    python train.py --mode validate   # 1994-1999: tries 16 variants, picks 4 settings on 1996-1999 -> chosen.json
    python train.py --mode test       # 1994-today with the chosen settings; evaluation from 2000 -> report.md
    python train.py --mode final      # trains on all data, saves models/risk-v1 (LightGBM text + meta.json)
    python train.py --mode all        # validate, test and final one after another

Robustness checks from the plan use the same code with other flags, each into its own --out folder:
    --step 63 (no overlapping windows), --horizon 21 (one month), --universe pilot20 (the pilot's 20 stocks).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
import warnings
from pathlib import Path

# Colab pairs LightGBM 4.5 with scikit-learn 1.6+, which warns on every fit about a renamed argument; harmless.
warnings.filterwarnings("ignore", message=".*force_all_finite.*")
warnings.filterwarnings("ignore", message=".*does not have valid feature names.*")

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from risk_model import calibration as cal  # noqa: E402
from risk_model import evaluate as ev  # noqa: E402
from risk_model.data import load_universe, save_portfolios  # noqa: E402
from risk_model.final_model import train_final  # noqa: E402
from risk_model.walkforward import Config, run, suffix  # noqa: E402

DEFAULT_CHOSEN = {"vol_objective": "log", "var_method": "target", "vix": False, "garch_blend": False}


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------- column names of the variants ----------------
def vol_col(objective: str, vix: bool, blend: bool) -> str:
    name = f"vol_lgbm_{objective}{suffix(vix)}" + ("_cal" if objective == "log" else "")
    return name + ("_garch" if blend else "")


def var_col(method: str, vix: bool) -> str:
    return f"var_lgbm_{method}{suffix(vix)}" + ("_cal" if method == "target" else "")


def mdd_col(vix: bool) -> str:
    return f"mdd_lgbm{suffix(vix)}"


def main_cols(chosen: dict) -> dict:
    return {"vol": vol_col(chosen["vol_objective"], chosen["vix"], chosen["garch_blend"]),
            "var95": var_col(chosen["var_method"], chosen["vix"]),
            "mdd": mdd_col(chosen["vix"])}


# ---------------- shared post-processing ----------------
def postprocess(df: pd.DataFrame, universe, cfg: Config):
    """Calibrate (bias correction, VaR k_t) and add GARCH blends, in time order, from matured forecasts only."""
    df = df.sort_values(["t", "asset"]).reset_index(drop=True)
    returns = universe.prices.pct_change(fill_method=None).to_numpy()
    asset_index = {a: i for i, a in enumerate(universe.prices.columns)}
    future = cal.future_matrix(df, returns, asset_index, cfg.horizon)
    logvol = [c for c in df.columns if c.startswith("vol_lgbm_log") or c == "vol_ridge"]
    varc = [c for c in df.columns if c.startswith("var_lgbm_target")]
    df, factors = cal.calibrate(df, future, cfg.horizon, logvol, varc)
    if "vol_garch" in df:
        for obj in cfg.vol_objectives:
            for vix in cfg.vix_options:
                cal.add_blend(df, vol_col(obj, vix, False))
    return df, future, factors


def make_config(args, **overrides) -> Config:
    cfg = Config(horizon=args.horizon, step=args.step, sample_step=args.sample_step, garch=not args.no_garch,
                 with_returns=args.with_returns, n_jobs=args.jobs)
    for k, v in overrides.items():
        setattr(cfg, k, v)
    return cfg


def load_data(args, n_train=None, n_test=None):
    t0 = time.time()
    u = load_universe(args.data, args.tickers, n_train if n_train is not None else args.train_portfolios,
                      n_test if n_test is not None else args.test_portfolios, args.universe)
    log(f"data: {len(u.stocks)} stocks, {int((u.kinds == 'train_pf').sum())} training and "
        f"{int((u.kinds == 'test_pf').sum())} test portfolios, {u.prices.index[0].date()} .. {u.prices.index[-1].date()}, "
        f"snapshot {u.data_fingerprint} ({time.time() - t0:.0f}s)")
    return u


# ---------------- validate: pick 4 settings on 1996-1999 ----------------
def select(df: pd.DataFrame, future: np.ndarray, cfg: Config, start: str, end: str, out: Path) -> dict:
    period = (df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))
    has_garch = "vol_garch" in df
    rows = []
    for obj in cfg.vol_objectives:
        for vix in cfg.vix_options:
            for blend in ([False, True] if has_garch else [False]):
                vc = vol_col(obj, vix, blend)
                vm = ev.point_metrics(df.loc[period, "y_vol"], df.loc[period, vc], with_qlike=True)
                for method in cfg.var_methods:
                    xc = var_col(method, vix)
                    cov = ev.var_coverage(df[period].reset_index(drop=True), future[period.to_numpy()], xc, cfg.horizon, cfg.step)
                    xm = ev.point_metrics(df.loc[period, "y_var95"], df.loc[period, xc], with_qlike=False)
                    mm = ev.point_metrics(df.loc[period, "y_mdd"], df.loc[period, mdd_col(vix)], with_qlike=False)
                    rows.append({
                        "vol_objective": obj, "vix": vix, "garch_blend": blend, "var_method": method,
                        "vol_column": vc, "vol_qlike": vm.get("qlike"), "vol_mae": vm.get("mae"),
                        "var_column": xc, "var_breach_rate": cov["breach_rate"], "var_mae": xm.get("mae"),
                        "mdd_mae": mm.get("mae"),
                    })
    journal = pd.DataFrame(rows)
    journal.to_csv(out / "validation_journal.csv", index=False)
    best_vol = journal.sort_values("vol_qlike").iloc[0]
    same_vix = journal[(journal["vix"] == best_vol["vix"]) & (journal["vol_column"] == best_vol["vol_column"])].copy()
    same_vix["breach_gap"] = (same_vix["var_breach_rate"] - 0.05).abs()
    best_var = same_vix.sort_values(["breach_gap", "var_mae"]).iloc[0]
    chosen = {
        "vol_objective": str(best_vol["vol_objective"]), "vix": bool(best_vol["vix"]),
        "garch_blend": bool(best_vol["garch_blend"]), "var_method": str(best_var["var_method"]),
        "validation_period": [start, end], "variants_tried": int(len(journal)),
        "rule": "volatility: lowest QLIKE over objective x VIX x GARCH blend; VaR: breach rate closest to 5% "
                "(then lower MAE) with the same VIX choice",
    }
    (out / "chosen.json").write_text(json.dumps(chosen, indent=1))
    log("\nvalidation journal (%s .. %s):" % (start, end))
    log(journal[["vol_objective", "vix", "garch_blend", "var_method", "vol_qlike", "var_breach_rate", "var_mae", "mdd_mae"]]
        .round(4).to_string(index=False))
    log(f"\nchosen: {json.dumps({k: chosen[k] for k in DEFAULT_CHOSEN})}")
    return chosen


def mode_validate(args, out: Path, universe=None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    universe = universe or load_data(args)
    cfg = make_config(args, forecast_start=args.forecast_start, forecast_end=args.valid_end,
                      vol_objectives=("log", "gamma"), var_methods=("target", "quantile"), vix_options=(False, True))
    df = run(universe, cfg, out, log)
    df, future, _ = postprocess(df, universe, cfg)
    return select(df, future, cfg, args.valid_start, args.valid_end, out)


# ---------------- test: the main experiment ----------------
def evaluate_test(df, future, universe, cfg: Config, chosen: dict, start: str, out: Path) -> dict:
    main = main_cols(chosen)
    lags = max(0, math.ceil(cfg.horizon / cfg.step) - 1)
    interval_factors = {}
    for target, col in main.items():
        f = cal.add_intervals(df, col, target, cfg.horizon)
        if len(f):
            interval_factors[target] = [float(f["lo_ratio"].iloc[-1]), float(f["hi_ratio"].iloc[-1])]

    returns = universe.prices.pct_change(fill_method=None)
    if (df["kind"] == "test_pf").any():
        df["vol_cov"] = ev.covariance_method(df, main["vol"], universe.portfolio_weights, returns[universe.stocks])

    test = (df["date"] >= pd.Timestamp(start)).to_numpy()
    T = df[test].reset_index(drop=True)
    FT = future[test]
    stocks = (T["kind"] == "stock").to_numpy()
    pfs = (T["kind"] == "test_pf").to_numpy()
    masks = ev.period_masks(T, start, universe.pilot20)

    vol_methods = [main["vol"], "vol_ridge_cal", "vol_system", "vol_252", "vol_ewma", "vol_garch", "vol_cov"]
    var_methods = [main["var95"], "var_lgbm_target" + suffix(chosen["vix"]), "var_ridge", "var_system", "var_hist252"]
    mdd_methods = [main["mdd"], "mdd_ridge", "mdd_hist", "mdd_system"]
    tables = {
        "vol": ev.metric_table(T, masks, "vol", [c for c in dict.fromkeys(vol_methods) if c in T]),
        "var95": ev.metric_table(T, masks, "var95", [c for c in dict.fromkeys(var_methods) if c in T]),
        "mdd": ev.metric_table(T, masks, "mdd", [c for c in dict.fromkeys(mdd_methods) if c in T]),
    }
    for name, table in tables.items():
        table.to_csv(out / f"metrics_{name}.csv", index=False)

    S = T[stocks]
    dm = {
        "vol_vs_ewma_qlike": ev.dm_test(S, main["vol"], "vol_ewma", "vol", "qlike", lags),
        "vol_vs_system_qlike": ev.dm_test(S, main["vol"], "vol_system", "vol", "qlike", lags),
        "vol_vs_system_ae": ev.dm_test(S, main["vol"], "vol_system", "vol", "ae", lags),
        "vol_vs_252_qlike": ev.dm_test(S, main["vol"], "vol_252", "vol", "qlike", lags),
        "var_vs_hist252_ae": ev.dm_test(S, main["var95"], "var_hist252", "var95", "ae", lags),
        "var_vs_system_ae": ev.dm_test(S, main["var95"], "var_system", "var95", "ae", lags),
        "mdd_vs_hist_ae": ev.dm_test(S, main["mdd"], "mdd_hist", "mdd", "ae", lags),
    }
    if "vol_garch" in T:
        dm["vol_vs_garch_qlike"] = ev.dm_test(S, main["vol"], "vol_garch", "vol", "qlike", lags)
    if pfs.any():
        P = T[pfs]
        dm["portfolio_vol_vs_ewma_qlike"] = ev.dm_test(P, main["vol"], "vol_ewma", "vol", "qlike", lags)
        dm["portfolio_vol_vs_system_qlike"] = ev.dm_test(P, main["vol"], "vol_system", "vol", "qlike", lags)
        dm["portfolio_cov_vs_direct_qlike"] = ev.dm_test(P, "vol_cov", main["vol"], "vol", "qlike", lags)
    pd.DataFrame([{"test": k, **v} for k, v in dm.items()]).to_csv(out / "dm_tests.csv", index=False)

    crisis = [y for y in ev.crisis_years(universe.index_close)
              if pd.Timestamp(start).year <= y <= S["date"].max().year]
    in_crisis = S["date"].dt.year.isin(crisis).to_numpy()
    FS = FT[stocks]
    var_res = {"crisis_years": crisis}
    for label, col in [("model", main["var95"]), ("hist252", "var_hist252"), ("system", "var_system")]:
        var_res[label] = ev.var_coverage(S.reset_index(drop=True), FS, col, cfg.horizon, cfg.step)
        var_res[f"{label}_crisis"] = ev.var_coverage(S[in_crisis].reset_index(drop=True), FS[in_crisis], col, cfg.horizon, cfg.step)
    if pfs.any():
        var_res["model_portfolios"] = ev.var_coverage(T[pfs].reset_index(drop=True), FT[pfs], main["var95"], cfg.horizon, cfg.step)

    intervals = {t: ev.interval_coverage(S, c, t) for t, c in main.items()}
    results = {"chosen": chosen, "columns": main, "test_start": start, "dm": dm, "var": var_res, "intervals": intervals,
               "interval_ratios_latest": interval_factors}
    if pfs.any():
        P = T[pfs]
        q_direct = ev.point_metrics(P["y_vol"], P[main["vol"]], True).get("qlike")
        q_cov = ev.point_metrics(P["y_vol"], P["vol_cov"], True).get("qlike")
        results["portfolio"] = {"qlike_direct": q_direct, "qlike_covariance": q_cov,
                                "method_for_system": "covariance" if (q_cov or np.inf) < (q_direct or np.inf) else "direct"}
    results["criteria"] = ev.check_criteria(results)
    (out / "metrics.json").write_text(json.dumps(results, indent=1, default=float))
    (out / "criteria.json").write_text(json.dumps(results["criteria"], indent=1, default=float))
    write_report(results, tables, out)
    return results


def write_report(r: dict, tables: dict, out: Path) -> None:
    """A short Ukrainian summary for the thesis; the full numbers are in the CSV and JSON files next to it."""
    def tbl(df, cols):
        d = df[df["group"] == "stocks"][["method"] + [c for c in cols if c in df]].round(4)
        try:
            return d.to_markdown(index=False)
        except ImportError:  # pandas needs the optional `tabulate` package for markdown
            return d.to_string(index=False)

    lines = [
        "# Результати walk-forward тесту",
        "",
        f"Тест з {r['test_start']}; обрані налаштування: {json.dumps({k: r['chosen'][k] for k in DEFAULT_CHOSEN}, ensure_ascii=False)}.",
        "",
        "## Волатильність, акції", "", tbl(tables["vol"], ["n", "mae", "rmse", "qlike", "mz_b", "mz_r2"]), "",
        "## VaR 95%, акції", "", tbl(tables["var95"], ["n", "mae", "bias", "spearman"]), "",
        f"Частка пробоїв: модель {r['var']['model']['breach_rate']:.2%}, історичний VaR 252 дні "
        f"{r['var']['hist252']['breach_rate']:.2%}, параметричний VaR системи {r['var']['system']['breach_rate']:.2%}. "
        f"Кризові роки ({', '.join(map(str, r['var']['crisis_years']))}): модель {r['var']['model_crisis']['breach_rate']:.2%}, "
        f"історичний {r['var']['hist252_crisis']['breach_rate']:.2%}. Тест Купієця p = {r['var']['model']['kupiec_p']:.3f}, "
        f"Крістофферсена p = {r['var']['model']['christoffersen_p']:.3f}.",
        "",
        "## Максимальна просадка, акції", "", tbl(tables["mdd"], ["n", "mae", "rmse", "spearman"]), "",
        "## Тести Дібольда–Маріано (поправка Ньюї–Веста)", "",
        pd.DataFrame([{"test": k, **v} for k, v in r["dm"].items()])[["test", "dates", "relative", "dm_stat", "p_value"]]
        .round(4).to_string(index=False),
        "",
        "## Критерії успіху", "",
    ]
    for name, c in r["criteria"].items():
        lines.append(f"- {'✅' if c['passed'] else '❌'} {name}: {c['rule']}")
    if "portfolio" in r:
        p = r["portfolio"]
        lines += ["", f"Портфелі: QLIKE прямого способу {p['qlike_direct']:.4f}, через коваріацію {p['qlike_covariance']:.4f}; "
                      f"у систему йде спосіб «{p['method_for_system']}»."]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def latest_calibration(df: pd.DataFrame, factors: pd.DataFrame, chosen: dict, interval_ratios: dict) -> dict:
    last = factors.iloc[-1]
    sx = suffix(chosen["vix"])
    return {
        "s2": float(last.get(f"s2__vol_lgbm_log{sx}", 0.0)),
        "k": float(last.get(f"k__var_lgbm_target{sx}", 1.0)),
        "intervals": interval_ratios,
        "as_of": str(pd.Timestamp(last["date"]).date()),
    }


def mode_test(args, out: Path, chosen: dict, universe=None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    universe = universe or load_data(args)
    save_portfolios(universe, out / "portfolios.json")
    cfg = make_config(args, forecast_start=args.forecast_start, forecast_end=args.forecast_end,
                      vol_objectives=(chosen["vol_objective"],), var_methods=(chosen["var_method"],),
                      vix_options=(chosen["vix"],))
    df = run(universe, cfg, out, log)
    df, future, factors = postprocess(df, universe, cfg)
    results = evaluate_test(df, future, universe, cfg, chosen, args.test_start, out)
    factors.to_csv(out / "calibration_factors.csv", index=False)
    calib = latest_calibration(df, factors, chosen, results["interval_ratios_latest"])
    (out / "calibration_latest.json").write_text(json.dumps(calib, indent=1))
    df.to_parquet(out / "panel.parquet", index=False)
    log("\n" + (out / "report.md").read_text(encoding="utf-8"))
    return results


# ---------------- final ----------------
def mode_final(args, out: Path, chosen: dict, test_dir: Path | None, universe=None) -> Path:
    universe = universe or load_data(args)
    cfg = make_config(args)
    calib, summary = {"s2": 0.0, "k": 1.0, "intervals": {}}, {}
    if test_dir and (test_dir / "calibration_latest.json").exists():
        calib = json.loads((test_dir / "calibration_latest.json").read_text())
        metrics = json.loads((test_dir / "metrics.json").read_text())
        summary = {"test_start": metrics["test_start"], "criteria": {k: v["passed"] for k, v in metrics["criteria"].items()},
                   "var_breach_rate": metrics["var"]["model"]["breach_rate"],
                   "dm": {k: {"relative": v.get("relative"), "p_value": v.get("p_value")} for k, v in metrics["dm"].items()}}
    else:
        log("WARNING: no test results found: the model is saved without bias correction, VaR scaling and intervals. "
            "Run --mode test first.")
    model_dir = train_final(universe, chosen, cfg, out, calib, summary, log)
    sample_forecast(model_dir, universe)
    return model_dir


def sample_forecast(model_dir: Path, universe) -> None:
    from risk_model.predict import RiskModel

    model = RiskModel(model_dir)
    stocks = universe.prices[universe.stocks]
    examples = {"AAPL 40% + MSFT 30% + KO 30%": {"AAPL": 0.4, "MSFT": 0.3, "KO": 0.3},
                "10 stocks equally": {s: 0.1 for s in universe.stocks[:10]}}
    for name, w in examples.items():
        w = {k: v for k, v in w.items() if k in stocks}
        if len(w) < 2:
            continue
        res = model.forecast_portfolio(stocks.iloc[-800:], w, universe.index_close.iloc[-800:],
                                       None if universe.vix is None else universe.vix.iloc[-800:])
        log(f"\nforecast for the next {model.horizon} trading days from {stocks.index[-1].date()}: {name}")
        log(res.round(4).to_string())


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", required=True, choices=["quick", "validate", "test", "final", "all"])
    p.add_argument("--data", default=str(HERE / "data" / "prices"))
    p.add_argument("--tickers", default=str(HERE / "tickers.csv"))
    p.add_argument("--out", default=str(HERE / "results"), help="results folder (subfolders per mode)")
    p.add_argument("--models", default=str(HERE / "models" / "risk-v1"), help="where --mode final saves the model")
    p.add_argument("--chosen", default=None, help="chosen.json to use instead of <out>/validate/chosen.json")
    p.add_argument("--horizon", type=int, default=63)
    p.add_argument("--step", type=int, default=21)
    p.add_argument("--sample-step", type=int, default=5)
    p.add_argument("--universe", default="all", choices=["all", "pilot20"])
    p.add_argument("--train-portfolios", type=int, default=200)
    p.add_argument("--test-portfolios", type=int, default=100)
    p.add_argument("--forecast-start", default="1994-01-01", help="first decision date (1994-95 warm up the calibration)")
    p.add_argument("--forecast-end", default=None)
    p.add_argument("--valid-start", default="1996-01-01")
    p.add_argument("--valid-end", default="1999-12-31")
    p.add_argument("--test-start", default="2000-01-01")
    p.add_argument("--no-garch", action="store_true", help="skip GARCH (faster; drops one baseline and the blend option)")
    p.add_argument("--with-returns", action="store_true", help="also forecast returns (views for Black-Litterman)")
    p.add_argument("--jobs", type=int, default=-1, help="processes for GARCH fits")
    args = p.parse_args()
    out = Path(args.out)
    t0 = time.time()

    if args.mode == "quick":
        args.train_portfolios, args.test_portfolios = 20, 20
        args.forecast_start, args.valid_start, args.valid_end, args.test_start = "1997-01-01", "1997-01-01", "1999-12-31", "2000-01-01"
        args.forecast_end = "2001-12-31"
        q = out / "quick"
        universe = load_data(args)
        chosen = mode_validate(args, q / "validate", universe)
        mode_test(args, q / "test", chosen, universe)
        mode_final(args, q / "model", chosen, q / "test", universe)
        log(f"\nquick run finished in {(time.time() - t0) / 60:.1f} min: everything works; results in {q}")
        return 0

    chosen_path = Path(args.chosen) if args.chosen else out / "validate" / "chosen.json"
    if args.mode in ("validate", "all"):
        mode_validate(args, out / "validate")
    if args.mode in ("test", "final", "all"):
        if chosen_path.exists():
            chosen = json.loads(chosen_path.read_text())
        else:
            log(f"WARNING: {chosen_path} not found (run --mode validate first); using defaults {DEFAULT_CHOSEN}")
            chosen = dict(DEFAULT_CHOSEN)
        if args.mode in ("test", "all"):
            mode_test(args, out / "test", chosen)
        if args.mode in ("final", "all"):
            mode_final(args, Path(args.models), chosen, out / "test")
    log(f"\nfinished in {(time.time() - t0) / 60:.1f} min")
    return 0


if __name__ == "__main__":
    sys.exit(main())
