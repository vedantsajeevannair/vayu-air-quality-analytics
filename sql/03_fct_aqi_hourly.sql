-- fct_aqi_hourly: hourly grain with the CPCB National AQI attached.
--
-- The sub-index maths and the pollutant-specific averaging windows are computed
-- in Python (vayu.aqi) rather than SQL and registered here as naqi_input. That
-- split is deliberate: the breakpoint tables are regulatory domain logic that
-- has to be unit-tested against CPCB's published worked examples, and piecewise
-- interpolation across six bands and six pollutants is far more legible -- and
-- far more testable -- as a function than as a nested CASE expression.
--
-- Columns suffixed _raw are the instantaneous hourly concentrations; the
-- unsuffixed pollutant columns are the CPCB-window rolling averages that the
-- sub-indices are actually computed from.
CREATE OR REPLACE TABLE fct_aqi_hourly AS
SELECT
    city_id,
    CAST(ts AS TIMESTAMP)   AS ts,
    CAST(ts AS DATE)        AS obs_date,
    EXTRACT(hour FROM ts)   AS obs_hour,

    -- CPCB-averaged concentrations feeding the index
    pm2_5, pm10, nitrogen_dioxide, sulphur_dioxide, ozone, carbon_monoxide,

    -- instantaneous concentrations
    pm2_5_raw, pm10_raw, nitrogen_dioxide_raw, sulphur_dioxide_raw,
    ozone_raw, carbon_monoxide_raw,

    -- per-pollutant sub-indices
    sub_pm2_5, sub_pm10, sub_nitrogen_dioxide, sub_sulphur_dioxide,
    sub_ozone, sub_carbon_monoxide,

    aqi,
    aqi_category,
    dominant_pollutant,
    n_pollutants,

    temperature_2m, relative_humidity_2m, dew_point_2m, precipitation,
    surface_pressure, wind_speed_10m, wind_direction_10m, boundary_layer_height
FROM naqi_input;
