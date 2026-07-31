"""Tests for the modelling frame.

The failure mode these guard against is leakage: any feature that accidentally
carries information from day T+1 makes the backtest look excellent and the live
forecast useless, and it will not show up as an error anywhere else.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from vayu import features as F


@pytest.fixture
def daily() -> pd.DataFrame:
    dates = pd.date_range("2024-01-01", periods=200, freq="D")
    rng = np.random.default_rng(7)
    rows = []
    for city in ("DEL", "MUM"):
        offset = 0 if city == "DEL" else 100
        # Seasonal signal plus noise. A perfectly monotonic series would make
        # aqi(T) and aqi(T+1) correlate at exactly 1.0 and the leakage test
        # below would fire on the fixture rather than on the code.
        seasonal = 150 + 80 * np.sin(2 * np.pi * np.arange(len(dates)) / 365.25)
        rows.append(
            pd.DataFrame({
                "city_id": city,
                "obs_date": dates,
                "aqi": seasonal + rng.normal(0, 35, len(dates)) + offset,
                "pm25_avg": np.linspace(20, 180, len(dates)),
                "temp_avg": np.linspace(10, 40, len(dates)),
                "wind_avg": np.linspace(1, 9, len(dates)),
                "precip_total": np.zeros(len(dates)),
                "blh_avg": np.linspace(200, 1600, len(dates)),
                "blh_min": np.linspace(80, 700, len(dates)),
                "humidity_avg": np.linspace(30, 90, len(dates)),
            })
        )
    return pd.concat(rows, ignore_index=True)


class TestTargetAndLags:
    def test_target_is_next_days_aqi(self, daily):
        f = F.build(daily)
        d = f[f.city_id == "DEL"].sort_values("obs_date")
        assert d[F.TARGET].iloc[0] == pytest.approx(d["aqi"].iloc[1])

    def test_last_day_has_no_target(self, daily):
        f = F.build(daily)
        for _, g in f.groupby("city_id", observed=True):
            assert pd.isna(g.sort_values("obs_date")[F.TARGET].iloc[-1])

    def test_lags_look_backwards(self, daily):
        f = F.build(daily).sort_values(["city_id", "obs_date"])
        d = f[f.city_id == "DEL"]
        assert d["aqi_lag1"].iloc[5] == pytest.approx(d["aqi"].iloc[4])
        assert d["aqi_lag7"].iloc[10] == pytest.approx(d["aqi"].iloc[3])

    def test_lags_do_not_cross_cities(self, daily):
        f = F.build(daily).sort_values(["city_id", "obs_date"])
        first_mum = f[f.city_id == "MUM"].iloc[0]
        assert pd.isna(first_mum["aqi_lag1"]), "first row of a city has no history"


class TestLeakage:
    def test_no_observed_feature_correlates_perfectly_with_target(self, daily):
        """A correlation of 1.0 against the target means the column *is* the target."""
        f = F.build(daily).dropna(subset=[F.TARGET])
        cols = [c for c in F.feature_columns(include_wx_forecast=False)
                if c != "city_id" and pd.api.types.is_numeric_dtype(f[c])]
        for c in cols:
            if f[c].nunique() < 2:
                continue
            r = abs(np.corrcoef(f[c].fillna(0), f[F.TARGET])[0, 1])
            assert r < 0.999, f"{c} is perfectly correlated with the target"

    def test_forecast_columns_are_isolated(self):
        """Weather-forecast features must appear only in the with-forecast set."""
        obs = set(F.feature_columns(include_wx_forecast=False))
        wx = set(F.feature_columns(include_wx_forecast=True))
        assert not (obs & set(F.WX_TOMORROW)), "observed-only set leaked tomorrow's weather"
        assert set(F.WX_TOMORROW).issubset(wx)
        assert "ventilation_next" in wx and "ventilation_next" not in obs

    def test_next_weather_is_tomorrows(self, daily):
        f = F.build(daily).sort_values(["city_id", "obs_date"])
        d = f[f.city_id == "DEL"]
        assert d["wind_avg_next"].iloc[3] == pytest.approx(d["wind_avg"].iloc[4])


class TestCalendar:
    def test_seasonality_is_cyclic(self, daily):
        f = F.build(daily)
        assert np.allclose(f["doy_sin"] ** 2 + f["doy_cos"] ** 2, 1.0, atol=1e-6)

    def test_stubble_window_covers_mid_october_to_november(self):
        dates = pd.to_datetime(["2024-10-05", "2024-10-15", "2024-11-20", "2024-12-05"])
        df = pd.DataFrame({
            "city_id": "DEL", "obs_date": dates, "aqi": 100.0, "pm25_avg": 50.0,
            "temp_avg": 20.0, "wind_avg": 3.0, "precip_total": 0.0,
            "blh_avg": 500.0, "blh_min": 200.0, "humidity_avg": 60.0,
        })
        # build() reindexes onto a continuous calendar, so select the seed dates back out.
        f = F.build(df).set_index("obs_date").loc[dates]
        assert f["is_stubble_season"].tolist() == [0, 1, 1, 0]

    def test_calendar_gaps_do_not_shift_lags(self):
        """A missing day must produce a null lag, not silently pull the day before."""
        dates = pd.to_datetime(["2024-03-01", "2024-03-02", "2024-03-05", "2024-03-06"])
        df = pd.DataFrame({
            "city_id": "DEL", "obs_date": dates, "aqi": [100.0, 110.0, 120.0, 130.0],
            "pm25_avg": 50.0, "temp_avg": 20.0, "wind_avg": 3.0, "precip_total": 0.0,
            "blh_avg": 500.0, "blh_min": 200.0, "humidity_avg": 60.0,
        })
        f = F.build(df).sort_values("obs_date")
        row = f[f.obs_date == "2024-03-05"].iloc[0]
        assert pd.isna(row["aqi_lag1"]), "4 March is missing, so lag1 must be null"
