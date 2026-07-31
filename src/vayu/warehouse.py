"""DuckDB warehouse build: raw Parquet -> staging -> facts -> marts.

Models are plain .sql files executed in filename order, which is also dependency
order. The one break in the chain is fct_aqi_hourly, whose input frame is
produced in Python because the CPCB index logic lives there; the loader
registers that frame before running 03_*.sql.
"""

from __future__ import annotations

import logging
import time

import duckdb
import pandas as pd

from . import aqi
from .config import DB_PATH, RAW_DIR, SQL_DIR, WAREHOUSE_DIR, cities

log = logging.getLogger(__name__)

RAW_POLLUTANT_COLS = [
    "pm2_5",
    "pm10",
    "nitrogen_dioxide",
    "sulphur_dioxide",
    "ozone",
    "carbon_monoxide",
]


def connect(read_only: bool = False) -> duckdb.DuckDBPyConnection:
    WAREHOUSE_DIR.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(DB_PATH), read_only=read_only)


def _cities_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "city_id": c.id,
                "city_name": c.name,
                "state": c.state,
                "lat": c.lat,
                "lon": c.lon,
                "population_m": c.population_m,
                "grap_region": c.grap_region,
            }
            for c in cities()
        ]
    )


def _register_sources(con: duckdb.DuckDBPyConnection) -> None:
    """Expose config and raw Parquet to SQL as views."""
    con.register("src_cities", _cities_frame())
    for kind, view in (("air_quality", "raw_air_quality"), ("weather", "raw_weather")):
        if not list((RAW_DIR / kind).glob("*.parquet")):
            raise FileNotFoundError(f"no raw {kind} Parquet found; run `vayu ingest` first")
        # DuckDB cannot bind parameters inside CREATE VIEW, so the path is
        # inlined. It comes from project config, never from user input.
        glob = str(RAW_DIR / kind / "*.parquet").replace("'", "''")
        con.execute(f"CREATE OR REPLACE VIEW {view} AS SELECT * FROM read_parquet('{glob}')")


def _run_sql(con: duckdb.DuckDBPyConnection, name: str) -> None:
    path = SQL_DIR / name
    t0 = time.perf_counter()
    con.execute(path.read_text())
    log.info("  %-28s %.2fs", name, time.perf_counter() - t0)


def _build_naqi_frame(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Apply CPCB averaging windows and the NAQI to the staged hourly grain."""
    staged = con.execute(
        "SELECT * FROM stg_observations ORDER BY city_id, ts"
    ).df()
    log.info("  staged rows: %s", f"{len(staged):,}")

    # Preserve instantaneous concentrations before the rolling means overwrite them.
    raw = staged[RAW_POLLUTANT_COLS].add_suffix("_raw")
    staged = pd.concat([staged, raw], axis=1)

    averaged = aqi.rolling_averages(staged)
    return aqi.compute_naqi(averaged)


def build(rebuild_index: bool = True) -> dict[str, int]:
    """Build every model and return row counts per table."""
    con = connect()
    try:
        _register_sources(con)
        log.info("building warehouse -> %s", DB_PATH)

        _run_sql(con, "01_dim_city.sql")
        _run_sql(con, "02_stg_observations.sql")

        if rebuild_index or not _table_exists(con, "fct_aqi_hourly"):
            naqi_input = _build_naqi_frame(con)
            con.register("naqi_input", naqi_input)
            _run_sql(con, "03_fct_aqi_hourly.sql")
            con.unregister("naqi_input")

        for model in (
            "04_dim_date.sql",
            "05_fct_aqi_daily.sql",
            "06_mart_city_month.sql",
            "07_mart_grap_ncr.sql",
            "08_mart_health_burden.sql",
        ):
            _run_sql(con, model)

        counts = {}
        for (name,) in con.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_type = 'BASE TABLE' ORDER BY table_name"
        ).fetchall():
            counts[name] = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        return counts
    finally:
        con.close()


def _table_exists(con: duckdb.DuckDBPyConnection, name: str) -> bool:
    return bool(
        con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = ?", [name]
        ).fetchone()
    )


def query(sql: str, params: list | None = None) -> pd.DataFrame:
    """Run a read-only query against the warehouse."""
    con = connect(read_only=True)
    try:
        return con.execute(sql, params or []).df()
    finally:
        con.close()
