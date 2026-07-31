-- mart_health_burden: annual population exposure per city.
--
-- Reports exposure, not mortality. Converting PM2.5 into attributable deaths
-- needs a concentration-response function plus local baseline disease rates,
-- which this project does not have -- so the honest output is person-days of
-- exposure above the WHO guideline, which is a defensible descriptive measure.
CREATE OR REPLACE TABLE mart_health_burden AS
WITH annual AS (
    SELECT
        f.city_id,
        dd.year,
        COUNT(*)                        AS days_measured,
        ROUND(AVG(f.pm25_avg), 1)       AS annual_pm25,
        SUM(f.exceeds_who_pm25::INT)    AS days_above_who_24h,
        SUM(f.is_poor_or_worse::INT)    AS days_poor_or_worse,
        SUM(f.is_severe::INT)           AS days_severe
    FROM fct_aqi_daily f
    JOIN dim_date dd ON dd.date_key = f.obs_date
    GROUP BY 1, 2
)
SELECT
    a.city_id,
    c.city_name,
    c.state,
    c.population_m,
    a.year,
    a.days_measured,
    a.annual_pm25,
    -- WHO 2021 annual guideline: 5 ug/m3. India's NAAQS annual limit: 40.
    ROUND(a.annual_pm25 / 5.0, 1)  AS times_who_annual_guideline,
    ROUND(a.annual_pm25 / 40.0, 2) AS times_naaqs_annual_limit,
    a.annual_pm25 > 40             AS breaches_naaqs_annual,
    a.days_above_who_24h,
    a.days_poor_or_worse,
    a.days_severe,
    ROUND(100.0 * a.days_above_who_24h / a.days_measured, 1) AS pct_year_above_who,
    -- Person-days of exposure above the WHO 24h guideline, in millions.
    ROUND(c.population_m * a.days_above_who_24h, 1) AS million_person_days_above_who
FROM annual a
JOIN dim_city c ON c.city_id = a.city_id
ORDER BY a.year DESC, a.annual_pm25 DESC;
