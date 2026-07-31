"""Next-day AQI forecasting with a walk-forward backtest.

Evaluation is time-ordered and expanding-window: train on everything up to a
cutoff, predict the following block, roll the cutoff forward. No shuffled split
is used anywhere -- with 30-day rolling features and a strongly autocorrelated
target, a random split would leak neighbouring days into training and report a
score the model could never reproduce in service.

Reported alongside the usual regression error:

  skill vs persistence   Persistence ("tomorrow looks like today") is the bar a
                         forecast has to clear to be worth running. Skill is the
                         fractional MAE reduction against it; <= 0 means useless.

  severe-day recall      On the days that matter operationally -- AQI >= 401,
                         when GRAP Stage III/IV binds -- a missed warning costs
                         far more than a false alarm, so recall is tracked
                         separately from aggregate error.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.inspection import permutation_importance
from sklearn.metrics import (
    average_precision_score,
    mean_absolute_error,
    mean_squared_error,
    r2_score,
    roc_auc_score,
)

from . import features as F
from .aqi import CATEGORY_ORDER, categorise
from .config import REPORT_DIR

log = logging.getLogger(__name__)

SEVERE_THRESHOLD = 401
POOR_THRESHOLD = 201


# Fraction of severe days an operational alert is expected to catch. Set by the
# asymmetry of the errors: a missed Stage III/IV warning means schools and
# construction sites get no notice, while a false alarm costs a day of avoidable
# caution. 85% is the recall the threshold search targets; precision is whatever
# the data will give at that recall.
TARGET_RECALL = 0.85


@dataclass
class BacktestResult:
    metrics: pd.DataFrame
    predictions: pd.DataFrame
    importance: pd.DataFrame = field(default_factory=pd.DataFrame)
    alerts: pd.DataFrame = field(default_factory=pd.DataFrame)


def _make_model() -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(
        max_iter=400,
        learning_rate=0.06,
        max_depth=6,
        min_samples_leaf=40,
        l2_regularization=1.0,
        early_stopping=True,
        validation_fraction=0.15,
        random_state=42,
        categorical_features="from_dtype",
    )


def _make_classifier() -> HistGradientBoostingClassifier:
    """Exceedance head. class_weight='balanced' because severe days are ~2% of
    the record and an unweighted learner would score 98% by never alerting."""
    return HistGradientBoostingClassifier(
        max_iter=300,
        learning_rate=0.06,
        max_depth=6,
        min_samples_leaf=30,
        l2_regularization=1.0,
        early_stopping=True,
        validation_fraction=0.15,
        class_weight="balanced",
        random_state=42,
        categorical_features="from_dtype",
    )


def _tune_threshold(y_val: np.ndarray, p_val: np.ndarray, target_recall: float) -> float:
    """Highest probability cut-off that still meets the recall target.

    Tuned on a temporal hold-out carved from the *end* of the training window,
    never on the test fold -- otherwise the reported precision would be the
    precision of a threshold that had already seen its own answers.
    """
    if y_val.sum() == 0:
        return 0.5
    candidates = np.unique(np.round(p_val, 4))
    best = 0.05
    for thr in candidates:
        recall = ((p_val >= thr) & y_val).sum() / y_val.sum()
        if recall >= target_recall:
            best = max(best, float(thr))
    return best


def _alert_scores(y: np.ndarray, prob: np.ndarray, thr: float) -> dict:
    pred = prob >= thr
    tp = int((pred & (y == 1)).sum())
    fp = int((pred & (y == 0)).sum())
    fn = int((~pred & (y == 1)).sum())
    recall = tp / (tp + fn) if (tp + fn) else np.nan
    precision = tp / (tp + fp) if (tp + fp) else np.nan
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else np.nan
    return {
        "threshold": round(thr, 4),
        "events": int(y.sum()),
        "alerts_raised": int(pred.sum()),
        "alert_rate": float(pred.mean()),
        "recall": recall,
        "precision": precision,
        "f1": f1,
        "roc_auc": roc_auc_score(y, prob) if len(np.unique(y)) > 1 else np.nan,
        "pr_auc": average_precision_score(y, prob) if len(np.unique(y)) > 1 else np.nan,
    }


def _folds(dates: pd.Series, n_folds: int, min_train_days: int) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Expanding-window fold boundaries over the tail of the series."""
    unique = np.sort(dates.unique())
    start = unique[min_train_days] if len(unique) > min_train_days else unique[len(unique) // 2]
    tail = unique[unique >= start]
    edges = np.array_split(tail, n_folds)
    return [(pd.Timestamp(b[0]), pd.Timestamp(b[-1])) for b in edges if len(b)]


def _climatology(train: pd.DataFrame) -> pd.Series:
    """Per-city day-of-year seasonal normal, smoothed over a +/-7 day window."""
    t = train.copy()
    t["doy"] = t["obs_date"].dt.dayofyear
    clim = t.groupby(["city_id", "doy"], observed=True)[F.TARGET].mean()
    return clim


def _apply_climatology(clim: pd.Series, test: pd.DataFrame) -> np.ndarray:
    doy = test["obs_date"].dt.dayofyear
    idx = pd.MultiIndex.from_arrays([test["city_id"], doy])
    vals = clim.reindex(idx).to_numpy(dtype="float64")
    fallback = float(clim.mean())
    return np.where(np.isnan(vals), fallback, vals)


def _score(y_true: np.ndarray, y_pred: np.ndarray, baseline_mae: float | None) -> dict:
    mae = mean_absolute_error(y_true, y_pred)
    out = {
        "mae": mae,
        "rmse": float(np.sqrt(mean_squared_error(y_true, y_pred))),
        "r2": r2_score(y_true, y_pred),
        "mape": float(np.mean(np.abs((y_true - y_pred) / np.clip(y_true, 1, None))) * 100),
    }
    out["skill_vs_persistence"] = (
        np.nan if not baseline_mae else 1 - mae / baseline_mae
    )

    cat_true = categorise(pd.Series(y_true)).to_numpy()
    cat_pred = categorise(pd.Series(np.clip(y_pred, 0, None))).to_numpy()
    out["category_accuracy"] = float(np.mean(cat_true == cat_pred))
    # Within-one-band: a Poor/Very Poor mix-up is far less costly than
    # Satisfactory/Severe, so adjacency is scored as well as exact agreement.
    order = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    ti = np.array([order.get(c, -99) for c in cat_true])
    pi = np.array([order.get(c, -99) for c in cat_pred])
    out["category_within_1"] = float(np.mean(np.abs(ti - pi) <= 1))

    for name, thr in (("severe", SEVERE_THRESHOLD), ("poor", POOR_THRESHOLD)):
        actual = y_true >= thr
        pred = y_pred >= thr
        tp = int((actual & pred).sum())
        out[f"{name}_days_actual"] = int(actual.sum())
        out[f"{name}_recall"] = float(tp / actual.sum()) if actual.sum() else np.nan
        out[f"{name}_precision"] = float(tp / pred.sum()) if pred.sum() else np.nan
    return out


def backtest(daily: pd.DataFrame, n_folds: int = 8, min_train_days: int = 400) -> BacktestResult:
    """Walk-forward evaluation of every model over expanding training windows."""
    feat = F.build(daily)
    feat = feat.dropna(subset=[F.TARGET, "aqi", "aqi_lag1"]).reset_index(drop=True)
    log.info("modelling frame: %s rows, %s cities", f"{len(feat):,}", feat.city_id.nunique())

    cols_obs = F.feature_columns(include_wx_forecast=False)
    cols_wx = F.feature_columns(include_wx_forecast=True)

    rows, preds, alert_rows = [], [], []
    for i, (f0, f1) in enumerate(_folds(feat["obs_date"], n_folds, min_train_days), start=1):
        train = feat[feat["obs_date"] < f0]
        test = feat[(feat["obs_date"] >= f0) & (feat["obs_date"] <= f1)]
        if len(train) < 500 or test.empty:
            continue

        y = test[F.TARGET].to_numpy(dtype="float64")

        # --- baselines ---
        p_persist = test["aqi"].to_numpy(dtype="float64")
        base_mae = mean_absolute_error(y, p_persist)
        p_clim = _apply_climatology(_climatology(train), test)

        fold_preds = {"persistence": p_persist, "climatology": p_clim}

        # --- gradient boosting ---
        for label, cols in (("gbm_observed", cols_obs), ("gbm_plus_wx_forecast", cols_wx)):
            model = _make_model()
            model.fit(train[cols], train[F.TARGET])
            fold_preds[label] = model.predict(test[cols])

        for label, p in fold_preds.items():
            rows.append(
                {
                    "fold": i,
                    "model": label,
                    "test_start": f0.date(),
                    "test_end": f1.date(),
                    "n_test": len(test),
                    **_score(y, p, base_mae),
                }
            )
            preds.append(
                pd.DataFrame(
                    {
                        "fold": i,
                        "model": label,
                        "city_id": test["city_id"].astype(str).to_numpy(),
                        "obs_date": test["obs_date"].to_numpy(),
                        "y_true": y,
                        "y_pred": p,
                    }
                )
            )
        # --- exceedance alert head ---
        # The regressor above minimises mean error and therefore shrinks towards
        # the middle of the distribution, which is why its severe-day recall
        # trails plain persistence. A separate classifier on the exceedance
        # event, with a threshold tuned for recall, is the head that actually
        # drives an alert.
        for name, thr_aqi in (("severe", SEVERE_THRESHOLD), ("poor", POOR_THRESHOLD)):
            y_train_cls = (train[F.TARGET] >= thr_aqi).astype(int)
            y_test_cls = (test[F.TARGET] >= thr_aqi).astype(int).to_numpy()
            if y_train_cls.sum() < 25 or y_test_cls.sum() == 0:
                continue

            # Carve the final 20% of the training window off for threshold tuning.
            split = train["obs_date"].quantile(0.8)
            fit_mask = train["obs_date"] < split
            if fit_mask.sum() < 300 or y_train_cls[fit_mask].sum() < 10:
                continue

            clf = _make_classifier()
            clf.fit(train.loc[fit_mask, cols_wx], y_train_cls[fit_mask])
            p_val = clf.predict_proba(train.loc[~fit_mask, cols_wx])[:, 1]
            thr = _tune_threshold(y_train_cls[~fit_mask].to_numpy(), p_val, TARGET_RECALL)

            # Refit on the full training window before scoring the test fold.
            clf = _make_classifier()
            clf.fit(train[cols_wx], y_train_cls)
            p_test = clf.predict_proba(test[cols_wx])[:, 1]

            alert_rows.append(
                {
                    "fold": i,
                    "event": f"AQI >= {thr_aqi} ({name})",
                    "test_start": f0.date(),
                    "test_end": f1.date(),
                    "n_test": len(test),
                    **_alert_scores(y_test_cls, p_test, thr),
                    # persistence comparison on the same event
                    "persistence_recall": float(
                        ((p_persist >= thr_aqi) & (y_test_cls == 1)).sum() / y_test_cls.sum()
                    ),
                }
            )

        log.info("  fold %d  %s..%s  train=%s test=%s", i, f0.date(), f1.date(), f"{len(train):,}", f"{len(test):,}")

    metrics = pd.DataFrame(rows)
    predictions = pd.concat(preds, ignore_index=True) if preds else pd.DataFrame()
    importance = _feature_importance(feat, cols_wx)
    alerts = pd.DataFrame(alert_rows)
    return BacktestResult(
        metrics=metrics, predictions=predictions, importance=importance, alerts=alerts
    )


def _feature_importance(feat: pd.DataFrame, cols: list[str], n_repeats: int = 4) -> pd.DataFrame:
    """Permutation importance on a held-out final year.

    Permutation rather than split-gain: the features here are heavily collinear
    (aqi_lag1 vs aqi_roll3 vs aqi_vs_roll30) and impurity-based importance
    inflates whichever correlated feature the splitter happened to reach first.
    """
    cutoff = feat["obs_date"].max() - pd.Timedelta(days=365)
    train, test = feat[feat["obs_date"] < cutoff], feat[feat["obs_date"] >= cutoff]
    if len(train) < 500 or test.empty:
        return pd.DataFrame()

    model = _make_model()
    model.fit(train[cols], train[F.TARGET])
    r = permutation_importance(
        model, test[cols], test[F.TARGET],
        n_repeats=n_repeats, random_state=42, scoring="neg_mean_absolute_error",
    )
    return (
        pd.DataFrame({"feature": cols, "importance": r.importances_mean, "std": r.importances_std})
        .sort_values("importance", ascending=False)
        .reset_index(drop=True)
    )


def train_production_model(daily: pd.DataFrame, include_wx_forecast: bool = True):
    """Fit on all history, for scoring the live forecast."""
    feat = F.build(daily).dropna(subset=[F.TARGET, "aqi", "aqi_lag1"])
    cols = F.feature_columns(include_wx_forecast)
    model = _make_model()
    model.fit(feat[cols], feat[F.TARGET])
    return model, cols


def summarise(metrics: pd.DataFrame) -> pd.DataFrame:
    """Average each model's fold scores into a leaderboard."""
    if metrics.empty:
        return metrics
    agg = (
        metrics.groupby("model", as_index=False)
        .agg(
            folds=("fold", "nunique"),
            mae=("mae", "mean"),
            rmse=("rmse", "mean"),
            r2=("r2", "mean"),
            skill_vs_persistence=("skill_vs_persistence", "mean"),
            category_accuracy=("category_accuracy", "mean"),
            category_within_1=("category_within_1", "mean"),
            severe_recall=("severe_recall", "mean"),
            severe_precision=("severe_precision", "mean"),
            poor_recall=("poor_recall", "mean"),
        )
        .sort_values("mae")
        .reset_index(drop=True)
    )
    return agg.round(3)


def summarise_alerts(alerts: pd.DataFrame) -> pd.DataFrame:
    if alerts.empty:
        return alerts
    return (
        alerts.groupby("event", as_index=False)
        .agg(
            folds=("fold", "nunique"),
            events=("events", "sum"),
            recall=("recall", "mean"),
            precision=("precision", "mean"),
            f1=("f1", "mean"),
            alert_rate=("alert_rate", "mean"),
            roc_auc=("roc_auc", "mean"),
            pr_auc=("pr_auc", "mean"),
            persistence_recall=("persistence_recall", "mean"),
        )
        .round(3)
    )


def save(result: BacktestResult) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    result.metrics.to_csv(REPORT_DIR / "backtest_metrics.csv", index=False)
    summarise(result.metrics).to_csv(REPORT_DIR / "model_leaderboard.csv", index=False)
    if not result.alerts.empty:
        result.alerts.to_csv(REPORT_DIR / "alert_metrics.csv", index=False)
        summarise_alerts(result.alerts).to_csv(REPORT_DIR / "alert_leaderboard.csv", index=False)
    if not result.predictions.empty:
        result.predictions.to_parquet(REPORT_DIR / "backtest_predictions.parquet", index=False)
    if not result.importance.empty:
        result.importance.to_csv(REPORT_DIR / "feature_importance.csv", index=False)
    (REPORT_DIR / "model_summary.json").write_text(
        json.dumps(summarise(result.metrics).to_dict(orient="records"), indent=2, default=str)
    )
