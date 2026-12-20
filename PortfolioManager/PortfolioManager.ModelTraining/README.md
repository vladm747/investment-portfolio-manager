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
| `runs/2026-12-20-no-vix/` | The same walk-forward without the VIX feature, for the ablation (see below) |
| `runs/2026-12-20-rerun/` | The reference run's test made again from the prices on 20.12.2026: its summaries only |
| `tools/` | Tables, VaR checks, the ablation and a one-date walk-through from the run logs; the comparison of two runs; the export that writes a run log |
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

## What each part of the model adds: `runs/2026-12-20-no-vix`

The model is LightGBM with the VIX feature, a bias correction exp(s²/2) and an average with GARCH(1,1). Each part is
taken away in turn on the same 318 decision dates, stocks and test portfolios:

- without GARCH, without the bias correction, LightGBM alone and VaR without its scale k: columns the reference run
  already logs (the forecast before each step);
- without VIX: a second walk-forward of this code on the same snapshot with only the VIX choice changed
  (`chosen-no-vix.json`), made on 20.12.2026 in 44 min:
  `python train.py --mode test --chosen runs/2026-12-20-no-vix/chosen-no-vix.json --out <dir>`, exported with
  `python tools/ablation.py runs/2026-11-15-cloud runs/2026-12-20-no-vix --export`. Its log keeps the no-VIX
  forecasts, the realised volatility and GARCH (checked equal to the reference run's: same rows) and the VaR breach
  strings, including those of the reference model's VaR before k.

```bash
python tools/ablation.py runs/2026-11-15-cloud runs/2026-12-20-no-vix   # seconds; writes test/ablation.json
```

| Stocks, 2000-2026 | QLIKE | Model's change, p | Portfolios QLIKE | Model's change, p |
|---|---|---|---|---|
| Model | 0.240 | | 0.297 | |
| Without GARCH(1,1) | 0.253 | −5.0%, 0.041 | 0.312 | −4.7%, 0.161 |
| Without VIX | 0.243 | −1.2%, 0.219 | 0.302 | −1.8%, 0.199 |
| Without bias correction | 0.246 | −2.4%, 0.199 | 0.303 | −2.1%, 0.314 |
| LightGBM with VIX alone (no GARCH, no bias correction) | 0.274 | −12.2%, 0.017 | 0.330 | −10.1%, 0.110 |

VaR 95% of stocks: breaches 5.07% (crisis years 5.89%) for the model, 5.04% (5.93%) without VIX, 6.55% (7.93%)
without the scale k. For stocks only the GARCH average is significant on its own; VIX (chosen on 1996-1999, where it cut QLIKE by 7.3%)
and the bias correction add 1-2% each, with the same sign for portfolios but not significantly; the bias correction and
the GARCH average together cut LightGBM's loss by 12.2% (p 0.017). Without the bias correction the joint
Mincer-Zarnowitz test rejects LightGBM's forecast (p 0.042); averaged with GARCH it does not (p 0.928). With VIX the
VaR forecast's MAE is 1.7% lower (p 0.040). Without k, VaR fails the 4-6% criterion. Thesis table 3.11.

## The reference run made again: `runs/2026-12-20-rerun`

The whole test walk-forward of the reference run made again from prices on 20.12.2026, in a fresh cloud container
(4 cores, Python 3.13.18, LightGBM 4.7.0, numpy 2.5.4, pandas 2.3.3), on snapshot `8f15ac8f575685c2` checked against
the manifest:

```bash
python train.py --mode test --chosen runs/2026-11-15-cloud/validate/chosen.json --out <dir>   # 43.9 min
python tools/compare_runs.py runs/2026-11-15-cloud <dir>
```

Result: all 11 Diebold-Mariano tests of thesis table 3.5 come out again (largest difference 7e-15), as do the stock
volatility metrics of table 3.4 and the VaR breach rates (largest relative difference 1.3e-15); all six success
criteria pass. Exported with `python tools/export_run.py <dir>/test/panel.parquet`, its run log is byte for byte the
reference run's `forecasts.csv.gz` (78,200 forecasts, SHA-256 in `runs/2026-12-20-rerun/test/forecasts.csv.gz.sha256`),
so every table built from the log comes out again too. Only the small summaries of this run are kept, in
`runs/2026-12-20-rerun/test`; `tests/test_reference_run.py` compares them and the hash with the reference run.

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
