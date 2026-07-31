-- dim_date: calendar spine over the observed period.
--
-- Season boundaries follow the IMD convention rather than meteorological
-- quarters, because India's pollution cycle is driven by the monsoon: the rains
-- scavenge particulates from June to September, and the post-monsoon window
-- (paddy stubble burning + Diwali + falling boundary layer) is when the severe
-- episodes happen.
CREATE OR REPLACE TABLE dim_date AS
WITH bounds AS (
    SELECT MIN(obs_date) AS d0, MAX(obs_date) AS d1 FROM fct_aqi_hourly
),
spine AS (
    SELECT CAST(UNNEST(generate_series(d0, d1, INTERVAL 1 DAY)) AS DATE) AS date_key
    FROM bounds
)
SELECT
    date_key,
    EXTRACT(year    FROM date_key) AS year,
    EXTRACT(month   FROM date_key) AS month,
    EXTRACT(day     FROM date_key) AS day,
    EXTRACT(quarter FROM date_key) AS quarter,
    EXTRACT(dow     FROM date_key) AS day_of_week,
    strftime(date_key, '%b')       AS month_name,
    strftime(date_key, '%Y-%m')    AS year_month,
    EXTRACT(dow FROM date_key) IN (0, 6) AS is_weekend,
    CASE
        WHEN EXTRACT(month FROM date_key) IN (12, 1, 2)     THEN 'Winter'
        WHEN EXTRACT(month FROM date_key) IN (3, 4, 5)      THEN 'Summer'
        WHEN EXTRACT(month FROM date_key) IN (6, 7, 8, 9)   THEN 'Monsoon'
        ELSE 'Post-Monsoon'
    END AS season
FROM spine;
