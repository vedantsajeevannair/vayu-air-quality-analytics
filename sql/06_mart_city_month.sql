-- mart_city_month: the headline monthly scorecard per city.
CREATE OR REPLACE TABLE mart_city_month AS
SELECT
    c.city_id,
    c.city_name,
    c.state,
    c.size_band,
    dd.year_month,
    dd.year,
    dd.month,
    dd.season,
    COUNT(*)                                   AS days,
    ROUND(AVG(f.aqi), 1)                       AS avg_aqi,
    ROUND(MAX(f.aqi), 0)                       AS worst_aqi,
    ROUND(AVG(f.pm25_avg), 1)                  AS avg_pm25,
    ROUND(quantile_cont(f.pm25_avg, 0.95), 1)  AS p95_pm25,
    SUM(f.is_poor_or_worse::INT)               AS days_poor_or_worse,
    SUM(f.is_severe::INT)                      AS days_severe,
    SUM(f.exceeds_who_pm25::INT)               AS days_above_who,
    SUM(f.exceeds_naaqs_pm25::INT)             AS days_above_naaqs,
    ROUND(100.0 * SUM(f.exceeds_who_pm25::INT) / COUNT(*), 1) AS pct_days_above_who,
    MODE(f.dominant_pollutant)                 AS usual_dominant_pollutant
FROM fct_aqi_daily f
JOIN dim_city c USING (city_id)
JOIN dim_date dd ON dd.date_key = f.obs_date
GROUP BY ALL
ORDER BY c.city_id, dd.year_month;
