-- fct_aqi_daily: the reporting grain -- one CPCB-style daily bulletin per city.
--
-- CPCB publishes at 16:00 IST, and the averaging rule differs by pollutant:
--   * PM2.5, PM10, NO2, SO2 -> the 24-hour average ending at the bulletin hour
--   * O3, CO                -> the MAXIMUM 8-hour average observed during the day
-- Taking the 16:00 reading for all six would understate the O3 sub-index by ~7
-- index points on average in Delhi, so the two rules are applied separately here
-- and the overall index is recomposed from the resulting daily sub-indices.
--
-- The >=3 pollutant rule (with PM2.5 or PM10 mandatory) is re-applied at this
-- grain rather than inherited from the hourly fact, because the set of available
-- pollutants can differ once the O3/CO daily-max rule is used.
CREATE OR REPLACE TABLE fct_aqi_daily AS
WITH sub_daily AS (
    SELECT
        city_id,
        obs_date,
        -- 24-hour-average pollutants: read at the 16:00 bulletin hour
        MAX(CASE WHEN obs_hour = 16 THEN sub_pm2_5 END)            AS d_pm25,
        MAX(CASE WHEN obs_hour = 16 THEN sub_pm10 END)             AS d_pm10,
        MAX(CASE WHEN obs_hour = 16 THEN sub_nitrogen_dioxide END) AS d_no2,
        MAX(CASE WHEN obs_hour = 16 THEN sub_sulphur_dioxide END)  AS d_so2,
        -- 8-hour-average pollutants: daily maximum
        MAX(sub_ozone)           AS d_o3,
        MAX(sub_carbon_monoxide) AS d_co,
        COUNT(*)                 AS hours_observed
    FROM fct_aqi_hourly
    GROUP BY 1, 2
),
composed AS (
    SELECT
        *,
        (d_pm25 IS NOT NULL)::INT + (d_pm10 IS NOT NULL)::INT
      + (d_no2 IS NOT NULL)::INT  + (d_so2 IS NOT NULL)::INT
      + (d_o3 IS NOT NULL)::INT   + (d_co IS NOT NULL)::INT AS n_pollutants,
        GREATEST(COALESCE(d_pm25, -1), COALESCE(d_pm10, -1), COALESCE(d_no2, -1),
                 COALESCE(d_so2, -1), COALESCE(d_o3, -1),  COALESCE(d_co, -1)) AS aqi_all,
        -- Same index with PM10 withheld. CAMS carries a positive mineral-dust
        -- bias over north-west India in the pre-monsoon months, and PM10 is the
        -- channel it enters through; the difference between these two columns
        -- quantifies how much of a day's index depends on the dust estimate.
        GREATEST(COALESCE(d_pm25, -1), COALESCE(d_no2, -1), COALESCE(d_so2, -1),
                 COALESCE(d_o3, -1),   COALESCE(d_co, -1)) AS aqi_ex_pm10
    FROM sub_daily
),
daily_raw AS (
    SELECT
        city_id,
        obs_date,
        AVG(pm2_5_raw)             AS pm25_avg,
        MAX(pm2_5_raw)             AS pm25_max_hour,
        AVG(pm10_raw)              AS pm10_avg,
        AVG(nitrogen_dioxide_raw)  AS no2_avg,
        AVG(ozone_raw)             AS o3_avg,
        AVG(temperature_2m)        AS temp_avg,
        AVG(wind_speed_10m)        AS wind_avg,
        SUM(precipitation)         AS precip_total,
        AVG(boundary_layer_height) AS blh_avg,
        MIN(boundary_layer_height) AS blh_min,
        AVG(relative_humidity_2m)  AS humidity_avg
    FROM fct_aqi_hourly
    GROUP BY 1, 2
)
SELECT
    d.city_id,
    d.obs_date,
    CASE WHEN c.valid THEN ROUND(c.aqi_all) END      AS aqi,
    CASE WHEN c.valid THEN ROUND(c.aqi_ex_pm10) END  AS aqi_ex_pm10,
    CASE WHEN c.valid THEN c.driver END              AS dominant_pollutant,
    CASE
        WHEN NOT c.valid       THEN NULL
        WHEN c.aqi_all <=  50  THEN 'Good'
        WHEN c.aqi_all <= 100  THEN 'Satisfactory'
        WHEN c.aqi_all <= 200  THEN 'Moderate'
        WHEN c.aqi_all <= 300  THEN 'Poor'
        WHEN c.aqi_all <= 400  THEN 'Very Poor'
        ELSE 'Severe'
    END AS aqi_category,
    ROUND(c.d_pm25) AS sub_pm25,
    ROUND(c.d_pm10) AS sub_pm10,
    ROUND(c.d_o3)   AS sub_o3,
    ROUND(c.d_no2)  AS sub_no2,
    c.n_pollutants,
    d.pm25_avg,
    d.pm25_max_hour,
    d.pm10_avg,
    d.no2_avg,
    d.o3_avg,
    -- Coarse-fraction ratio. Urban Indian PM10:PM2.5 sits near 1.8-3.0; a ratio
    -- above 3.5 marks a day whose index is dominated by wind-blown dust.
    ROUND(d.pm10_avg / NULLIF(d.pm25_avg, 0), 2) AS pm10_pm25_ratio,
    (d.pm10_avg / NULLIF(d.pm25_avg, 0)) > 3.5   AS is_dust_dominated,
    d.temp_avg,
    d.wind_avg,
    d.precip_total,
    d.blh_avg,
    d.blh_min,
    d.humidity_avg,
    c.hours_observed,
    d.pm25_avg > 15  AS exceeds_who_pm25,
    d.pm25_avg > 60  AS exceeds_naaqs_pm25,
    d.pm10_avg > 45  AS exceeds_who_pm10,
    d.pm10_avg > 100 AS exceeds_naaqs_pm10,
    c.valid AND c.aqi_all >= 201 AS is_poor_or_worse,
    c.valid AND c.aqi_all >= 401 AS is_severe
FROM daily_raw d
JOIN (
    SELECT
        *,
        (n_pollutants >= 3 AND (d_pm25 IS NOT NULL OR d_pm10 IS NOT NULL)) AS valid,
        CASE GREATEST(COALESCE(d_pm25, -1), COALESCE(d_pm10, -1), COALESCE(d_no2, -1),
                      COALESCE(d_so2, -1), COALESCE(d_o3, -1), COALESCE(d_co, -1))
            WHEN d_pm25 THEN 'pm2_5'
            WHEN d_pm10 THEN 'pm10'
            WHEN d_o3   THEN 'ozone'
            WHEN d_no2  THEN 'nitrogen_dioxide'
            WHEN d_so2  THEN 'sulphur_dioxide'
            WHEN d_co   THEN 'carbon_monoxide'
        END AS driver
    FROM composed
) c USING (city_id, obs_date)
WHERE c.hours_observed >= 18;  -- CPCB completeness rule: >=75% of the day
