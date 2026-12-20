"""The reference run in runs/ must give its own numbers back from its run log, without prices or training.

These read the committed run only; they take a few seconds and need no network."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parents[1]
RUN = HERE / "runs" / "2026-11-15-cloud"
NO_VIX = HERE / "runs" / "2026-12-20-no-vix"
RERUN = HERE / "runs" / "2026-12-20-rerun"
sys.path.insert(0, str(HERE / "tools"))

import ablation  # noqa: E402
import tables  # noqa: E402
import var_checks  # noqa: E402


def test_tables_reproduce_the_run(tmp_path):
    out = tables.build(RUN)
    tables.check(RUN, out)  # raises SystemExit on any difference from dm_tests.csv / metrics_vol.csv
    assert out["dates"] == 318
    assert out["garch_missing"]["stock"]["without_garch"] == 0


def same(a, b, path="", atol=1e-12):
    """Equal up to floating-point noise of other library versions; bootstrap intervals up to 0.2 percentage points,
    since a NumPy release may change how random integers are drawn."""
    if isinstance(a, dict):
        assert a.keys() == b.keys(), path
        for k in a:
            same(a[k], b[k], f"{path}.{k}", 2e-3 if k == "bootstrap_95" else atol)
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            same(x, y, f"{path}[{i}]", atol)
    elif isinstance(a, float) or isinstance(b, float):
        assert np.isclose(a, b, rtol=1e-9, atol=atol, equal_nan=True), f"{path}: {a} != {b}"
    else:
        assert a == b, path


def test_committed_summaries_are_current():
    for name, build in (("tables.json", tables.build), ("var_checks.json", var_checks.build)):
        committed = json.loads((RUN / "test" / name).read_text())
        fresh = json.loads(json.dumps(build(RUN), default=float))
        same(committed, fresh, name)
    committed = json.loads((NO_VIX / "test" / "ablation.json").read_text())
    same(committed, json.loads(json.dumps(ablation.build(RUN, NO_VIX), default=float)), "ablation.json")


def test_ablation_compares_the_same_rows_and_gives_the_no_vix_runs_own_numbers():
    out = ablation.build(RUN, NO_VIX)  # raises SystemExit unless the realised values and GARCH of both runs agree
    assert out["dates"] == 318
    own = pd.read_csv(NO_VIX / "test" / "metrics_vol.csv").query("group == 'stocks'").set_index("method")
    row = next(r for r in out["stocks_vol"] if r["column"] == "novix_vol")
    for k in ("n", "mae", "rmse", "qlike"):
        assert np.isclose(row[k], own.loc["vol_lgbm_log_cal_garch", k], rtol=1e-6), k
    novix = json.loads((NO_VIX / "test" / "metrics.json").read_text())["var"]
    assert np.isclose(out["stocks_var95"]["no_vix"]["breach_rate"], novix["model"]["breach_rate"], rtol=1e-6)
    assert np.isclose(out["stocks_var95"]["no_vix"]["crisis_breach_rate"], novix["model_crisis"]["breach_rate"], rtol=1e-6)


def test_var_rates_match_the_run():
    metrics = json.loads((RUN / "test" / "metrics.json").read_text())["var"]
    out = var_checks.build(RUN)
    assert np.isclose(out["model"]["breach_rate"], metrics["model"]["breach_rate"])
    assert np.isclose(out["hist252"]["breach_rate"], metrics["hist252"]["breach_rate"])
    assert np.isclose(out["model"]["crisis_rate"], metrics["model_crisis"]["breach_rate"])
    assert np.isclose(out["model_portfolios_rate"], metrics["model_portfolios"]["breach_rate"])


def test_one_date_walkthrough_matches_the_run():
    res = subprocess.run([sys.executable, str(HERE / "tools" / "explain_date.py"), str(RUN), "--date", "2008-09-15"],
                         capture_output=True, text=True, check=True)
    assert "All recomputed values match the run." in res.stdout


def test_the_run_made_again_from_prices_gives_table_3_5_back():
    """runs/2026-12-20-rerun is train.py --mode test run again on the same snapshot: same tests, metrics, criteria."""
    done = subprocess.run([sys.executable, str(HERE / "tools" / "compare_runs.py"), str(RUN), str(RERUN)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "the two runs agree" in done.stdout
    ours = json.loads((RERUN / "test" / "criteria.json").read_text())
    theirs = json.loads((RUN / "test" / "criteria.json").read_text())
    assert ours.keys() == theirs.keys() and all(c["passed"] for c in ours.values())
    same(ours, theirs, atol=1e-9)
    log = (RUN / "test" / "forecasts.csv.gz").read_bytes()
    assert hashlib.sha256(log).hexdigest() == (RERUN / "test" / "forecasts.csv.gz.sha256").read_text().split()[0]
