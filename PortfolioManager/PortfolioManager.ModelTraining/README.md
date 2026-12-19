# Risk model training (risk-v1)

The code that trains and evaluates the risk forecast of the math service, and the reference run every number of the
thesis comes from. A LightGBM model forecasts, for a stock or a portfolio over the next 63 trading days (3 months):
annualised volatility (averaged with GARCH(1,1)), one-day VaR 95% and maximum drawdown, each with an 80% interval.

`PortfolioManager.MathModule/models/risk-v1` is the output of `train.py --mode final` on the reference run below; the
service only reads it.

## What is here

| Path | What it is |
|---|---|
| `train.py` | Runs the modes `quick`, `validate`, `test`, `final` (see below) |
| `risk_model/` | Features, targets, baselines, walk-forward, calibration, evaluation, final model, prediction |
| `download_yahoo.py`, `tickers.csv` | Downloads the price snapshot from Yahoo Finance, one CSV per ticker, with a manifest |
| `data/prices/manifest.json` | SHA-256 of every price file of snapshot `8f15ac8f575685c2`; the prices themselves are not in git |
| `data/prices/quality_report.csv` | Checks of that snapshot: gaps against the S&P 500 calendar, moves over 40%, stale quotes |
| `runs/2026-11-15-cloud/` | The reference run (validate + test), see below |
| `tools/` | Tables, VaR checks and a one-date walk-through from the run log; the export that writes the run log |
| `tests/` | Leak tests, the identity of the service's copies, and the reference run giving its own numbers back |
| `colab_train.ipynb` | The same steps in Google Colab |

## The reference run: `runs/2026-11-15-cloud`

Made on 15.11.2026 with this code (unchanged since) on snapshot `8f15ac8f575685c2` (100 stocks, 1990-01-02 ..
2026-11-13), in a 4-core cloud container: Python 3.13.18, LightGBM 4.7.0, NumPy 2.5.4, pandas 3.1.1, scikit-learn
1.9.1, yfinance 1.8.0. Command: `python train.py --mode all --out runs/2026-11-15-cloud` (validate 17 min, test
53 min, final under a minute).

| File | Content |
|---|---|
| `validate/validation_journal.csv` | All 16 variants tried on 1996-1999 (objective x VIX x GARCH average x VaR method) and their losses |
| `validate/chosen.json` | The variant chosen and the rule it was chosen by |
| `test/settings.json` | Every setting of the run, the data fingerprint and the assets |
| `test/forecasts.csv.gz` | **The run log**: every forecast of the walk-forward, 391 decision dates from 1994 x 100 stocks and 100 test portfolios (78,200 rows), the realised values and the daily VaR breaches of each 63-day window |
| `test/dm_tests.csv`, `metrics_*.csv`, `metrics.json`, `criteria.json`, `report.md` | What `train.py --mode test` reported |
| `test/calibration_factors.csv` | The bias correction s² and the VaR scale k on every decision date |
| `test/portfolios.json` | The 100 test portfolios (stocks and Dirichlet weights) |
| `test/tables.json`, `test/var_checks.json` | Written by `tools/tables.py` and `tools/var_checks.py` |

The evaluation starts on 2000-01-01 (318 decision dates); 1994-1999 only build the history the calibration needs.

## Reproducing the numbers

From the run log alone (no prices, no training; seconds):

```bash
pip install -r requirements.txt
python tools/tables.py runs/2026-11-15-cloud --check    # the run's tables; --check fails unless its 11
                                                        # Diebold-Mariano tests and stock metrics come out again
python tools/var_checks.py runs/2026-11-15-cloud        # VaR: per-stock tests, block-bootstrap interval
python tools/explain_date.py runs/2026-11-15-cloud --date 2008-09-15 --asset AAPL
python -m pytest -q tests                               # all of the above as tests
```

`tables.py` adds what the report of the run does not have: the model without its GARCH half on the same dates, how
often GARCH gave no value (never, in this run), the joint Mincer-Zarnowitz test, the portfolio methods on their common
sample, and the portfolio method chosen on 2000-2012 and evaluated on 2013 onwards. `explain_date.py` shows for one
decision date that the training samples and the calibration use only windows that ended by that date, and recomputes
the forecast from the logged parts.

With the price snapshot in `data/prices`:

```bash
python train.py --mode final --out runs/2026-11-15-cloud --models models/risk-v1   # under a minute
```

gives the model in `PortfolioManager.MathModule/models/risk-v1` back: the same trees, leaf values equal up to the last
bits of a double, predictions equal within 2e-16 (checked 19.12.2026). Running `validate` and `test` again gives the
same conclusions; on other hardware the numbers differ from the third decimal on, because LightGBM's results depend on
the number of threads (a Colab run on the same snapshot on 15.11.2026 did exactly that).

Yahoo Finance revises past adjusted closes, so a fresh download is a new snapshot with a new fingerprint; the run's
exact numbers need snapshot `8f15ac8f575685c2` (its files are listed with their SHA-256 in the manifest). Yahoo's
terms do not allow the prices to be redistributed, so they are not in git. Every result records the fingerprint it
was made on, and `tools/export_run.py` refuses a snapshot with another one.

## The modes

- **validate**: decision dates every 21 trading days from 1994 to 1999 (1994-1995 only build up the calibration
  history). Tries 16 variants: volatility trained on ln σ with a bias correction or with a gamma loss, VaR by a
  calibrated scale k or by quantile regression, with or without VIX, with or without averaging with GARCH(1,1). Chooses
  on 1996-1999: volatility by the lowest QLIKE, VaR by the breach rate closest to 5%.
- **test**: the chosen variant on every decision date up to the last one whose 63-day result is known. Evaluation from
  2000: MAE, RMSE, QLIKE, Mincer-Zarnowitz, Diebold-Mariano with Newey-West, VaR breaches with the Kupiec and
  Christoffersen tests, 80% intervals; by period, for the 20 pilot stocks and for the 100 held-out portfolios (direct
  forecast and via the stocks' covariance). Checks the success criteria fixed before training (`criteria.json`).
- **final**: trains on all data with a known result and writes `vol.txt`, `var95.txt`, `mdd.txt` (LightGBM text, no
  pickle) and `meta.json` (features, chosen variant, s², k and interval ratios from the last test date, feature ranges
  for the out-of-domain flag, library versions, data fingerprint, the test results).
- **quick**: a short run of all three on 20 + 20 portfolios and 1997-2001, to check that everything runs.

Every decision date is saved as soon as it is done (`results/<mode>/forecasts/`); an interrupted run continues.

## Baselines

| Measure | Baselines |
|---|---|
| Volatility | sample over the whole history (what the system showed before), 252 days, EWMA (λ 0.94), GARCH(1,1) on 10 years |
| VaR 95% | parametric over the whole history (the system before), historical 252 days |
| Maximum drawdown | the last 63 days; the whole history (the system before) |

## The service's copies

`PortfolioManager.MathModule/app/forecast/features.py` is `risk_model/features.py` below its docstring, and its
`garch.py` computes what `risk_model/baselines.garch_vol` computes, also reporting the optimiser's convergence flag
(the forecast response shows `garchUsed` and `garchConverged`). `tests/test_service_copies.py` fails if they drift
apart: the features file must be the same text, and GARCH must give the same bits on simulated returns. The
service's own `tests/test_forecast.py` compares its forecasts with what `risk_model/predict.py` gives for the same
prices (`tests/data/make_forecast_fixture.py` writes those numbers).
