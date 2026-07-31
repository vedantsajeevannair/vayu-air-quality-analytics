-- mart_grap_ncr: how often each NCR city would have triggered a GRAP stage.
--
-- GRAP is the Commission for Air Quality Management's escalating restriction
-- schedule for Delhi-NCR. The operational question this answers is "how many
-- days a year does each stage bind, and when" -- Stage III/IV days are when
-- construction stops and schools go hybrid, so the count is a direct proxy for
-- economic and educational disruption.
CREATE OR REPLACE TABLE mart_grap_ncr AS
SELECT
    c.city_id,
    c.city_name,
    dd.year,
    dd.season,
    CASE
        WHEN f.aqi BETWEEN 201 AND 300 THEN 'Stage I'
        WHEN f.aqi BETWEEN 301 AND 400 THEN 'Stage II'
        WHEN f.aqi BETWEEN 401 AND 450 THEN 'Stage III'
        WHEN f.aqi > 450               THEN 'Stage IV'
        ELSE 'No restriction'
    END AS grap_stage,
    COUNT(*)             AS days,
    ROUND(AVG(f.aqi), 0) AS avg_aqi_in_stage
FROM fct_aqi_daily f
JOIN dim_city c USING (city_id)
JOIN dim_date dd ON dd.date_key = f.obs_date
WHERE c.grap_region
GROUP BY ALL
ORDER BY c.city_id, dd.year, grap_stage;
