"""Declarative data-quality tests over the warehouse.

Each check is a SQL query that returns the number of *offending* rows: 0 means
pass. Checks carry a severity -- ERROR fails the build, WARN is recorded and
surfaced in the report but does not block. This is deliberately modelled on the
dbt test taxonomy (not_null / unique / accepted_values / relationships) plus
domain checks that only make sense for atmospheric data.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import pandas as pd

from .aqi import CATEGORY_ORDER
from .warehouse import connect

log = logging.getLogger(__name__)

ERROR = "ERROR"
WARN = "WARN"


@dataclass(frozen=True)
class Check:
    name: str
    table: str
    kind: str
    severity: str
    sql: str
    description: str


def _accepted_values(table: str, column: str, values: list[str]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"SELECT COUNT(*) FROM {table} WHERE {column} IS NOT NULL AND {column} NOT IN ({quoted})"


# Plausibility ceilings. These are not regulatory limits -- they are "no real
# instrument in India has ever reported this" bounds, set well above the worst
# observed Delhi winter values so that a genuine severe episode is never flagged
# as bad data, while a unit error or a model glitch still is.
_RANGE_LIMITS = {
    "pm2_5_raw": (0, 2000),
    "pm10_raw": (0, 3000),
    "nitrogen_dioxide_raw": (0, 1000),
    "sulphur_dioxide_raw": (0, 1000),
    "ozone_raw": (0, 800),
    "carbon_monoxide_raw": (0, 100),
    "temperature_2m": (-20, 60),
    "relative_humidity_2m": (0, 100),
    "wind_speed_10m": (0, 200),
    "boundary_layer_height": (0, 6000),
}


def build_checks() -> list[Check]:
    checks: list[Check] = [
        Check(
            "unique__fct_aqi_hourly__city_ts",
            "fct_aqi_hourly",
            "unique",
            ERROR,
            "SELECT COUNT(*) FROM (SELECT city_id, ts FROM fct_aqi_hourly "
            "GROUP BY 1,2 HAVING COUNT(*) > 1)",
            "One row per city-hour; duplicates would double-count in every mart.",
        ),
        Check(
            "unique__fct_aqi_daily__city_date",
            "fct_aqi_daily",
            "unique",
            ERROR,
            "SELECT COUNT(*) FROM (SELECT city_id, obs_date FROM fct_aqi_daily "
            "GROUP BY 1,2 HAVING COUNT(*) > 1)",
            "One bulletin per city per day.",
        ),
        Check(
            "not_null__fct_aqi_hourly__keys",
            "fct_aqi_hourly",
            "not_null",
            ERROR,
            "SELECT COUNT(*) FROM fct_aqi_hourly WHERE city_id IS NULL OR ts IS NULL",
            "Grain keys must never be null.",
        ),
        Check(
            "relationships__fct_aqi_daily__city_id",
            "fct_aqi_daily",
            "relationships",
            ERROR,
            "SELECT COUNT(*) FROM fct_aqi_daily f "
            "LEFT JOIN dim_city c USING (city_id) WHERE c.city_id IS NULL",
            "Every fact row joins to a configured city.",
        ),
        Check(
            "relationships__fct_aqi_daily__date",
            "fct_aqi_daily",
            "relationships",
            ERROR,
            "SELECT COUNT(*) FROM fct_aqi_daily f "
            "LEFT JOIN dim_date d ON d.date_key = f.obs_date WHERE d.date_key IS NULL",
            "Every fact date exists on the calendar spine.",
        ),
        Check(
            "accepted_values__fct_aqi_daily__category",
            "fct_aqi_daily",
            "accepted_values",
            ERROR,
            _accepted_values("fct_aqi_daily", "aqi_category", CATEGORY_ORDER),
            "AQI band must be one of the six CPCB categories.",
        ),
        Check(
            "domain__aqi_matches_category",
            "fct_aqi_hourly",
            "domain",
            ERROR,
            """
            SELECT COUNT(*) FROM fct_aqi_hourly
            WHERE aqi IS NOT NULL AND aqi_category IS NOT NULL AND NOT (
                 (aqi <=  50 AND aqi_category = 'Good')
              OR (aqi BETWEEN  51 AND 100 AND aqi_category = 'Satisfactory')
              OR (aqi BETWEEN 101 AND 200 AND aqi_category = 'Moderate')
              OR (aqi BETWEEN 201 AND 300 AND aqi_category = 'Poor')
              OR (aqi BETWEEN 301 AND 400 AND aqi_category = 'Very Poor')
              OR (aqi >= 401 AND aqi_category = 'Severe')
            )
            """,
            "Index value and its published band must agree.",
        ),
        Check(
            "domain__aqi_is_max_subindex",
            "fct_aqi_hourly",
            "domain",
            ERROR,
            """
            SELECT COUNT(*) FROM fct_aqi_hourly
            WHERE aqi IS NOT NULL
              AND abs(aqi - GREATEST(
                    COALESCE(sub_pm2_5, -1), COALESCE(sub_pm10, -1),
                    COALESCE(sub_nitrogen_dioxide, -1), COALESCE(sub_sulphur_dioxide, -1),
                    COALESCE(sub_ozone, -1), COALESCE(sub_carbon_monoxide, -1))) > 0.5
            """,
            "CPCB defines the NAQI as the worst sub-index, not an average.",
        ),
        Check(
            "domain__dominant_pollutant_set",
            "fct_aqi_hourly",
            "domain",
            ERROR,
            "SELECT COUNT(*) FROM fct_aqi_hourly WHERE aqi IS NOT NULL AND dominant_pollutant IS NULL",
            "A published index always names the pollutant that drove it.",
        ),
        Check(
            "domain__min_pollutants_rule",
            "fct_aqi_hourly",
            "domain",
            ERROR,
            "SELECT COUNT(*) FROM fct_aqi_hourly WHERE aqi IS NOT NULL AND n_pollutants < 3",
            "CPCB requires >=3 pollutants before an index may be published.",
        ),
        Check(
            "completeness__aqi_coverage",
            "fct_aqi_hourly",
            "completeness",
            WARN,
            "SELECT CAST(100 * SUM(CASE WHEN aqi IS NULL THEN 1 ELSE 0 END) / COUNT(*) AS INT) - 5 "
            "FROM fct_aqi_hourly",
            "Expect <5% of hours without a publishable index (warm-up window aside).",
        ),
        Check(
            "completeness__no_missing_days",
            "fct_aqi_daily",
            "completeness",
            WARN,
            """
            WITH expected AS (
                SELECT c.city_id, d.date_key
                FROM dim_city c CROSS JOIN dim_date d
            )
            SELECT COUNT(*) FROM expected e
            LEFT JOIN fct_aqi_daily f ON f.city_id = e.city_id AND f.obs_date = e.date_key
            WHERE f.city_id IS NULL
            """,
            "Every city should have a row for every calendar day in range.",
        ),
        Check(
            "freshness__latest_observation",
            "fct_aqi_hourly",
            "freshness",
            WARN,
            "SELECT CASE WHEN MAX(ts) < now() - INTERVAL 72 HOUR THEN 1 ELSE 0 END FROM fct_aqi_hourly",
            "Warehouse should be no more than 72h behind real time.",
        ),
    ]

    for col, (lo, hi) in _RANGE_LIMITS.items():
        checks.append(
            Check(
                f"range__{col}",
                "fct_aqi_hourly",
                "range",
                WARN,
                f"SELECT COUNT(*) FROM fct_aqi_hourly "
                f"WHERE {col} IS NOT NULL AND ({col} < {lo} OR {col} > {hi})",
                f"{col} outside plausible bound [{lo}, {hi}].",
            )
        )
    return checks


def run(verbose: bool = True) -> pd.DataFrame:
    """Execute every check. Returns a results frame; caller decides on exit code."""
    con = connect(read_only=True)
    rows = []
    try:
        for check in build_checks():
            try:
                offending = con.execute(check.sql).fetchone()[0] or 0
                offending = max(int(offending), 0)
                status = "PASS" if offending == 0 else check.severity
                error = None
            except Exception as exc:  # a check that cannot run is itself a failure
                offending, status, error = -1, "ERROR", str(exc)
            rows.append(
                {
                    "check": check.name,
                    "table": check.table,
                    "kind": check.kind,
                    "severity": check.severity,
                    "status": status,
                    "offending_rows": offending,
                    "description": check.description,
                    "error": error,
                }
            )
            if verbose:
                mark = {"PASS": "PASS", ERROR: "FAIL", WARN: "WARN"}[status]
                log.info("  [%-4s] %-42s %s", mark, check.name, "" if offending <= 0 else f"{offending:,} rows")
    finally:
        con.close()
    return pd.DataFrame(rows)


def summarise(results: pd.DataFrame) -> tuple[int, int, int]:
    passed = int((results.status == "PASS").sum())
    warned = int((results.status == WARN).sum())
    failed = int((results.status == ERROR).sum())
    return passed, warned, failed
