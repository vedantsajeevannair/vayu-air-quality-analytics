"""Ingestion from the Open-Meteo CAMS (air quality) and ERA5 (weather) APIs.

Both endpoints are keyless and rate-limited by IP, so the client here is
deliberately polite: chunked by calendar year, retried with exponential backoff,
and incremental — a city-year already on disk is not re-fetched unless the
caller asks for a refresh. Raw responses land in Parquet under data/raw/ and are
never mutated in place; every downstream table is rebuilt from them.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta

import pandas as pd
import requests

from .config import POLLUTANTS, RAW_DIR, TIMEZONE, WEATHER_VARS, City, cities, history_start

log = logging.getLogger(__name__)

AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AQ_FORECAST_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"

MAX_RETRIES = 4
BACKOFF_BASE = 2.0
POLITE_DELAY = 0.6  # seconds between successful calls


class IngestError(RuntimeError):
    pass


def _get(url: str, params: dict) -> dict:
    """GET with retry/backoff. Raises IngestError once retries are exhausted."""
    last_err: Exception | None = None
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.get(url, params=params, timeout=60)
            if resp.status_code == 429:
                wait = BACKOFF_BASE ** (attempt + 2)
                log.warning("rate limited, sleeping %.0fs", wait)
                time.sleep(wait)
                continue
            resp.raise_for_status()
            payload = resp.json()
            if "error" in payload and payload.get("error"):
                raise IngestError(payload.get("reason", "unknown API error"))
            time.sleep(POLITE_DELAY)
            return payload
        except (requests.RequestException, ValueError) as exc:
            last_err = exc
            wait = BACKOFF_BASE**attempt
            log.warning("request failed (%s), retry in %.0fs", exc, wait)
            time.sleep(wait)
    raise IngestError(f"GET {url} failed after {MAX_RETRIES} attempts: {last_err}")


def _to_frame(payload: dict, variables: list[str], city: City) -> pd.DataFrame:
    hourly = payload.get("hourly")
    if not hourly or not hourly.get("time"):
        return pd.DataFrame()
    df = pd.DataFrame({"ts": pd.to_datetime(hourly["time"])})
    for var in variables:
        df[var] = hourly.get(var, [None] * len(df))
    df.insert(0, "city_id", city.id)
    return df


def _year_chunks(start: date, end: date) -> list[tuple[date, date]]:
    chunks = []
    cursor = start
    while cursor <= end:
        year_end = date(cursor.year, 12, 31)
        chunk_end = min(year_end, end)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def _raw_path(kind: str, city_id: str, year: int) -> "object":
    return RAW_DIR / kind / f"{city_id}_{year}.parquet"


def _fetch_chunk(kind: str, city: City, start: date, end: date) -> pd.DataFrame:
    common = {
        "latitude": city.lat,
        "longitude": city.lon,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "timezone": TIMEZONE,
    }
    if kind == "air_quality":
        payload = _get(AQ_URL, {**common, "hourly": ",".join(POLLUTANTS)})
        return _to_frame(payload, POLLUTANTS, city)
    if kind == "weather":
        payload = _get(ARCHIVE_URL, {**common, "hourly": ",".join(WEATHER_VARS)})
        return _to_frame(payload, WEATHER_VARS, city)
    raise ValueError(kind)


def ingest_history(
    start: date | None = None,
    end: date | None = None,
    refresh: bool = False,
    city_ids: list[str] | None = None,
) -> dict[str, int]:
    """Download hourly history for every configured city.

    Returns a per-source row count. Chunks are cached per city-year; the current
    (incomplete) year is always re-fetched so the tail stays fresh.
    """
    start = start or history_start()
    end = end or date.today()
    targets = [c for c in cities() if not city_ids or c.id in city_ids]
    counts = {"air_quality": 0, "weather": 0}

    for kind in ("air_quality", "weather"):
        (RAW_DIR / kind).mkdir(parents=True, exist_ok=True)
        for city in targets:
            for chunk_start, chunk_end in _year_chunks(start, end):
                path = _raw_path(kind, city.id, chunk_start.year)
                is_current_year = chunk_end >= date.today().replace(month=1, day=1) and chunk_start.year == date.today().year
                if path.exists() and not refresh and not is_current_year:
                    counts[kind] += len(pd.read_parquet(path))
                    continue
                log.info("fetching %s %s %s..%s", kind, city.id, chunk_start, chunk_end)
                df = _fetch_chunk(kind, city, chunk_start, chunk_end)
                if df.empty:
                    log.warning("empty response for %s %s %s", kind, city.id, chunk_start.year)
                    continue
                df.to_parquet(path, index=False)
                counts[kind] += len(df)
    return counts


def ingest_forecast(days: int = 5, city_ids: list[str] | None = None) -> pd.DataFrame:
    """Pull the forward-looking CAMS pollutant + ECMWF weather forecast.

    Used to score the trained model for tomorrow rather than only backtest it,
    and stored separately from history so a forecast is never mistaken for an
    observation.
    """
    targets = [c for c in cities() if not city_ids or c.id in city_ids]
    (RAW_DIR / "forecast").mkdir(parents=True, exist_ok=True)
    frames = []
    run_ts = datetime.now()

    for city in targets:
        aq = _get(
            AQ_FORECAST_URL,
            {
                "latitude": city.lat,
                "longitude": city.lon,
                "hourly": ",".join(POLLUTANTS),
                "past_days": 7,
                "forecast_days": days,
                "timezone": TIMEZONE,
            },
        )
        wx = _get(
            FORECAST_URL,
            {
                "latitude": city.lat,
                "longitude": city.lon,
                "hourly": ",".join(WEATHER_VARS),
                "past_days": 7,
                "forecast_days": days,
                "timezone": TIMEZONE,
            },
        )
        aq_df = _to_frame(aq, POLLUTANTS, city)
        wx_df = _to_frame(wx, WEATHER_VARS, city)
        if aq_df.empty or wx_df.empty:
            log.warning("incomplete forecast for %s", city.id)
            continue
        frames.append(aq_df.merge(wx_df, on=["city_id", "ts"], how="outer"))

    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    out["run_ts"] = run_ts
    out.to_parquet(RAW_DIR / "forecast" / "latest.parquet", index=False)
    return out


def load_raw(kind: str) -> pd.DataFrame:
    """Read every cached chunk for a source into one frame."""
    folder = RAW_DIR / kind
    files = sorted(folder.glob("*.parquet")) if folder.exists() else []
    if not files:
        raise FileNotFoundError(f"no raw {kind} data; run `vayu ingest` first")
    return pd.concat((pd.read_parquet(f) for f in files), ignore_index=True)
