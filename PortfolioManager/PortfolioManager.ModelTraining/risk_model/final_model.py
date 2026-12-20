"""Train the production model on all data whose targets are known and save it as plain files:

    <dir>/vol.txt, var95.txt, mdd.txt   LightGBM boosters in LightGBM's own text format (no pickle: pickle runs code
                                        when loaded and breaks between library versions)
    <dir>/meta.json                     feature order, chosen variants, corrections s^2 and k, interval ratios,
                                        training period, feature ranges, library versions, walk-forward summary
"""
from __future__ import annotations

import json
import platform
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .data import Universe
from .features import BASE_FEATURES, VIX_FEATURE
from .walkforward import Config, Panel, fit_models, quantile_offsets, suffix, training_rows

FILES = {"vol": "vol.txt", "var95": "var95.txt", "mdd": "mdd.txt"}


def _versions() -> dict:
    import lightgbm
    import pandas
    import sklearn

    return {"python": platform.python_version(), "lightgbm": lightgbm.__version__, "numpy": np.__version__,
            "pandas": pandas.__version__, "scikit_learn": sklearn.__version__}


def train_final(universe: Universe, chosen: dict, cfg: Config, model_dir: Path, calibration: dict,
                walk_forward_summary: dict | None = None, log=print) -> Path:
    model_dir = Path(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    use_vix = bool(chosen["vix"])
    final_cfg = Config(
        horizon=cfg.horizon, step=cfg.step, sample_step=cfg.sample_step,
        vol_objectives=(chosen["vol_objective"],), var_methods=(chosen["var_method"],), vix_options=(use_vix,),
        garch=False, quantile_days=cfg.quantile_days, lgb_params=cfg.lgb_params,
    )
    log("building features and targets on all data ...")
    panel = Panel(universe, cfg.horizon, need_vix=use_vix, with_returns=False)
    last = len(panel.dates) - 1
    rows = training_rows(last, panel.first_ok, cfg.horizon, cfg.sample_step)
    q_off = quantile_offsets(len(panel.dates), cfg.horizon, cfg.quantile_days) if chosen["var_method"] == "quantile" else None
    log(f"training on {len(rows) * len(panel.train_cols):,} rows: samples {panel.dates[rows[0]].date()} .. {panel.dates[rows[-1]].date()}")
    models = fit_models(panel, rows, final_cfg, q_off, with_ridge=False)
    sx = suffix(use_vix)
    names = {
        "vol": f"vol_lgbm_{chosen['vol_objective']}{sx}",
        "var95": f"var_lgbm_{chosen['var_method']}{sx}",
        "mdd": f"mdd_lgbm{sx}",
    }
    for target, name in names.items():
        models[name][0].booster_.save_model(str(model_dir / FILES[target]))

    feats = BASE_FEATURES + ([VIX_FEATURE] if use_vix else [])
    X, ok = panel.design(rows, panel.train_cols, use_vix)
    X = X[ok]
    domain = {f: {"min": float(np.nanmin(X[:, i])), "p01": float(np.nanpercentile(X[:, i], 1)),
                  "p99": float(np.nanpercentile(X[:, i], 99)), "max": float(np.nanmax(X[:, i]))}
              for i, f in enumerate(feats)}
    meta = {
        "model_version": model_dir.name,
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "horizon_days": cfg.horizon,
        "features": feats,
        "use_vix": use_vix,
        "vol": {"file": FILES["vol"], "objective": chosen["vol_objective"],
                "output": "ln(vol)" if chosen["vol_objective"] == "log" else "vol",
                "bias_s2": calibration.get("s2", 0.0) if chosen["vol_objective"] == "log" else 0.0,
                "garch_blend": bool(chosen["garch_blend"])},
        "var95": {"file": FILES["var95"], "method": chosen["var_method"],
                  "output": "VaR (positive daily loss)" if chosen["var_method"] == "target" else "5% quantile of a daily return (negative)",
                  "k": calibration.get("k", 1.0) if chosen["var_method"] == "target" else 1.0},
        "mdd": {"file": FILES["mdd"], "output": "max drawdown over the next H days (positive fraction)"},
        "intervals_80": calibration.get("intervals", {}),
        "how_to_forecast": (
            "features of the last day -> vol = exp(pred) * exp(bias_s2/2) (log) or pred (gamma); if garch_blend, "
            "average with GARCH(1,1) on 10 years; var95 = max(pred, 0) * k (target) or -pred (quantile); "
            "mdd = max(pred, 0); interval = forecast * [lo_ratio, hi_ratio]"
        ),
        "training": {
            "first_sample": str(panel.dates[rows[0]].date()), "last_sample": str(panel.dates[rows[-1]].date()),
            "last_price_date": str(panel.dates[-1].date()), "rows": int(ok.sum()),
            "stocks": universe.stocks, "train_portfolios": int((universe.kinds == "train_pf").sum()),
            "sample_step": cfg.sample_step,
        },
        "feature_domain": domain,
        "lightgbm_params": cfg.lgb_params,
        "chosen_variants": chosen,
        "data_fingerprint": universe.data_fingerprint,
        "versions": _versions(),
        "stale_after_days": 60,
        "walk_forward": walk_forward_summary or {},
    }
    (model_dir / "meta.json").write_text(json.dumps(meta, indent=1, default=float), encoding="utf-8")
    log(f"saved {', '.join(FILES.values())} and meta.json to {model_dir}")
    return model_dir
