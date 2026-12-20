"""Compare two test runs made with `train.py --mode test`: is the second one the first one again?

    python tools/compare_runs.py runs/2026-11-15-cloud runs/2026-12-20-rerun

Prints the Diebold-Mariano tests of both runs side by side (table 3.5 of the thesis is the first run's), the stock
volatility metrics and the VaR breach rates, with the largest difference of each. Exits with an error if a relative
change, DM statistic or p-value differs by more than --tol (default 1e-6), or a metric by more than --tol relatively.

A run made again on the same price snapshot with the same library versions and the same number of threads gives the
same numbers; with another number of threads LightGBM's histograms are summed in another order and the numbers move
in the third decimal, the conclusions do not.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd


def load(run: Path) -> dict:
    test = run / "test"
    return {"settings": json.loads((test / "settings.json").read_text()),
            "dm": pd.read_csv(test / "dm_tests.csv").set_index("test"),
            "vol": pd.read_csv(test / "metrics_vol.csv").query("group == 'stocks'").set_index("method"),
            "var": json.loads((test / "metrics.json").read_text())["var"]}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("first")
    p.add_argument("second")
    p.add_argument("--tol", type=float, default=1e-6)
    args = p.parse_args()
    a, b = load(Path(args.first)), load(Path(args.second))
    if a["settings"]["data"] != b["settings"]["data"]:
        sys.exit(f"different price snapshots: {a['settings']['data']} and {b['settings']['data']}")
    if a["settings"]["config"] != b["settings"]["config"]:
        sys.exit("different settings: compare settings.json of the two runs")
    print(f"snapshot {a['settings']['data']}, same settings\n")

    worst = 0.0
    print(f"{'Diebold-Mariano test':<32} {'change, %':>21} {'DM':>17} {'p-value':>19}")
    for name in a["dm"].index:
        if name not in b["dm"].index:
            sys.exit(f"{name} is missing from {args.second}")
        x, y = a["dm"].loc[name], b["dm"].loc[name]
        worst = max(worst, *(abs(x[k] - y[k]) for k in ("relative", "dm_stat", "p_value")))
        print(f"{name:<32} {x['relative'] * 100:10.4f} {y['relative'] * 100:10.4f} {x['dm_stat']:8.4f} {y['dm_stat']:8.4f}"
              f" {x['p_value']:9.6f} {y['p_value']:9.6f}")
    print(f"largest difference: {worst:.2e}\n")

    worst_metric = 0.0
    print(f"{'stocks, volatility':<32} {'QLIKE':>21} {'MAE':>21}")
    for method in a["vol"].index:
        x, y = a["vol"].loc[method], b["vol"].loc[method]
        for k in ("qlike", "mae", "rmse", "mz_b"):
            worst_metric = max(worst_metric, abs(x[k] / y[k] - 1))
        print(f"{method:<32} {x['qlike']:10.6f} {y['qlike']:10.6f} {x['mae']:10.6f} {y['mae']:10.6f}")
    for label in ("model", "hist252", "system", "model_crisis"):
        x, y = a["var"][label]["breach_rate"], b["var"][label]["breach_rate"]
        worst_metric = max(worst_metric, abs(x / y - 1))
        print(f"VaR breach rate, {label:<15} {x:10.6%} {y:10.6%}")
    print(f"largest relative difference: {worst_metric:.2e}")

    if worst > args.tol or worst_metric > args.tol:
        sys.exit(f"the runs differ by more than {args.tol}")
    print(f"\nthe two runs agree within {args.tol}")


if __name__ == "__main__":
    main()
