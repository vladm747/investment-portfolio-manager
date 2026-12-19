"""The reference run in runs/ must give its own numbers back from its run log, without prices or training.

These read the committed run only; they take a few seconds and need no network."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parents[1]
RUN = HERE / "runs" / "2026-11-15-cloud"
sys.path.insert(0, str(HERE / "tools"))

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
