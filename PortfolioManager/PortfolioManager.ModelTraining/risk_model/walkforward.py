"""Purged expanding-window walk-forward.

On every decision date t (every `step` trading days) the models are trained again, only on samples whose target
window has already ended (s + H <= t), and forecast the next H days for every stock and test portfolio. Training
samples are taken every `sample_step`-th day on a fixed grid, from stocks and training portfolios only; test
portfolios never enter training.

Each decision date is saved to <out>/forecasts/<date>.parquet as soon as it is done, so an interrupted run
(a Colab disconnect) continues from where it stopped when started again with the same settings.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import baselines
from .data import Universe
from .features import BASE_FEATURES, VIX_FEATURE, compute_features, stale_mask
from .targets import forward_targets

LGB_PARAMS = dict(
    n_estimators=300, learning_rate=0.03, num_leaves=15, min_child_samples=200,
    subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0,
    random_state=7, verbose=-1,
)
RIDGE_ALPHA = 10.0
QUANTILE_SEED = 5


@dataclass
class Config:
    horizon: int = 63
    step: int = 21
    sample_step: int = 5
    forecast_start: str = "1994-01-01"        # first decision date (1994-1995 only warm up the calibration)
    forecast_end: str | None = None           # last decision date; None = as late as targets are known
    vol_objectives: tuple = ("log",)          # "log": L2 on ln(vol) + bias correction; "gamma": gamma loss on vol
    var_methods: tuple = ("target",)          # "target": L2 on the VaR target + k_t; "quantile": pinball 5% on returns
    vix_options: tuple = (False,)
    garch: bool = True
    with_returns: bool = False
    quantile_days: int = 4                    # future days sampled per training row for the quantile model
    n_jobs: int = -1
    lgb_params: dict = field(default_factory=lambda: dict(LGB_PARAMS))

    def to_json(self) -> dict:
        d = asdict(self)
        d["vol_objectives"], d["var_methods"], d["vix_options"] = list(self.vol_objectives), list(self.var_methods), list(self.vix_options)
        return d


def suffix(use_vix: bool) -> str:
    return "_vix" if use_vix else ""


def training_rows(t: int, first_ok: int, horizon: int, sample_step: int) -> np.ndarray:
    """Sample days s on a fixed grid from first_ok with s + horizon <= t (purging: the target window has ended)."""
    return np.arange(first_ok, t - horizon + 1, sample_step)


def decision_dates(dates: pd.DatetimeIndex, cfg: Config, first_ok: int) -> list[int]:
    n = len(dates)
    start = max(int(dates.searchsorted(pd.Timestamp(cfg.forecast_start))), first_ok + cfg.horizon + 252)
    last = n - 1 - cfg.horizon                                    # targets must be known to evaluate a forecast
    if cfg.forecast_end:
        last = min(last, int(dates.searchsorted(pd.Timestamp(cfg.forecast_end), side="right")) - 1)
    return list(range(start, last + 1, cfg.step))


class Panel:
    """Arrays shared by the walk-forward, the final model and the tests."""

    def __init__(self, universe: Universe, horizon: int, need_vix: bool, with_returns: bool):
        prices = universe.prices
        self.dates = prices.index
        self.assets = list(prices.columns)
        self.kinds = universe.kinds.reindex(self.assets).to_numpy()
        self.prices = prices.to_numpy(dtype=np.float64)
        self.returns = prices.pct_change(fill_method=None).to_numpy(dtype=np.float64)
        feats = compute_features(prices, universe.index_close, universe.vix if need_vix else None)
        self.X = np.stack([feats[k].to_numpy(dtype=np.float32) for k in BASE_FEATURES], axis=2)
        # baselines need two features by name; keep views into X instead of second copies
        self.feature_arrays = {k: self.X[:, :, BASE_FEATURES.index(k)] for k in ("vol_252", "ewma_vol")}
        self.vix = feats[VIX_FEATURE].to_numpy(dtype=np.float32) if VIX_FEATURE in feats else None
        del feats
        self.feat_ok = np.isfinite(self.X).all(axis=2) & ~stale_mask(prices).to_numpy()
        which = ("vol", "var95", "mdd") + (("ret",) if with_returns else ())
        self.Y = forward_targets(prices, horizon, which)
        rows_ok = np.flatnonzero(self.feat_ok.any(axis=1))
        self.first_ok = int(rows_ok[0]) if rows_ok.size else len(self.dates)
        self.train_cols = np.flatnonzero(np.isin(self.kinds, ["stock", "train_pf"]))
        self.pred_cols = np.flatnonzero(np.isin(self.kinds, ["stock", "test_pf"]))

    def design(self, rows: np.ndarray, cols: np.ndarray, use_vix: bool):
        """(len(rows)*len(cols), F) feature matrix and its validity mask, row-major over (row, col)."""
        X = self.X[rows][:, cols]
        ok = self.feat_ok[rows][:, cols]
        if use_vix:
            v = self.vix[rows][:, cols]
            X = np.concatenate([X, v[:, :, None]], axis=2)
            ok = ok & np.isfinite(v)
        return X.reshape(-1, X.shape[2]), ok.reshape(-1)


def _lgbm(params: dict, objective: str | None = None, alpha: float | None = None):
    import lightgbm as lgb

    p = dict(params)
    if objective:
        p["objective"] = objective
    if alpha is not None:
        p["alpha"] = alpha
    return lgb.LGBMRegressor(**p)


def _ridge():
    from sklearn.linear_model import Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return make_pipeline(StandardScaler(), Ridge(alpha=RIDGE_ALPHA))


def fit_models(panel: Panel, rows: np.ndarray, cfg: Config, quantile_offsets: np.ndarray | None, with_ridge: bool = True):
    """Fit every requested model on the training rows. Returns {name: (model, use_vix, transform)}."""
    cols = panel.train_cols
    models: dict = {}
    for use_vix in cfg.vix_options:
        X, ok = panel.design(rows, cols, use_vix)
        sx = suffix(use_vix)
        y_vol = panel.Y["vol"][rows][:, cols].reshape(-1)
        m_vol = ok & np.isfinite(y_vol) & (y_vol > 1e-6)
        for obj in cfg.vol_objectives:
            if obj == "log":
                models[f"vol_lgbm_log{sx}"] = (_lgbm(cfg.lgb_params).fit(X[m_vol], np.log(y_vol[m_vol])), use_vix, "exp")
            elif obj == "gamma":
                models[f"vol_lgbm_gamma{sx}"] = (_lgbm(cfg.lgb_params, "gamma").fit(X[m_vol], y_vol[m_vol]), use_vix, "pos")
        y_var = panel.Y["var95"][rows][:, cols].reshape(-1)
        m_var = ok & np.isfinite(y_var)
        for method in cfg.var_methods:
            if method == "target":
                models[f"var_lgbm_target{sx}"] = (_lgbm(cfg.lgb_params).fit(X[m_var], y_var[m_var]), use_vix, "pos")
            elif method == "quantile":
                # each training row is paired with `quantile_days` of its own future days t+u (u in 1..H, fixed per day)
                offs = quantile_offsets[rows]                                       # (rows, q)
                fut = panel.returns[rows[:, None] + offs][:, :, cols]               # (rows, q, cols)
                Xq = np.repeat(X.reshape(len(rows), len(cols), -1)[:, None], offs.shape[1], axis=1).reshape(-1, X.shape[1])
                okq = np.repeat(ok.reshape(len(rows), len(cols))[:, None], offs.shape[1], axis=1).reshape(-1)
                yq = fut.reshape(-1)
                mq = okq & np.isfinite(yq) & np.isfinite(np.repeat(y_var.reshape(len(rows), len(cols))[:, None], offs.shape[1], axis=1).reshape(-1))
                models[f"var_lgbm_quantile{sx}"] = (_lgbm(cfg.lgb_params, "quantile", 0.05).fit(Xq[mq], yq[mq]), use_vix, "neg")
        y_mdd = panel.Y["mdd"][rows][:, cols].reshape(-1)
        m_mdd = ok & np.isfinite(y_mdd)
        models[f"mdd_lgbm{sx}"] = (_lgbm(cfg.lgb_params).fit(X[m_mdd], y_mdd[m_mdd]), use_vix, "pos")
        if cfg.with_returns:
            y_ret = panel.Y["ret"][rows][:, cols].reshape(-1)
            m_ret = ok & np.isfinite(y_ret)
            models[f"ret_lgbm{sx}"] = (_lgbm(cfg.lgb_params).fit(X[m_ret], y_ret[m_ret]), use_vix, "id")
        if with_ridge and not use_vix:
            models["vol_ridge"] = (_ridge().fit(X[m_vol], np.log(y_vol[m_vol])), False, "exp")
            models["var_ridge"] = (_ridge().fit(X[m_var], y_var[m_var]), False, "pos")
            models["mdd_ridge"] = (_ridge().fit(X[m_mdd], y_mdd[m_mdd]), False, "pos")
            if cfg.with_returns:
                models["ret_ridge"] = (_ridge().fit(X[m_ret], y_ret[m_ret]), False, "id")
    return models


def apply_transform(raw: np.ndarray, transform: str) -> np.ndarray:
    if transform == "exp":
        return np.exp(raw)
    if transform == "pos":
        return np.maximum(raw, 1e-6)
    if transform == "neg":
        return np.maximum(-raw, 1e-6)
    return raw


def predict(models: dict, panel: Panel, t: int, cols: np.ndarray) -> dict[str, np.ndarray]:
    out = {}
    for name, (model, use_vix, transform) in models.items():
        X, ok = panel.design(np.array([t]), cols, use_vix)
        values = np.full(len(cols), np.nan)
        if ok.any():
            values[ok] = apply_transform(model.predict(X[ok]), transform)
        out[name] = values
    return out


def quantile_offsets(n: int, horizon: int, days: int) -> np.ndarray:
    """Fixed future-day offsets per sample day, the same in every retraining (seeded once)."""
    rng = np.random.default_rng(QUANTILE_SEED)
    return np.stack([rng.choice(np.arange(1, horizon + 1), size=days, replace=False) for _ in range(n)])


def _save(frame: pd.DataFrame, path: Path) -> None:
    tmp = path.with_suffix(".tmp")
    frame.to_parquet(tmp, index=False)
    tmp.replace(path)


def run(universe: Universe, cfg: Config, out_dir: Path, log=print) -> pd.DataFrame:
    out_dir = Path(out_dir)
    ckpt = out_dir / "forecasts"
    ckpt.mkdir(parents=True, exist_ok=True)
    settings_path = out_dir / "settings.json"
    settings = {"config": cfg.to_json(), "data": universe.data_fingerprint, "assets": list(universe.prices.columns)}
    if settings_path.exists():
        old = json.loads(settings_path.read_text())
        if old != settings:
            raise SystemExit(
                f"{out_dir} holds a run with other settings or other data. Use another --out folder, "
                f"or delete {ckpt} to start over."
            )
    settings_path.write_text(json.dumps(settings, indent=1))

    log("building features and targets ...")
    t0 = time.time()
    panel = Panel(universe, cfg.horizon, need_vix=any(cfg.vix_options), with_returns=cfg.with_returns)
    dec = decision_dates(panel.dates, cfg, panel.first_ok)
    log(f"  {len(panel.assets)} assets ({len(panel.train_cols)} in training, {len(panel.pred_cols)} forecast), "
        f"features from {panel.dates[panel.first_ok].date()}, {len(dec)} decision dates "
        f"{panel.dates[dec[0]].date()} .. {panel.dates[dec[-1]].date()} ({time.time() - t0:.0f}s)")
    q_offsets = quantile_offsets(len(panel.dates), cfg.horizon, cfg.quantile_days) if "quantile" in cfg.var_methods else None
    cols = panel.pred_cols
    done_times = []
    for k, t in enumerate(dec, 1):
        day = panel.dates[t].date().isoformat()
        path = ckpt / f"{day}.parquet"
        if path.exists():
            continue
        start = time.time()
        rows = training_rows(t, panel.first_ok, cfg.horizon, cfg.sample_step)
        models = fit_models(panel, rows, cfg, q_offsets)
        preds = predict(models, panel, t, cols)
        base = baselines.classical(t, cols, panel.returns, panel.prices, panel.feature_arrays, cfg.horizon)
        if cfg.garch:
            base["vol_garch"] = baselines.garch_all(t, cols, panel.returns, cfg.horizon, cfg.n_jobs)
        frame = pd.DataFrame({
            "t": t, "date": day, "asset": [panel.assets[c] for c in cols], "kind": panel.kinds[cols],
            "features_ok": panel.feat_ok[t, cols],
            **{f"y_{name}": panel.Y[name][t, cols] for name in panel.Y},
            **preds, **base,
        })
        frame["train_rows"] = int(len(rows) * len(panel.train_cols))
        _save(frame, path)
        if k == len(dec):
            imp = {name: pd.Series(m.booster_.feature_importance("gain"), index=BASE_FEATURES + ([VIX_FEATURE] if v else []))
                   for name, (m, v, _) in models.items() if hasattr(m, "booster_")}
            pd.DataFrame(imp).fillna(0).pipe(lambda d: d / d.sum()).to_csv(out_dir / "feature_importance.csv")
        done_times.append(time.time() - start)
        left = sum(1 for tt in dec[k:] if not (ckpt / f"{panel.dates[tt].date().isoformat()}.parquet").exists())
        eta = np.mean(done_times[-10:]) * left
        log(f"  [{k}/{len(dec)}] {day}: {len(rows) * len(panel.train_cols):,} training rows, "
            f"{done_times[-1]:.1f}s, about {eta / 60:.0f} min left")
    frames = [pd.read_parquet(ckpt / f"{panel.dates[t].date().isoformat()}.parquet") for t in dec]
    result = pd.concat(frames, ignore_index=True)
    result["date"] = pd.to_datetime(result["date"])
    return result
