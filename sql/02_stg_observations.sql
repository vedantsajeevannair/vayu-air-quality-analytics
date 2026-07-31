-- stg_observations: hourly pollutant + weather grain, one row per city-hour.
--
-- Reads the immutable raw Parquet through the raw_air_quality / raw_weather
-- views the loader creates, so a rebuild never depends on a previous run's
-- state. The air-quality and weather feeds come from different models (CAMS vs
-- ERA5) and can disagree on coverage at the tail, so this is a FULL OUTER JOIN:
-- a missing weather hour must not silently delete a pollutant observation.
CREATE OR REPLACE TABLE stg_observations AS
WITH aq AS (
    SELECT
        city_id,
        CAST(ts AS TIMESTAMP) AS ts,
        pm2_5,
        pm10,
        nitrogen_dioxide,
        sulphur_dioxide,
        ozone,
        -- CAMS reports CO in ug/m3; CPCB's CO breakpoints are in mg/m3.
        carbon_monoxide / 1000.0 AS carbon_monoxide
    FROM raw_air_quality
),
wx AS (
    SELECT
        city_id,
        CAST(ts AS TIMESTAMP) AS ts,
        temperature_2m,
        relative_humidity_2m,
        dew_point_2m,
        precipitation,
        surface_pressure,
        wind_speed_10m,
        wind_direction_10m,
        boundary_layer_height
    FROM raw_weather
)
SELECT
    COALESCE(aq.city_id, wx.city_id) AS city_id,
    COALESCE(aq.ts, wx.ts)           AS ts,
    CAST(COALESCE(aq.ts, wx.ts) AS DATE) AS obs_date,
    EXTRACT(hour FROM COALESCE(aq.ts, wx.ts)) AS obs_hour,
    aq.pm2_5,
    aq.pm10,
    aq.nitrogen_dioxide,
    aq.sulphur_dioxide,
    aq.ozone,
    aq.carbon_monoxide,
    wx.temperature_2m,
    wx.relative_humidity_2m,
    wx.dew_point_2m,
    wx.precipitation,
    wx.surface_pressure,
    wx.wind_speed_10m,
    wx.wind_direction_10m,
    wx.boundary_layer_height
FROM aq
FULL OUTER JOIN wx USING (city_id, ts);
