# VAYU — Urban Air Quality Intelligence

An end-to-end analytics platform for Indian urban air quality: it ingests hourly
atmospheric-composition and weather data for 12 cities, computes India's official
**CPCB National Air Quality Index** from raw pollutant concentrations, models the
health-exposure and regulatory burden, and issues a next-day forecast with
calibrated exceedance alerts.

Air quality is India's largest environmental health problem, and the operational
question is not "how bad was last year" — it is **"is tomorrow bad enough to act
on"**, since GRAP restrictions and school advisories in Delhi-NCR are announced
the evening before they take effect. This project is built around that decision.

```bash
pip install -e .
vayu run          # ingest -> build -> test -> model -> forecast -> report
open reports/dashboard.html
```

---

## What it does

| Layer | What happens |
|---|---|
| **Ingest** | Keyless Open-Meteo APIs — CAMS atmospheric composition (6 pollutants) and ERA5 reanalysis (8 weather variables), hourly, chunked by city-year with retry/backoff and incremental caching to immutable Parquet. |
| **Warehouse** | DuckDB star schema built by ordered, dependency-numbered `.sql` models: staging → hourly fact → daily fact → dimensional marts. |
| **Domain logic** | Full CPCB NAQI implementation — six pollutant sub-indices, piecewise-linear breakpoint interpolation, pollutant-specific averaging windows, the ≥3-pollutant publication rule, and the 16:00 IST bulletin convention. |
| **Data quality** | 23 declarative checks (dbt-style `unique` / `not_null` / `accepted_values` / `relationships`, plus domain and range checks). ERROR severity blocks the pipeline. |
| **Analytics** | Health-exposure marts (WHO 2021 vs India NAAQS), GRAP regulatory-trigger burden, seasonality, and a dust-vs-combustion decomposition. |
| **Forecasting** | Walk-forward backtested next-day AQI regression **plus a separate exceedance-alert classifier**, then live scoring against the current CAMS/ECMWF forecast. |
| **Delivery** | Interactive **Tableau workbook** (4 dashboards), a self-contained HTML dashboard (no CDN, works offline) and a `vayu` CLI. |

**Scale:** 403,776 hourly observations · 16,824 city-days · 12 cities in 11 states and union territories ·
Jan 2023 – Nov 2026 (latest run).

---

## Tableau dashboards

[`tableau/VAYU_Air_Quality_Dashboard.twbx`](tableau/VAYU_Air_Quality_Dashboard.twbx) is a packaged
Tableau workbook built on a daily, city-level extract of the warehouse
([`tableau/Data/vayu_daily.csv`](tableau/Data/vayu_daily.csv): 16,812 city-days, 12 cities, AQI capped at 500).
Open it in Tableau Desktop or Tableau Public (free).

| Dashboard | Sheets |
|---|---|
| **1 Overview** | AQI by City · Category Mix · Monthly Trend |
| **2 Seasons & Dust** | Season x City Heatmap · Month Profile · Dust Effect by Season · Dust Days by City |
| **3 Pollutants & Weather** | Dominant Pollutant · PM2.5 by City · Ventilation vs AQI · Wind vs AQI |
| **4 Geography & Health** | AQI Map · WHO Exceedance · NAAQS Exceedance · Severe Days |

The workbook XML is generated from the CSV by
[`tableau/build_vayu_workbook.py`](tableau/build_vayu_workbook.py):

```bash
python3 tableau/build_vayu_workbook.py tableau
```

---

## Three findings worth reading

### 1. The point forecast misses severe days, and the alert head only partly fixes it

Walk-forward backtest, expanding window, 8 folds, strictly time-ordered
(latest run, data to 2 Nov 2026):

| Model | MAE | RMSE | R² | Skill vs persistence | Category acc. | Severe recall |
|---|---|---|---|---|---|---|
| GBM + weather forecast | **35.0** | 79.8 | 0.68 | **+8.4%** | 73.4% | 0.30 |
| GBM, observed only | 36.7 | 83.0 | 0.65 | +2.7% | 72.7% | 0.27 |
| Persistence | 36.9 | 80.2 | 0.63 | — | 73.3% | **0.56** |
| Climatology | 58.5 | 117.6 | 0.19 | −61% | 59.3% | 0.06 |

Gradient boosting beats "tomorrow looks like today" by 8.4% on mean error, but
because it is fit to minimise mean error it **shrinks toward the middle of the
distribution and is clearly worse than persistence on the rare severe days**
(recall 0.30 vs 0.56). Those are the days a forecast most needs to catch, and
the MAE table alone would hide that.

The second head is a dedicated classifier on the exceedance event, with its
decision threshold tuned on a temporal hold-out carved from the end of each
training window (never on the test fold) to target 85% recall:

| Event | Folds scored | Base rate | Alert recall | Precision | ROC-AUC | Persistence recall |
|---|---|---|---|---|---|---|
| AQI ≥ 201 (Poor) | 8 | 28% | **0.80** | 0.76 | 0.95 | 0.74 |
| AQI ≥ 401 (Severe) | 3 | 4% | 0.56 | 0.47 | 0.94 | **0.61** |

For **Poor** days the alert head works: it catches 80% of them against 74% for
persistence, at 76% precision. For **Severe** days it does not yet beat
persistence. Only 3 of the 8 folds had enough severe days in training and test
to fit and score it, and recall swung widely between them (0.23, 0.99, 0.46).
Severe-day alerting is the main open problem in this project. An earlier run
on less data reported a higher severe recall; it did not reproduce once the
data was extended, so it is no longer quoted here.

### 2. A third of Delhi's summer index is wind-blown dust, not combustion

Recomputing the NAQI with PM10 withheld separates the coarse mineral fraction
from combustion-driven pollution:

| Season | Full NAQI | NAQI excl. PM10 | Dust-dominated days |
|---|---|---|---|
| Summer | 290 | **220** | 173 |
| Monsoon | 239 | 212 | 95 |
| Winter | 229 | 229 | 0 |
| Post-monsoon | 224 | 222 | 5 |

Winter pollution is *entirely* combustion-driven — withholding PM10 changes
nothing. Pre-monsoon pollution is ~70 index points of Thar desert dust. That
distinction matters for policy: no amount of vehicle or industrial control acts
on wind-blown dust, so the two seasons need different instruments.

### 3. Every city in the study exceeds WHO guidance, but they fail differently

Mean PM2.5 (µg/m³) against the WHO 2021 annual guideline of 5 and India's own
NAAQS limit of 40: Gurugram 85, Delhi 73, Patna 59, Kolkata 56, Lucknow 56 —
all breaching the national standard — down to Bengaluru 21 and Chennai 22, which
clear NAAQS but still sit at 4× WHO guidance. The five worst are all in the
Indo-Gangetic plain, whose topography and winter meteorology trap emissions
regardless of local source strength.

---

## Honest limitations

**These are modelled concentrations, not station readings.** CAMS is a ~40 km
global chemical-transport model. It resolves regional dust transport well but
smooths the intense, local winter build-up in the Indo-Gangetic plain, so
absolute winter PM2.5 runs below CPCB station values and pre-monsoon PM10 runs
above them. In this dataset that is enough to place Delhi's modelled seasonal
peak in summer rather than post-monsoon — the PM10 decomposition above moves it
back to winter, which is the correct ordering. **Do not quote the absolute
values as station-equivalent.** Rankings, seasonal structure, and forecast skill
are unaffected, because the forecast is evaluated against the same source it is
trained on.

**The exposure mart reports person-days above guideline, not attributable
mortality.** Converting concentration to deaths needs a concentration–response
function and local baseline disease rates this project does not have.

**The `gbm_plus_wx_forecast` backtest uses ERA5 reanalysis for tomorrow's
weather**, i.e. a *perfect* weather forecast. It is an upper bound on what the
weather input can contribute — which is why `gbm_observed` is reported beside it
as the leakage-free floor. The gap between the two (+5.7 points of skill) is the
value a real NWP forecast could add at best.

---

## Architecture

```
config/cities.yml          city registry (coords, population, GRAP membership)
         │
         ▼
src/vayu/ingest.py         Open-Meteo CAMS + ERA5, retry/backoff, incremental
         │                 └─> data/raw/{air_quality,weather,forecast}/*.parquet
         ▼
sql/01_dim_city.sql        registry -> dimension
sql/02_stg_observations    raw Parquet -> hourly city grain (FULL OUTER JOIN)
         │
         ├─ src/vayu/aqi.py    CPCB averaging windows + sub-indices + NAQI
         ▼
sql/03_fct_aqi_hourly      hourly fact with index attached
sql/04_dim_date            calendar spine, IMD seasons
sql/05_fct_aqi_daily       CPCB 16:00 bulletin (24h rule + O3/CO daily-max rule)
sql/06..08_mart_*          monthly scorecard · GRAP burden · health exposure
         │
         ├─ src/vayu/quality.py   23 checks, ERROR blocks the build
         ├─ src/vayu/features.py  lags, rolling stats, ventilation index, calendar
         ├─ src/vayu/models.py    walk-forward backtest, regression + alert heads
         ├─ src/vayu/forecast.py  live CAMS scoring + T+1 model + GRAP mapping
         ▼
src/vayu/report.py         self-contained HTML dashboard
```

### Why the index is computed in Python, not SQL

The breakpoint tables are regulatory logic. Piecewise interpolation across six
bands and six pollutants is far more legible — and far more *testable* — as a
function than as a nested `CASE`. `tests/test_aqi.py` pins every band edge
against the published CPCB table; a nested SQL expression could not be tested
that way.

### Why walk-forward, never a random split

The target is strongly autocorrelated and the features include 30-day rolling
means. A shuffled split would leak neighbouring days into training and report a
score the model could never reproduce in service. `tests/test_features.py`
enforces this structurally — it asserts no feature correlates perfectly with the
target and that forecast-only columns never appear in the observed-only set.

---

## CLI

```bash
vayu ingest              # download history + live forecast (incremental)
vayu ingest --refresh    # force re-fetch of cached city-years
vayu build               # rebuild the DuckDB warehouse
vayu test                # data quality suite (exit 1 on ERROR-severity failure)
vayu model --folds 8     # walk-forward backtest, writes reports/*.csv
vayu forecast --days 5   # score the live CAMS forecast + T+1 model
vayu report              # build reports/dashboard.html
vayu run                 # everything, in order
```

Query the warehouse directly:

```bash
duckdb data/warehouse/vayu.duckdb -c \
  "SELECT city_name, annual_pm25, days_severe FROM mart_health_burden WHERE year=2025 ORDER BY 2 DESC"
```

## Tests

```bash
pytest        # 66 tests: CPCB index correctness, averaging windows, leakage guards
```

## Stack

Python 3.11+ · DuckDB · pandas · scikit-learn (HistGradientBoosting) · Plotly ·
PyArrow · pytest

## Data sources

- **[Open-Meteo Air Quality API](https://open-meteo.com/en/docs/air-quality-api)** — CAMS global atmospheric composition
- **[Open-Meteo Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api)** — ERA5 reanalysis
- **CPCB**, *National Air Quality Index*, CUPS/82/2014 — breakpoints and bulletin rules
- **WHO**, *Global Air Quality Guidelines*, 2021 — exposure thresholds
- **CAQM** — Graded Response Action Plan stage schedule for Delhi-NCR

Both APIs are free and keyless for non-commercial use.
