"""Project paths and city registry."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
WAREHOUSE_DIR = DATA_DIR / "warehouse"
SQL_DIR = ROOT / "sql"
REPORT_DIR = ROOT / "reports"

DB_PATH = WAREHOUSE_DIR / "vayu.duckdb"

TIMEZONE = "Asia/Kolkata"

# Pollutants pulled from the CAMS global atmospheric composition model.
POLLUTANTS = [
    "pm2_5",
    "pm10",
    "nitrogen_dioxide",
    "sulphur_dioxide",
    "ozone",
    "carbon_monoxide",
]

# ERA5 reanalysis / forecast weather variables. Boundary-layer height and wind
# speed drive dispersion; they carry most of the day-to-day signal in winter.
WEATHER_VARS = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "precipitation",
    "surface_pressure",
    "wind_speed_10m",
    "wind_direction_10m",
    "boundary_layer_height",
]


@dataclass(frozen=True)
class City:
    id: str
    name: str
    state: str
    lat: float
    lon: float
    population_m: float
    grap_region: bool


@lru_cache(maxsize=1)
def _load() -> dict:
    with open(CONFIG_DIR / "cities.yml") as fh:
        return yaml.safe_load(fh)


@lru_cache(maxsize=1)
def cities() -> list[City]:
    return [City(**c) for c in _load()["cities"]]


def city_by_id(city_id: str) -> City:
    for c in cities():
        if c.id == city_id:
            return c
    raise KeyError(f"unknown city id: {city_id}")


def history_start() -> date:
    return date.fromisoformat(_load()["history_start"])


def ensure_dirs() -> None:
    for d in (RAW_DIR, WAREHOUSE_DIR, REPORT_DIR):
        d.mkdir(parents=True, exist_ok=True)
