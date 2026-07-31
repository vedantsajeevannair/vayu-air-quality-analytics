"""Live scoring: turn the current CAMS/ECMWF forecast into an actionable table.

Two forecasts are produced and kept distinct:

  cams_aqi    The NAQI implied by CAMS's own chemical-transport forecast, run
              through exactly the same CPCB bulletin logic as the historical
              warehouse. This is a physics-based forecast; the project's
              contribution is the index and policy layer on top of it.

  model_aqi   The trained gradient-boosting T+1 forecast, plus calibrated
              exceedance probabilities from the alert head. Statistical, and
              trained on the same CAMS history, so it inherits that bias -- it
              is a correction to CAMS's persistence behaviour, not an
              independent opinion.

Disagreement between the two is itself informative and is surfaced as a column.
"""

from __future__ import annotations

import logging

import pandas as pd

from . import aqi as A
from . import features as F
from . import models as M
from .config import RAW_DIR, REPORT_DIR
from .warehouse import query

log = logging.getLogger(__name__)

RAW_POLLUTANTS = ["pm2_5", "pm10", "nitrogen_dioxide", "sulphur_dioxide", "ozone", "carbon_monoxide"]


def _load_raw_forecast() -> pd.DataFrame:
    path = RAW_DIR / "forecast" / "latest.parquet"
    if not path.exists():
        raise FileNotFoundError("no forecast cached; run `vayu ingest --forecast`")
    df = pd.read_parquet(path)
    # CAMS reports CO in ug/m3; CPCB breakpoints are mg/m3.
    df["carbon_monoxide"] = df["carbon_monoxide"] / 1000.0
    return df


def cams_daily_forecast() -> pd.DataFrame:
    """Apply CPCB averaging + NAQI to the raw forecast, at daily bulletin grain."""
    raw = _load_raw_forecast()
    raw = raw.rename(columns={"ts": "ts"}).sort_values(["city_id", "ts"])

    averaged = A.rolling_averages(raw)
    scored = A.compute_naqi(averaged)
    scored["obs_date"] = scored["ts"].dt.date
    scored["obs_hour"] = scored["ts"].dt.hour

    # 24h pollutants read at the 16:00 bulletin hour; O3/CO take the daily max,
    # mirroring 05_fct_aqi_daily.sql so history and forecast stay comparable.
    def _bulletin(g: pd.DataFrame) -> pd.Series:
        at16 = g[g.obs_hour == 16]
        get = lambda col: (at16[col].iloc[0] if len(at16) and pd.notna(at16[col].iloc[0]) else None)
        subs = {
            "pm2_5": get("sub_pm2_5"),
            "pm10": get("sub_pm10"),
            "nitrogen_dioxide": get("sub_nitrogen_dioxide"),
            "sulphur_dioxide": get("sub_sulphur_dioxide"),
            "ozone": g["sub_ozone"].max(),
            "carbon_monoxide": g["sub_carbon_monoxide"].max(),
        }
        present = {k: v for k, v in subs.items() if pd.notna(v)}
        has_pm = any(k in present for k in ("pm2_5", "pm10"))
        if len(present) < 3 or not has_pm:
            return pd.Series({"cams_aqi": None, "dominant_pollutant": None, "hours": len(g)})
        driver = max(present, key=present.get)
        return pd.Series(
            {"cams_aqi": round(present[driver]), "dominant_pollutant": driver, "hours": len(g)}
        )

    daily = (
        scored.groupby(["city_id", "obs_date"], observed=True)
        .apply(_bulletin, include_groups=False)
        .reset_index()
    )
    daily = daily[daily["hours"] >= 18].drop(columns="hours")
    daily["obs_date"] = pd.to_datetime(daily["obs_date"])
    daily["cams_aqi"] = pd.to_numeric(daily["cams_aqi"], errors="coerce")
    daily["aqi_category"] = A.categorise(daily["cams_aqi"]).values
    return daily


def build_outlook(days: int = 5) -> pd.DataFrame:
    """Full forward outlook: CAMS forecast + model T+1 + exceedance risk + GRAP."""
    cams = cams_daily_forecast()
    today = pd.Timestamp.today().normalize()
    cams = cams[cams["obs_date"] >= today].sort_values(["city_id", "obs_date"]).head(days * 50)

    # --- model head, for T+1 only ---
    hist = query("SELECT * FROM fct_aqi_daily ORDER BY city_id, obs_date")
    model_row = _score_model_tomorrow(hist)

    out = cams.merge(model_row, on="city_id", how="left")
    out["horizon_days"] = (out["obs_date"] - today).dt.days
    # The model only speaks for T+1; blank it elsewhere rather than implying it
    # forecasts the whole window.
    for col in ("model_aqi", "p_poor", "p_severe"):
        out.loc[out["horizon_days"] != 1, col] = pd.NA

    cities = query("SELECT city_id, city_name, state, grap_region FROM dim_city")
    out = out.merge(cities, on="city_id", how="left")

    stages = out["cams_aqi"].apply(lambda v: A.grap_stage(v))
    out["grap_stage"] = [s[0] for s in stages]
    out["grap_actions"] = [s[1] for s in stages]
    out.loc[~out["grap_region"].fillna(False), ["grap_stage", "grap_actions"]] = pd.NA
    out["health_advisory"] = out["aqi_category"].map(A.HEALTH_ADVISORY)

    out["model_minus_cams"] = pd.to_numeric(out["model_aqi"], errors="coerce") - out["cams_aqi"]
    return out.sort_values(["city_id", "obs_date"]).reset_index(drop=True)


def _score_model_tomorrow(hist: pd.DataFrame) -> pd.DataFrame:
    """Fit the production heads on all history and score the latest day per city."""
    feat = F.build(hist)
    cols = F.feature_columns(include_wx_forecast=True)

    train = feat.dropna(subset=[F.TARGET, "aqi", "aqi_lag1"])
    latest = (
        feat.dropna(subset=["aqi", "aqi_lag1"])
        .sort_values("obs_date")
        .groupby("city_id", observed=True)
        .tail(1)
    )
    if train.empty or latest.empty:
        return pd.DataFrame(columns=["city_id", "model_aqi", "p_poor", "p_severe"])

    reg = M._make_model()
    reg.fit(train[cols], train[F.TARGET])
    preds = reg.predict(latest[cols])

    out = pd.DataFrame({"city_id": latest["city_id"].astype(str).to_numpy(), "model_aqi": preds.round(0)})

    for name, thr in (("p_poor", M.POOR_THRESHOLD), ("p_severe", M.SEVERE_THRESHOLD)):
        y = (train[F.TARGET] >= thr).astype(int)
        if y.sum() < 25:
            out[name] = pd.NA
            continue
        clf = M._make_classifier()
        clf.fit(train[cols], y)
        out[name] = clf.predict_proba(latest[cols])[:, 1].round(3)
    return out


def save(outlook: pd.DataFrame) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    outlook.to_csv(REPORT_DIR / "forecast_outlook.csv", index=False)
