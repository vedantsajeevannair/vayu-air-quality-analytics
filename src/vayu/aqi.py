"""India's National Air Quality Index (CPCB, 2014) and the NCR GRAP schedule.

The NAQI is not the US EPA AQI: it uses different breakpoints, a 0-500 scale with
six named bands, and a sub-index-per-pollutant formulation where the reported
index is the *worst* sub-index rather than a blend.

Reference: CPCB, "National Air Quality Index" (Control of Urban Pollution Series,
CUPS/82/2014), Table 3 breakpoints.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

# AQI band edges shared by every pollutant sub-index.
_INDEX_BANDS = [(0, 50), (51, 100), (101, 200), (201, 300), (301, 400), (401, 500)]

# Concentration breakpoints per pollutant, aligned index-for-index with
# _INDEX_BANDS. Units: ug/m3 except CO which is mg/m3.
BREAKPOINTS: dict[str, list[tuple[float, float]]] = {
    # PM2.5, 24-hour average
    "pm2_5": [(0, 30), (30, 60), (60, 90), (90, 120), (120, 250), (250, 380)],
    # PM10, 24-hour average
    "pm10": [(0, 50), (50, 100), (100, 250), (250, 350), (350, 430), (430, 510)],
    # NO2, 24-hour average
    "nitrogen_dioxide": [(0, 40), (40, 80), (80, 180), (180, 280), (280, 400), (400, 520)],
    # SO2, 24-hour average
    "sulphur_dioxide": [(0, 40), (40, 80), (80, 380), (380, 800), (800, 1600), (1600, 2400)],
    # O3, 8-hour rolling maximum
    "ozone": [(0, 50), (50, 100), (100, 168), (168, 208), (208, 748), (748, 1288)],
    # CO, 8-hour rolling maximum, mg/m3
    "carbon_monoxide": [(0, 1.0), (1.0, 2.0), (2.0, 10), (10, 17), (17, 34), (34, 51)],
}

# Averaging rule per pollutant, in hours, per CPCB Table 2.
AVERAGING_HOURS = {
    "pm2_5": 24,
    "pm10": 24,
    "nitrogen_dioxide": 24,
    "sulphur_dioxide": 24,
    "ozone": 8,
    "carbon_monoxide": 8,
}

CATEGORIES = [
    (0, 50, "Good"),
    (51, 100, "Satisfactory"),
    (101, 200, "Moderate"),
    (201, 300, "Poor"),
    (301, 400, "Very Poor"),
    (401, 10_000, "Severe"),
]

CATEGORY_ORDER = ["Good", "Satisfactory", "Moderate", "Poor", "Very Poor", "Severe"]

CATEGORY_COLOURS = {
    "Good": "#4CAF50",
    "Satisfactory": "#A3C853",
    "Moderate": "#FFF176",
    "Poor": "#FF9800",
    "Very Poor": "#E53935",
    "Severe": "#8E24AA",
}

# Health guidance shown alongside each band, condensed from CPCB's public
# advisory table.
HEALTH_ADVISORY = {
    "Good": "Minimal impact.",
    "Satisfactory": "Minor breathing discomfort to sensitive people.",
    "Moderate": "Breathing discomfort to people with lung or heart disease, children and older adults.",
    "Poor": "Breathing discomfort to most people on prolonged exposure.",
    "Very Poor": "Respiratory illness on prolonged exposure; pronounced effects for those with existing conditions.",
    "Severe": "Affects healthy people and seriously impacts those with existing disease; avoid outdoor activity.",
}

# Graded Response Action Plan stages for Delhi-NCR (CAQM revised schedule).
GRAP_STAGES = [
    (201, 300, "Stage I", "Poor", "Dust control at construction sites; mechanised road sweeping; enforce PUC checks."),
    (301, 400, "Stage II", "Very Poor", "Ban on coal/firewood in eateries; diesel generator restrictions; parking fee hikes."),
    (401, 450, "Stage III", "Severe", "Halt non-essential construction; BS-III petrol / BS-IV diesel car ban; primary schools to hybrid mode."),
    (451, 10_000, "Stage IV", "Severe+", "Truck entry ban; all construction halted; offices at 50% capacity; schools may close."),
]


def sub_index(concentration: pd.Series | np.ndarray, pollutant: str) -> pd.Series:
    """Piecewise-linear CPCB sub-index for one pollutant.

    Within a band the index is interpolated linearly between the band edges:
        I = I_lo + (I_hi - I_lo) / (C_hi - C_lo) * (C - C_lo)

    Concentrations above the top breakpoint are extrapolated along the slope of
    the final band rather than clipped at 500. CPCB reports these as "500+";
    keeping the true magnitude matters because Delhi routinely exceeds the top
    breakpoint in winter and clipping would flatten exactly the episodes this
    project exists to study. Callers that need the official display value should
    clip to 500 at presentation time.
    """
    if pollutant not in BREAKPOINTS:
        raise KeyError(f"no CPCB breakpoints defined for {pollutant!r}")

    c = pd.Series(concentration, dtype="float64").reset_index(drop=True)
    out = pd.Series(np.nan, index=c.index, dtype="float64")
    bands = BREAKPOINTS[pollutant]

    for i, (c_lo, c_hi) in enumerate(bands):
        i_lo, i_hi = _INDEX_BANDS[i]
        last = i == len(bands) - 1
        mask = (c >= c_lo) & ((c <= c_hi) if last else (c < c_hi))
        if mask.any():
            out.loc[mask] = i_lo + (i_hi - i_lo) / (c_hi - c_lo) * (c.loc[mask] - c_lo)

    # Above the final breakpoint: continue the last band's slope.
    c_lo, c_hi = bands[-1]
    i_lo, i_hi = _INDEX_BANDS[-1]
    over = c > c_hi
    if over.any():
        out.loc[over] = i_lo + (i_hi - i_lo) / (c_hi - c_lo) * (c.loc[over] - c_lo)

    out.loc[c < 0] = np.nan
    return out.round(0)


def categorise(aqi: pd.Series | np.ndarray) -> pd.Series:
    """Map an AQI value to its CPCB band name.

    CPCB states the bands over integers (0-50, 51-100, ...). Bucketing on the
    upper edge instead of those literal ranges keeps the mapping total for
    continuous input: a model predicting 50.4 belongs in 'Good', but a literal
    between(51, 100) test would leave it unlabelled.
    """
    a = pd.Series(aqi, dtype="float64").reset_index(drop=True)
    out = pd.Series(pd.NA, index=a.index, dtype="object")
    lower = -np.inf
    for _, hi, name in CATEGORIES:
        out.loc[(a > lower) & (a <= hi)] = name
        lower = hi
    out.loc[a.isna()] = pd.NA
    return out


def grap_stage(aqi: float | None) -> tuple[str | None, str | None]:
    """Return (stage, action summary) for an NCR AQI value."""
    if aqi is None or pd.isna(aqi):
        return None, None
    for lo, hi, stage, _band, actions in GRAP_STAGES:
        if lo <= aqi <= hi:
            return stage, actions
    return None, None


def rolling_averages(hourly: pd.DataFrame) -> pd.DataFrame:
    """Apply each pollutant's CPCB averaging window to an hourly frame.

    Expects columns ``city_id``, ``ts`` and one column per pollutant. Returns the
    same shape with each pollutant replaced by its trailing rolling mean over the
    window CPCB prescribes (24h for particulates/NO2/SO2, 8h for O3 and CO).

    A window is only valid with at least 75% of its hours present, mirroring
    CPCB's data-completeness rule; otherwise the value is left null and flows
    through to the sub-index as missing.
    """
    frames = []
    for city_id, grp in hourly.sort_values("ts").groupby("city_id", sort=False):
        g = grp.set_index("ts")
        for pollutant, window in AVERAGING_HOURS.items():
            if pollutant not in g.columns:
                continue
            min_periods = int(np.ceil(window * 0.75))
            g[pollutant] = (
                g[pollutant].rolling(f"{window}h", min_periods=min_periods).mean()
            )
        g["city_id"] = city_id
        frames.append(g.reset_index())
    return pd.concat(frames, ignore_index=True)


def compute_naqi(averaged: pd.DataFrame, min_pollutants: int = 3) -> pd.DataFrame:
    """Compute the overall NAQI from CPCB-averaged pollutant concentrations.

    CPCB requires sub-indices for at least three pollutants, of which one must be
    PM2.5 or PM10, before an index may be published. Rows failing that test get a
    null AQI rather than an optimistic partial one.

    Adds: ``sub_<pollutant>`` columns, ``aqi``, ``aqi_category`` and
    ``dominant_pollutant`` (the pollutant whose sub-index set the AQI).
    """
    df = averaged.copy()
    sub_cols = []
    for pollutant in BREAKPOINTS:
        if pollutant not in df.columns:
            continue
        col = f"sub_{pollutant}"
        df[col] = sub_index(df[pollutant], pollutant).values
        sub_cols.append(col)

    subs = df[sub_cols]
    n_present = subs.notna().sum(axis=1)

    pm_cols = [c for c in ("sub_pm2_5", "sub_pm10") if c in sub_cols]
    has_pm = subs[pm_cols].notna().any(axis=1) if pm_cols else pd.Series(False, index=df.index)

    valid = (n_present >= min_pollutants) & has_pm

    df["aqi"] = subs.max(axis=1).where(valid)

    # idxmax raises on all-NaN rows, which every city has during the 24h warm-up
    # at the start of its series, so only resolve the driver where an index exists.
    dominant = pd.Series(pd.NA, index=df.index, dtype="object")
    if valid.any():
        dominant.loc[valid] = (
            subs.loc[valid].idxmax(axis=1).str.replace("sub_", "", regex=False)
        )
    df["dominant_pollutant"] = dominant
    df["aqi_category"] = categorise(df["aqi"]).values
    df["n_pollutants"] = n_present
    return df
