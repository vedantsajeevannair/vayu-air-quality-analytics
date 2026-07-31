"""Tests for the CPCB National AQI implementation.

The breakpoint tables are regulatory logic: if they are wrong, every number
downstream is wrong in a way no amount of model tuning would reveal. These tests
pin the band edges and the interpolation against values that can be checked by
hand from the published CPCB table.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from vayu import aqi


class TestSubIndex:
    @pytest.mark.parametrize(
        "pollutant, concentration, expected",
        [
            # Band edges must land exactly on the index edges.
            ("pm2_5", 0, 0),
            ("pm2_5", 30, 50),
            ("pm2_5", 60, 100),
            ("pm2_5", 90, 200),
            ("pm2_5", 120, 300),
            ("pm2_5", 250, 400),
            ("pm10", 50, 50),
            ("pm10", 100, 100),
            ("pm10", 250, 200),
            ("pm10", 350, 300),
            ("pm10", 430, 400),
            ("nitrogen_dioxide", 40, 50),
            ("nitrogen_dioxide", 80, 100),
            ("nitrogen_dioxide", 180, 200),
            ("ozone", 50, 50),
            ("ozone", 100, 100),
            ("ozone", 168, 200),
            ("carbon_monoxide", 1.0, 50),
            ("carbon_monoxide", 2.0, 100),
            ("carbon_monoxide", 10, 200),
            ("sulphur_dioxide", 40, 50),
            ("sulphur_dioxide", 380, 200),
        ],
    )
    def test_breakpoint_edges(self, pollutant, concentration, expected):
        got = aqi.sub_index(pd.Series([concentration]), pollutant).iloc[0]
        assert got == pytest.approx(expected, abs=1)

    def test_linear_interpolation_midpoint(self):
        # PM2.5 = 45 sits halfway through the 30-60 band, which maps to 51-100.
        # Expected: 51 + (100-51)/(60-30) * (45-30) = 75.5 -> rounds to 76 or 75.
        got = aqi.sub_index(pd.Series([45.0]), "pm2_5").iloc[0]
        assert 74 <= got <= 76

    def test_monotonic_in_concentration(self):
        c = pd.Series(np.linspace(0, 400, 200))
        s = aqi.sub_index(c, "pm2_5")
        assert (s.diff().dropna() >= -1e-9).all(), "sub-index must be non-decreasing"

    def test_extrapolates_above_top_breakpoint(self):
        # Delhi routinely exceeds the top PM2.5 breakpoint; clipping at 500 would
        # erase exactly the episodes the project studies.
        assert aqi.sub_index(pd.Series([500.0]), "pm2_5").iloc[0] > 500

    def test_negative_is_null(self):
        assert pd.isna(aqi.sub_index(pd.Series([-5.0]), "pm2_5").iloc[0])

    def test_unknown_pollutant_raises(self):
        with pytest.raises(KeyError):
            aqi.sub_index(pd.Series([10.0]), "methane")


class TestCategorise:
    @pytest.mark.parametrize(
        "value, expected",
        [(0, "Good"), (50, "Good"), (51, "Satisfactory"), (100, "Satisfactory"),
         (101, "Moderate"), (200, "Moderate"), (201, "Poor"), (300, "Poor"),
         (301, "Very Poor"), (400, "Very Poor"), (401, "Severe"), (999, "Severe")],
    )
    def test_bands(self, value, expected):
        assert aqi.categorise(pd.Series([value])).iloc[0] == expected

    def test_total_over_continuous_input(self):
        # Model output is continuous; every float must get a band, including the
        # fractional gaps between CPCB's integer band statements.
        vals = pd.Series(np.linspace(0, 600, 5000))
        assert aqi.categorise(vals).notna().all()

    def test_null_propagates(self):
        assert pd.isna(aqi.categorise(pd.Series([np.nan])).iloc[0])


class TestOverallIndex:
    def _frame(self, **kwargs) -> pd.DataFrame:
        base = {"pm2_5": 30.0, "pm10": 50.0, "nitrogen_dioxide": 40.0}
        base.update(kwargs)
        return pd.DataFrame([base])

    def test_index_is_worst_subindex_not_average(self):
        # PM2.5=90 -> 200, PM10=50 -> 50, NO2=40 -> 50. CPCB reports 200.
        out = aqi.compute_naqi(self._frame(pm2_5=90.0))
        assert out["aqi"].iloc[0] == pytest.approx(200, abs=1)
        assert out["dominant_pollutant"].iloc[0] == "pm2_5"

    def test_dominant_pollutant_tracks_the_driver(self):
        out = aqi.compute_naqi(self._frame(pm10=350.0))
        assert out["dominant_pollutant"].iloc[0] == "pm10"

    def test_requires_three_pollutants(self):
        out = aqi.compute_naqi(pd.DataFrame([{"pm2_5": 90.0, "pm10": 50.0}]))
        assert pd.isna(out["aqi"].iloc[0]), "two pollutants is below the CPCB minimum"

    def test_requires_a_particulate(self):
        out = aqi.compute_naqi(
            pd.DataFrame([{"nitrogen_dioxide": 40.0, "ozone": 50.0, "sulphur_dioxide": 40.0}])
        )
        assert pd.isna(out["aqi"].iloc[0]), "PM2.5 or PM10 is mandatory"

    def test_all_null_row_does_not_raise(self):
        out = aqi.compute_naqi(
            pd.DataFrame([{"pm2_5": np.nan, "pm10": np.nan, "nitrogen_dioxide": np.nan}])
        )
        assert pd.isna(out["aqi"].iloc[0])

    def test_category_agrees_with_value(self):
        out = aqi.compute_naqi(self._frame(pm2_5=110.0))
        assert out["aqi_category"].iloc[0] == aqi.categorise(out["aqi"]).iloc[0]


class TestRollingAverages:
    def test_applies_pollutant_specific_windows(self):
        ts = pd.date_range("2025-01-01", periods=48, freq="h")
        df = pd.DataFrame({
            "city_id": "DEL", "ts": ts,
            "pm2_5": np.arange(48, dtype=float),
            "ozone": np.arange(48, dtype=float),
        })
        out = aqi.rolling_averages(df).sort_values("ts")
        # last row: PM2.5 uses 24h (hours 24..47 -> mean 35.5); O3 uses 8h (40..47 -> 43.5)
        assert out["pm2_5"].iloc[-1] == pytest.approx(35.5)
        assert out["ozone"].iloc[-1] == pytest.approx(43.5)

    def test_incomplete_window_is_null(self):
        ts = pd.date_range("2025-01-01", periods=4, freq="h")
        df = pd.DataFrame({"city_id": "DEL", "ts": ts, "pm2_5": [10.0] * 4})
        out = aqi.rolling_averages(df)
        assert out["pm2_5"].isna().all(), "4 of 24 hours is below the 75% completeness rule"

    def test_cities_do_not_bleed_into_each_other(self):
        ts = pd.date_range("2025-01-01", periods=24, freq="h")
        df = pd.concat([
            pd.DataFrame({"city_id": "DEL", "ts": ts, "pm2_5": 10.0}),
            pd.DataFrame({"city_id": "MUM", "ts": ts, "pm2_5": 100.0}),
        ])
        out = aqi.rolling_averages(df)
        assert out[out.city_id == "DEL"]["pm2_5"].iloc[-1] == pytest.approx(10.0)
        assert out[out.city_id == "MUM"]["pm2_5"].iloc[-1] == pytest.approx(100.0)


class TestGrap:
    @pytest.mark.parametrize(
        "value, stage",
        [(150, None), (250, "Stage I"), (350, "Stage II"), (420, "Stage III"), (480, "Stage IV")],
    )
    def test_stage_thresholds(self, value, stage):
        assert aqi.grap_stage(value)[0] == stage

    def test_null_is_safe(self):
        assert aqi.grap_stage(None) == (None, None)
        assert aqi.grap_stage(float("nan")) == (None, None)
