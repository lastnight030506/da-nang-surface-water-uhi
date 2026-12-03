# Pipeline contract

Every stage reads and writes only these paths. Changing a filename or a field
name means changing this file first.

## Vectors — `data/vectors/`

| file | CRS | contents |
|---|---|---|
| `districts.geojson` | EPSG:4326 | one `MultiPolygon` feature per district |
| `aoi.geojson` | EPSG:4326 | single feature, union of all districts |
| `districts.parquet` | EPSG:4326 (GeoParquet 1.1) | the same features, geometry as WKB |

`districts.geojson` properties (all strings except `area_km2`):

| key | meaning |
|---|---|
| `district_id` | slug, e.g. `hai_chau` |
| `name` | source `shapeName`, e.g. `Hai Chau` |
| `parent` | ADM1 name, `Đà Nẵng` |
| `area_km2` | polygon area in EPSG:32648, km² |

`districts.parquet` carries the same columns with real Arrow types (`district_id`
as a string, `area_km2` as a double) and a `geo` metadata key declaring
`primary_column: geometry`, `encoding: WKB` and an `OGC:CRS84` CRS. It is written
**beside** the GeoJSON, never instead of it: the JSON files are the published
contract and existing consumers keep working. A projected input is reprojected to
EPSG:4326 before writing, rather than being labelled. The writer refuses an empty
layer or one with no CRS.

## Composites — `data/composites/{sensor}_{season}_{year}.tif`

`sensor` ∈ `s2`, `ls`; `season` ∈ `dry`, `wet`; `year` ∈ `2020`, `2026`.
Example: `s2_dry_2020.tif`.

- GeoTIFF, EPSG:32648, 20 m, float32, nodata `nan`, deflate, 256×256 tiles.
- All files share **one identical grid** (same width, height, transform), so any
  two can be differenced pixel for pixel.
- Band order (band i = 1-based). **Read by index or by `composites.BANDS`,
  never by band description** — descriptions are human-facing text and default
  to the long form in `composites.DESCRIPTIONS`.

| # | name | unit / range | producer |
|---|---|---|---|
| 1 | `ndvi` | −1..1 | both |
| 2 | `ndbi` | −1..1 | both |
| 3 | `ndwi` | −1..1 | both (diagnostic; not used for the mask) |
| 4 | `mndwi` | −1..1 | both — water-rule input |
| 5 | `lst_c` | °C | `ls` only, all-NaN in `s2` |
| 6 | `valid` | 0/1 | both — 1 where a clear-sky observation exists |
| 7 | `water` | 0/1 | both — mNDWI > 0.10 & NDVI < 0.30, on the median composite |
| 8 | `lc` | 0..4 | both — 0 nodata, 1 water, 2 veg, 3 built, 4 other |

Per-band long description lives in the band tag `long_name`; the sole source of
truth for thresholds is `swuhi/config.py`.

## Tabular — `data/stats/`

| file | contents |
|---|---|
| `district_stats.csv` | one row per `district_id` × `season` × `year` × `sensor` |
| `change_2020_2026.csv` | per-district deltas, same keys |
| `cross_sensor.csv` | per season × year: S2 vs Landsat water-mask agreement |
| `built_sensitivity.csv` | built-up area across a range of NDBI cuts |
| `within_season_spread.csv` | scene-to-scene spread, the noise floor on any delta |

`district_stats.csv` columns: `district_id, season, year, sensor, ndvi_mean,
ndbi_mean, ndwi_mean, lst_mean_c, lst_p90_c, water_km2, veg_km2, built_km2,
valid_frac, area_km2`.

Each of `district_stats`, `change_2020_2026` and `cross_sensor` is also written
as `<name>.parquet` (zstd) in the same directory, for the same reason as
`districts.parquet`: typed columns without a text parse. The CSVs remain the
contract; the Parquet files are a mirror.

## Database — `swuhi` schema

`sql/schema.sql` defines three tables and three analytical views. The views exist
so a question has one definition instead of one per consumer:

| view | grain | purpose |
|---|---|---|
| `v_lst_delta_dry` | district × sensor | dry-season `lst_p90_c` change, 2025 − 2020, null when a year is missing |
| `v_cross_sensor_agreement` | district × season × year | S2 vs Landsat water area, with `ls_over_s2_ratio` (null, not a divide-by-zero) |
| `v_composite_quality` | composite | valid fraction plus a `good`/`usable`/`thin` band |

The tables carry `CHECK` constraints for the failures that are otherwise silent:
`ST_IsValid` and `NOT ST_IsEmpty` on the geometry, a positive district area,
an index inside `[-1, 1]`, a non-negative class area, `valid_frac` inside
`[0, 1]`, `season`/`sensor` in their vocabularies, and an ordered composite
window. A row that violates one is rejected at load instead of producing a
plausible-looking number later.

## Maps — `maps/`

`maps/lst_dry_2020_vs_2026.png`, `maps/water_s2_2026.png`,
`maps/landcover_2026.png`, `maps/indices_dry_2026.png`,
`maps/interactive.html` (folium), `maps/thumbs/*.png` (overlay tiles).

All map panels are clipped to the district polygons: the composite grid is
padded ~1 km beyond them, and ocean pixels would otherwise dominate every
colour scale and every area total.
