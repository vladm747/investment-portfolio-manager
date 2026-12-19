"""Turn a test run's panel.parquet into the run log kept in git: <run>/test/forecasts.csv.gz.

    python tools/export_run.py runs/2026-11-15-cloud/test/panel.parquet

panel.parquet (written by `train.py --mode test`) holds every forecast of the run: one row per decision date and asset
(stock or test portfolio), the realised values of the next 63 trading days and every method's forecast. The CSV keeps
all of it, rounded to 7 significant digits, and adds what the VaR checks need without the prices: for each row and VaR
method, the 63 days of the target window as a string of '1' (the day's return broke the VaR), '0' (it did not) and
'.' (no return that day). Yahoo Finance's terms do not allow the prices themselves to be published.

Needs the price snapshot the run was made on (data/prices, checked against the run's fingerprint).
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

from risk_model.calibration import future_matrix  # noqa: E402
from risk_model.data import load_universe  # noqa: E402

VAR_METHODS = {"model": "var_lgbm_target_vix_cal", "hist252": "var_hist252", "system": "var_system"}


def hit_strings(forecast: np.ndarray, future: np.ndarray) -> list[str]:
    hits = future < -forecast[:, None]
    valid = np.isfinite(future) & np.isfinite(forecast)[:, None]
    chars = np.where(valid, np.where(hits, "1", "0"), ".")
    return ["".join(row) for row in chars]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("panel", help="<run>/test/panel.parquet")
    p.add_argument("--data", default=str(HERE / "data" / "prices"))
    p.add_argument("--tickers", default=str(HERE / "tickers.csv"))
    args = p.parse_args()

    panel_path = Path(args.panel)
    run_test = panel_path.parent
    settings = json.loads((run_test / "settings.json").read_text())
    df = pd.read_parquet(panel_path).sort_values(["t", "asset"]).reset_index(drop=True)

    u = load_universe(Path(args.data), Path(args.tickers), 200, 100, "all")
    if u.data_fingerprint != settings["data"]:
        sys.exit(f"price snapshot {u.data_fingerprint} is not the run's {settings['data']}")
    returns = u.prices.pct_change(fill_method=None).to_numpy()
    asset_index = {a: i for i, a in enumerate(u.prices.columns)}
    future = future_matrix(df, returns, asset_index, settings["config"]["horizon"])

    out = df.copy()
    out["date"] = out["date"].dt.strftime("%Y-%m-%d")
    for name, col in VAR_METHODS.items():
        out[f"hits_{name}"] = hit_strings(df[col].to_numpy(), future)
    target = run_test / "forecasts.csv.gz"
    out.to_csv(target, index=False, float_format="%.7g", compression={"method": "gzip", "mtime": 0})
    print(f"{target}: {len(out)} rows, {len(out.columns)} columns, {target.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
