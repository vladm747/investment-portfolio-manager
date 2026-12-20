"""Risk-metric forecasting model for the Portfolio Manager: volatility, VaR 95% and maximum drawdown
over the next H trading days, for single stocks and for portfolios.

Modules:
    data         price files -> aligned panel; synthetic portfolios
    features     the 23 features (+ optional VIX); one module for training and for the service
    targets      forward metrics over days t+1 .. t+H
    baselines    the estimates the system and classical methods give at day t
    walkforward  purged expanding-window walk-forward with checkpoints
    calibration  bias correction, VaR scaling k_t and 80% intervals from matured past forecasts
    evaluate     losses, Diebold-Mariano with Newey-West, VaR coverage tests, success criteria
    final_model  training on all data and saving LightGBM text files + meta.json
"""

__version__ = "1.0.0"
