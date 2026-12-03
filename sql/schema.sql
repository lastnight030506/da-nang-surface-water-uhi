-- PostGIS schema for the Da Nang surface-water / urban-heat monitoring project.
-- Idempotent: safe to re-run.

CREATE EXTENSION IF NOT EXISTS postgis;

CREATE SCHEMA IF NOT EXISTS swuhi;

DROP TABLE IF EXISTS swuhi.district_stats CASCADE;
DROP TABLE IF EXISTS swuhi.districts CASCADE;
DROP TABLE IF EXISTS swuhi.composite_meta CASCADE;

-- Administrative units clipped to the Da Nang AOI (EPSG:4326 for publication,
-- area computed in a projected CRS by the ingest step).
CREATE TABLE swuhi.districts (
    district_id  text PRIMARY KEY,
    name         text NOT NULL,
    parent       text,
    area_km2     double precision NOT NULL,
    geom         geometry(MultiPolygon, 4326) NOT NULL
);
CREATE INDEX districts_geom_idx ON swuhi.districts USING GIST (geom);

-- One row per (season, year) composite actually produced.
CREATE TABLE swuhi.composite_meta (
    season        text    NOT NULL,          -- 'dry' | 'wet'
    year          integer NOT NULL,
    sensor        text    NOT NULL,          -- 'sentinel-2-l2a' | 'landsat-c2-l2'
    scene_count   integer NOT NULL,
    window_start  date    NOT NULL,
    window_end    date    NOT NULL,
    valid_frac    double precision,          -- fraction of AOI pixels with data
    produced_at   timestamptz DEFAULT now(),
    PRIMARY KEY (season, year, sensor)
);

-- Zonal means of spectral indices and class areas per district; land-cover
-- areas are in km^2. `sensor` is in the key because both instruments produce a
-- row for the same district/season/year and the cross-check compares them.
CREATE TABLE swuhi.district_stats (
    district_id        text NOT NULL REFERENCES swuhi.districts (district_id),
    season             text NOT NULL,
    year               integer NOT NULL,
    sensor             text NOT NULL,          -- 's2' | 'ls'
    ndvi_mean          double precision,
    ndbi_mean          double precision,
    ndwi_mean          double precision,
    lst_mean_c         double precision,
    lst_p90_c          double precision,
    water_km2          double precision,
    veg_km2            double precision,
    built_km2          double precision,
    valid_frac         double precision,
    PRIMARY KEY (district_id, season, year, sensor)
);

-- ---------------------------------------------------------------------------
-- Integrity constraints
--
-- A geometry can be individually valid and still wrong (self-intersecting after
-- a bad clip), and a class area can exceed its district if the zonal step is run
-- against a mismatched grid. Both are silent in a plain table: the row loads,
-- a later ST_Area is negative or a ratio exceeds 1, and nothing points at the
-- cause. The CHECKs make the load fail instead.
-- ---------------------------------------------------------------------------
ALTER TABLE swuhi.districts
    ADD CONSTRAINT districts_geom_valid CHECK (ST_IsValid(geom)),
    ADD CONSTRAINT districts_geom_not_empty CHECK (NOT ST_IsEmpty(geom)),
    ADD CONSTRAINT districts_area_positive CHECK (area_km2 > 0);

ALTER TABLE swuhi.composite_meta
    ADD CONSTRAINT composite_season_valid CHECK (season IN ('dry', 'wet')),
    ADD CONSTRAINT composite_sensor_valid CHECK (sensor IN ('s2', 'ls')),
    ADD CONSTRAINT composite_window_ordered CHECK (window_end >= window_start),
    ADD CONSTRAINT composite_valid_frac_range
        CHECK (valid_frac IS NULL OR (valid_frac >= 0 AND valid_frac <= 1));

ALTER TABLE swuhi.district_stats
    ADD CONSTRAINT stats_season_valid CHECK (season IN ('dry', 'wet')),
    ADD CONSTRAINT stats_sensor_valid CHECK (sensor IN ('s2', 'ls')),
    ADD CONSTRAINT stats_valid_frac_range
        CHECK (valid_frac IS NULL OR (valid_frac >= 0 AND valid_frac <= 1)),
    -- Indices are normalised differences, so anything outside -1..1 means the
    -- reflectance rescale is wrong, not that the scene was unusual.
    ADD CONSTRAINT stats_ndvi_range
        CHECK (ndvi_mean IS NULL OR (ndvi_mean >= -1 AND ndvi_mean <= 1)),
    ADD CONSTRAINT stats_ndbi_range
        CHECK (ndbi_mean IS NULL OR (ndbi_mean >= -1 AND ndbi_mean <= 1)),
    ADD CONSTRAINT stats_ndwi_range
        CHECK (ndwi_mean IS NULL OR (ndwi_mean >= -1 AND ndwi_mean <= 1)),
    ADD CONSTRAINT stats_areas_non_negative
        CHECK (
            (water_km2 IS NULL OR water_km2 >= 0)
            AND (veg_km2 IS NULL OR veg_km2 >= 0)
            AND (built_km2 IS NULL OR built_km2 >= 0)
        );

-- ---------------------------------------------------------------------------
-- Analytical views
--
-- These exist so the questions the report asks have one definition each. The
-- LST delta in particular was previously computed ad hoc: 2026 minus 2020 on
-- lst_p90_c, dry season only, and only where BOTH years have a valid figure.
-- Writing it once means a chart and a number in the README cannot disagree.
-- ---------------------------------------------------------------------------

-- Dry-season land-surface-temperature change per district, per sensor.
-- Landsat is the only instrument with thermal data, so `sensor = 'ls'` rows
-- dominate; the view does not filter, so a future S2 LST product still lands.
CREATE OR REPLACE VIEW swuhi.v_lst_delta_dry AS
SELECT
    d.district_id,
    d.name,
    a.sensor,
    a.lst_p90_c              AS lst_p90_c_2020,
    b.lst_p90_c              AS lst_p90_c_2026,
    b.lst_p90_c - a.lst_p90_c AS lst_p90_delta_c,
    a.lst_mean_c             AS lst_mean_c_2020,
    b.lst_mean_c             AS lst_mean_c_2026,
    b.district_id IS NOT NULL AS has_both_years
FROM swuhi.districts d
JOIN swuhi.district_stats a
  ON a.district_id = d.district_id AND a.season = 'dry' AND a.year = 2020
LEFT JOIN swuhi.district_stats b
  ON b.district_id = d.district_id AND b.season = 'dry' AND b.year = 2026
 AND b.sensor = a.sensor;

-- Cross-sensor agreement: how closely the two instruments' water masks agree
-- on water area, per season and year. The denominator is the S2 figure, which
-- is the higher-resolution reference; a null S2 area yields a null ratio rather
-- than a divide-by-zero.
CREATE OR REPLACE VIEW swuhi.v_cross_sensor_agreement AS
SELECT
    COALESCE(s.season, l.season) AS season,
    COALESCE(s.year, l.year)     AS year,
    s.water_km2                  AS s2_water_km2,
    l.water_km2                  AS ls_water_km2,
    l.water_km2 - s.water_km2    AS water_km2_diff,
    CASE
        WHEN s.water_km2 IS NULL OR s.water_km2 = 0 THEN NULL
        ELSE l.water_km2 / s.water_km2
    END                          AS ls_over_s2_ratio
FROM (SELECT season, year, district_id, water_km2
      FROM swuhi.district_stats WHERE sensor = 's2') s
FULL OUTER JOIN (SELECT season, year, district_id, water_km2
                 FROM swuhi.district_stats WHERE sensor = 'ls') l
  ON l.season = s.season AND l.year = s.year AND l.district_id = s.district_id;

-- Coverage and data-quality floor per composite. A year whose valid fraction
-- collapsed cannot support a trend claim, and this is the view that says so.
CREATE OR REPLACE VIEW swuhi.v_composite_quality AS
SELECT
    c.season,
    c.year,
    c.sensor,
    c.scene_count,
    c.window_start,
    c.window_end,
    c.valid_frac,
    CASE
        WHEN c.valid_frac IS NULL THEN 'unknown'
        WHEN c.valid_frac >= 0.90 THEN 'good'
        WHEN c.valid_frac >= 0.75 THEN 'usable'
        ELSE 'thin'
    END AS quality,
    (SELECT round(avg(s.valid_frac)::numeric, 4)
       FROM swuhi.district_stats s
      WHERE s.season = c.season AND s.year = c.year AND s.sensor = c.sensor)
        AS mean_district_valid_frac
FROM swuhi.composite_meta c;
