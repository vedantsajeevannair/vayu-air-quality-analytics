-- dim_city: one row per monitored city.
-- Source: config/cities.yml, registered by the loader as src_cities.
CREATE OR REPLACE TABLE dim_city AS
SELECT
    city_id,
    city_name,
    state,
    lat,
    lon,
    population_m,
    grap_region,
    CASE
        WHEN population_m >= 10 THEN 'Megacity (10M+)'
        WHEN population_m >= 4  THEN 'Large (4-10M)'
        ELSE 'Mid-size (<4M)'
    END AS size_band
FROM src_cities;
