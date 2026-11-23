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
