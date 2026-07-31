"""Feature construction for next-day AQI forecasting.

Framing: standing at today's 16:00 IST CPCB bulletin, predict tomorrow's
bulletin AQI for the same city. That is the decision point a real early-warning
system faces -- GRAP measures and school advisories are announced the evening
before they take effect.

Two feature sets are built:

  observed_only  lags, rolling statistics and today's weather. Everything is
                 knowable at prediction time, so backtest scores are honest.

  with_wx_fc     adds tomorrow's weather. In the backtest those values come from
                 ERA5 reanalysis, i.e. a *perfect* weather forecast, so this set
                 measures the ceiling a real system could reach if its NWP input
                 were flawless. In live scoring the same columns are filled from
                 the actual ECMWF forecast. The gap between the two sets is the
                 value the weather forecast adds.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

TARGET = "aqi_next"

# Weather available at prediction time (today's observed conditions).
WX_TODAY = [
    "temp_avg",
    "wind_avg",
    "precip_total",
    "blh_avg",
    "blh_min",
    "humidity_avg",
]

# Tomorrow's weather -- the forecast-dependent block.
WX_TOMORROW = [f"{c}_next" for c in WX_TODAY]

LAG_DAYS = [1, 2, 3, 7]
ROLL_WINDOWS = [3, 7, 30]


def build(daily: pd.DataFrame) -> pd.DataFrame:
    """Turn fct_aqi_daily into a modelling frame, one row per city-day.

    Every lag/rolling feature is computed within a city and shifted so that no
    value from day T+1 leaks into the features for day T.
    """
    df = daily.sort_values(["city_id", "obs_date"]).copy()
    df["obs_date"] = pd.to_datetime(df["obs_date"])
    out = []

    for city_id, g in df.groupby("city_id", sort=False):
        g = g.set_index("obs_date").asfreq("D")  # explicit gaps, so lags stay calendar-true
        g["city_id"] = city_id

        # --- target: tomorrow's bulletin AQI ---
        g[TARGET] = g["aqi"].shift(-1)

        # --- autoregressive history ---
        for lag in LAG_DAYS:
            g[f"aqi_lag{lag}"] = g["aqi"].shift(lag)
            g[f"pm25_lag{lag}"] = g["pm25_avg"].shift(lag)

        for w in ROLL_WINDOWS:
            g[f"aqi_roll{w}"] = g["aqi"].rolling(w, min_periods=max(2, w // 2)).mean()
            g[f"pm25_roll{w}"] = g["pm25_avg"].rolling(w, min_periods=max(2, w // 2)).mean()

        g["aqi_delta_1d"] = g["aqi"] - g["aqi"].shift(1)
        g["aqi_delta_3d"] = g["aqi"] - g["aqi"].shift(3)
        g["aqi_vol_7d"] = g["aqi"].rolling(7, min_periods=3).std()

        # Today's level relative to the city's recent normal: captures whether an
        # episode is already building, which is what persists into tomorrow.
        g["aqi_vs_roll30"] = g["aqi"] - g["aqi_roll30"]

        # --- tomorrow's weather ---
        for col in WX_TODAY:
            g[f"{col}_next"] = g[col].shift(-1)

        # Ventilation index: mixing depth x wind speed. The single most
        # physically meaningful dispersion proxy -- a shallow, still boundary
        # layer traps emissions near the surface regardless of how much is
        # emitted, which is exactly the Delhi winter mechanism.
        g["ventilation_today"] = g["blh_avg"] * g["wind_avg"]
        g["ventilation_next"] = g["blh_avg_next"] * g["wind_avg_next"]

        out.append(g.reset_index())

    feat = pd.concat(out, ignore_index=True)

    # --- calendar / seasonality ---
    doy = feat["obs_date"].dt.dayofyear
    feat["doy_sin"] = np.sin(2 * np.pi * doy / 365.25)
    feat["doy_cos"] = np.cos(2 * np.pi * doy / 365.25)
    feat["month"] = feat["obs_date"].dt.month
    feat["day_of_week"] = feat["obs_date"].dt.dayofweek
    feat["is_weekend"] = feat["day_of_week"].isin([5, 6]).astype(int)

    # Stubble-burning window: paddy residue fires across Punjab and Haryana peak
    # from mid-October to late November and are the dominant external source for
    # the NCR airshed in that window.
    feat["is_stubble_season"] = (
        (feat["obs_date"].dt.month == 10) & (feat["obs_date"].dt.day >= 10)
        | (feat["obs_date"].dt.month == 11)
    ).astype(int)

    feat["city_id"] = feat["city_id"].astype("category")
    return feat


def feature_columns(include_wx_forecast: bool) -> list[str]:
    cols = (
        [f"aqi_lag{l}" for l in LAG_DAYS]
        + [f"pm25_lag{l}" for l in LAG_DAYS]
        + [f"aqi_roll{w}" for w in ROLL_WINDOWS]
        + [f"pm25_roll{w}" for w in ROLL_WINDOWS]
        + ["aqi", "pm25_avg", "aqi_delta_1d", "aqi_delta_3d", "aqi_vol_7d", "aqi_vs_roll30"]
        + WX_TODAY
        + ["ventilation_today", "doy_sin", "doy_cos", "month", "day_of_week",
           "is_weekend", "is_stubble_season", "city_id"]
    )
    if include_wx_forecast:
        cols += WX_TOMORROW + ["ventilation_next"]
    return cols
