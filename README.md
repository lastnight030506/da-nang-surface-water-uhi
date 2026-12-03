# Surface water and urban heat in Da Nang, 2020 → 2026

Satellite monitoring of two coupled urban-environment problems in a
fast-growing Vietnamese coastal city: **land surface temperature** (where the
city heats up) and **seasonal surface water** (where water appears and
disappears between the dry and wet monsoon).

| | |
|---|---|
| **Data** | Sentinel-2 L2A + Landsat 8/9 C2 L2, 2020 and 2026, dry and wet season — 8 composites, 46–57 scenes each |
| **Stack** | Python 3.12, `pystac-client`, `odc-stac`, `xarray`/`dask`, `rasterio`, `GeoPandas`, PostGIS, `matplotlib`, `folium` |
| **Engineering** | installable package, typed, ruff+mypy clean, 54 offline tests, Docker, CI, per-composite data lineage with SHA-256 |
| **Headline** | Dry-season land surface temperature rose **0.6–2.4 °C** across the five inland districts while the two coastal, tree-covered districts cooled ~1 °C |

Six measurement traps were found and fixed during the work — a per-scene
Sentinel-2 reflectance offset, MGRS tile splitting, an out-of-range NDBI, a
turbidity-dependent water index, an unstable per-scene vote, and unmasked
ocean. Each is documented below with the number that exposed it.

<!-- MAPS:START -->
![Land surface temperature, dry season](maps/lst_dry_2020_vs_2026.png)

*Land surface temperature, dry season. Left/centre: absolute LST from the Landsat 8/9 median composite. Right: the 2020→2026 difference, which cancels most atmospheric and calibration drift shared by the two years.*

![Surface water in 2026, dry vs wet season, clipped to district polygons](maps/water_s2_2026.png)

*Surface water in 2026, dry vs wet season, clipped to district polygons. Dark blue is water in both seasons, light blue appears only in the wet season, orange is dry-season residual (ponds, irrigated fields) that the wet-season composite no longer sees. The sea inside the polygons dominates the totals; the seasonal difference is the informative part.*

![Land cover and impervious area by district](maps/landcover_2026.png)

*Land cover and impervious area by district. The right panel deliberately shows net area rather than a pixel-wise 'newly built' mask: ~44 km² of pixels gain the class and 38 km² lose it while the city total moves by ~6 km², so a change map would present classification noise as construction.*

![The indices the classes are derived from, so the classification can be checked against its inputs rather than trusted](maps/indices_dry_2026.png)

*The indices the classes are derived from, so the classification can be checked against its inputs rather than trusted. NDWI and mNDWI are shown side by side because that comparison is what motivated the water rule.*
<!-- MAPS:END -->

Quick start: `make install && make up && .venv/bin/swuhi`, or
`docker compose run --rm pipeline`. See [Reproduce](#reproduce) for detail.

## What this measures

Seven administrative districts of Da Nang, 980 km², on a fixed 20 m grid in
UTM zone 48N. Two seasons per year, chosen from the local climate rather than
the calendar year:

| season | window | why |
|---|---|---|
| dry | 1 Feb – 30 Apr | minimum rainfall, maximum urban heating, clearest skies |
| wet | 1 Sep – 15 Nov | peak discharge of the Vu Gia – Thu Bon system |

| year | role |
|---|---|
| 2020 | baseline |
| 2026 | latest complete season pair in the archive |

Every figure is a **median composite**: indices are computed per scene, then the
median across clear scenes is taken. This suppresses residual cloud, transient
flooding visible on a single pass, and the odd hazy scene, in that order of
importance.

## Results

<!-- RESULTS:START -->
**Land surface temperature change, dry season, 2020 → 2026** — Landsat 8/9, 90th percentile per district

The five inland districts warm by 0.6–2.4 °C; the two districts with the most tree cover and sea exposure cool slightly. This is the one result here that is spatially coherent and larger than the noise.

| District | LST p90 2020 °C | LST p90 2026 °C | Δ °C |
|---|---|---|---|
| Lien Chieu | 42.50 | 44.90 | 2.40 |
| Cam Le | 42.40 | 44.70 | 2.30 |
| Hoa Vang | 37.40 | 39.30 | 1.90 |
| Hai Chau | 43.80 | 45.10 | 1.40 |
| Thanh Khe | 43.70 | 44.30 | 0.60 |
| Ngu Hanh Son | 44.60 | 43.60 | -1.00 |
| Son Tra | 42.00 | 40.80 | -1.10 |

**Dry season (Feb–Apr), 2026** — Sentinel-2

| District | Water km² | Vegetation km² | Built / bare km² | NDVI |
|---|---|---|---|---|
| Hoa Vang | 7.73 | 670.70 | 20.20 | 0.71 |
| Ngu Hanh Son | 2.80 | 14.10 | 9.80 | 0.30 |
| Cam Le | 2.03 | 13.50 | 9.40 | 0.33 |
| Hai Chau | 1.97 | 5.70 | 9.10 | 0.23 |
| Lien Chieu | 1.89 | 48.50 | 17.00 | 0.49 |
| Son Tra | 1.72 | 43.60 | 7.80 | 0.58 |
| Thanh Khe | 0.10 | 1.50 | 5.80 | 0.21 |

**Wet season (Sep–Nov), 2026** — Sentinel-2

| District | Water km² | Vegetation km² | Built / bare km² | NDVI |
|---|---|---|---|---|
| Hoa Vang | 6.84 | 663.00 | 22.20 | 0.77 |
| Ngu Hanh Son | 2.11 | 18.00 | 8.90 | 0.34 |
| Cam Le | 2.03 | 15.20 | 9.30 | 0.34 |
| Hai Chau | 1.97 | 6.60 | 8.70 | 0.22 |
| Son Tra | 1.64 | 44.50 | 7.50 | 0.66 |
| Lien Chieu | 1.54 | 52.40 | 15.60 | 0.56 |
| Thanh Khe | 0.08 | 1.80 | 5.60 | 0.21 |

**Change 2020 → 2026** — Sentinel-2, built/bare and vegetation area per district

| District | Season | ΔWater km² | ΔVeg km² | ΔBuilt km² | ΔNDVI |
|---|---|---|---|---|---|
| Hoa Vang | dry | -0.29 | 14.83 | 7.36 | 0.10 |
| Lien Chieu | dry | -0.28 | 4.31 | 0.32 | 0.08 |
| Cam Le | dry | -0.11 | 4.83 | -0.21 | 0.04 |
| Thanh Khe | dry | -0.14 | 0.80 | -0.52 | 0.03 |
| Son Tra | dry | -0.09 | 2.12 | -0.70 | 0.08 |
| Hai Chau | dry | -0.13 | 2.91 | -1.25 | 0.04 |
| Ngu Hanh Son | dry | -0.39 | 8.41 | -4.62 | 0.07 |
| Lien Chieu | wet | 0.04 | 3.89 | 0.10 | 0.05 |
| Thanh Khe | wet | 0.03 | 0.18 | 0.10 | -0.00 |
| Hai Chau | wet | 0.06 | 1.34 | -0.18 | 0.01 |
| Son Tra | wet | 0.09 | 1.65 | -0.29 | 0.04 |
| Cam Le | wet | 0.15 | 3.92 | -0.37 | 0.04 |
| Ngu Hanh Son | wet | -0.28 | 7.47 | -3.32 | 0.09 |
| Hoa Vang | wet | 2.03 | 13.68 | -3.71 | 0.04 |

**Land surface temperature, 2026** — Landsat 8/9

| District | Season | LST mean °C | LST p90 °C |
|---|---|---|---|
| Hai Chau | dry | 41.00 | 45.10 |
| Lien Chieu | dry | 37.60 | 44.90 |
| Cam Le | dry | 41.10 | 44.70 |
| Thanh Khe | dry | 42.00 | 44.30 |
| Ngu Hanh Son | dry | 39.90 | 43.60 |
| Son Tra | dry | 33.20 | 40.80 |
| Hoa Vang | dry | 32.80 | 39.30 |
| Hai Chau | wet | 41.70 | 46.60 |
| Thanh Khe | wet | 43.20 | 46.20 |
| Cam Le | wet | 40.40 | 44.90 |
| Lien Chieu | wet | 35.60 | 43.00 |
| Son Tra | wet | 34.30 | 42.10 |
| Ngu Hanh Son | wet | 38.50 | 41.10 |
| Hoa Vang | wet | 31.00 | 38.80 |

**Cross-sensor check** — the two instruments must agree about where the water is, or the mask is suspect

| Season | Year | S2 water km² | Landsat water km² | IoU | Pixel agreement % |
|---|---|---|---|---|---|
| dry | 2020 | 431.63 | 394.42 | 0.91 | 98.08 |
| dry | 2026 | 452.91 | 429.19 | 0.94 | 98.74 |
| wet | 2020 | 246.38 | 191.06 | 0.72 | 95.79 |
| wet | 2026 | 391.28 | 349.37 | 0.85 | 96.31 |
<!-- RESULTS:END -->

## Indices

| index | formula | reads as |
|---|---|---|
| NDVI | (NIR − Red) / (NIR + Red) | > 0.4 dense vegetation, < 0.2 bare or built |
| NDBI | (SWIR1 − NIR) / (SWIR1 + NIR) | > 0 built-up *or bare soil* — see caveat |
| mNDWI | (Green − SWIR1) / (Green + SWIR1) | > 0.10 open water; turbid-water tolerant |
| NDWI | (Green − NIR) / (Green + NIR) | diagnostic only — unstable on Landsat wet season |
| LST | Landsat TIRS band 10, DN·0.00341802 + 149 K → °C | surface temperature, not air temperature |

Sentinel-2 supplies the vegetation, built and water indices at 20 m. Landsat 8/9
supplies LST (100 m native, resampled to the 20 m grid) and an independent 30 m
water mask. **LST exists only for Landsat composites**; the Sentinel-2 LST band
is deliberately NaN rather than interpolated, so the missing data is visible
rather than invented.

## Six correctness traps this repository handles

These are the mistakes that produce a plausible-looking and wrong result. Each
one is covered by a test or is measured in the outputs.

**1. The Sentinel-2 BOA offset is per scene, not per date.** From processing
baseline 04.00 (2022 onwards, but also on reprocessed 2019 scenes) Sentinel-2 L2A
reflectance is stored as `DN − 1000`. Planetary Computer publishes no
`raster:bands` for those assets, so the offset must be read from
`properties["s2:processing_baseline"]` and applied per item. Dividing by 10000
without it inflates reflectance by +0.1: water reads NDWI ≈ 0.16 instead of
≈ 0.60 and half the river becomes land.

**2. One overpass is not one image.** Da Nang sits on the UTM 48/49 meridian, so
every Sentinel-2 overpass arrives as 3–6 MGRS granules covering different parts
of the AOI. Keeping "the least cloudy scene" leaves **65% of the grid with no
observation** — measured, not assumed. `stac.search` ranks overpass *days* and
keeps every granule of the best days.

**3. A normalised difference must stay in [−1, 1].** Landsat's Collection-2
offset (−0.2) pushes dark pixels slightly negative; a near-zero denominator then
produced NDBI values up to 2.9, inflating built-up area roughly four-fold.
`composites._nd` masks non-positive inputs.

**4. NDWI works on Sentinel-2 but not on Landsat's turbid water.** On the same
wet-2026 scene pair, McFeeters NDWI gives Landsat 164 km² of water and mNDWI
gives 350 km², while Sentinel-2 gives 457 and 449 for the two indices — the
sensors disagreed by 2.8× on NDWI and agree closely on mNDWI. The NIR band that
NDWI relies on is the one most affected by suspended sediment and by the
Collection-2 offset. NDWI is still written to the rasters as a diagnostic; the
mask uses mNDWI.

**5. Classify water on the median, not by a per-scene vote.** A majority vote
counts *how many scenes saw water*, so one miscalibrated scene biases the
result: two of eight Landsat wet-2026 scenes carried a +0.2 offset and the vote
collapsed Landsat water from 350 km² to 109 km². Classifying the median
composite instead raised cross-sensor IoU in that season from 0.10 to 0.75.

**6. Two sensors must be checked against each other.** `data/stats/cross_sensor.csv`
reports pixel agreement and IoU for every season-year. Anything below ~85%
agreement means the mask, not the city, changed.

Smaller ones: the Landsat thermal offset (+149 K) is in `raster:bands` and not in
the GeoTIFF tags, so the reader does not apply it; and some reprocessed 2026
granules advertise a CRS in STAC while shipping a GeoTIFF without one, which
makes the warp raise — `stac._drop_broken` drops those granules.

## Reproduce

The package is installable, so there is no `PYTHONPATH` juggling:

```bash
make install          # venv + requirements + package with dev extras
make up               # PostGIS on :55432
.venv/bin/swuhi       # full pipeline
```

`make check` runs exactly what CI runs: `ruff`, `mypy`, `pytest`. The whole
stack is also containerised:

```bash
docker compose run --rm pipeline                      # full run
docker compose run --rm pipeline --skip-composites    # reuse rasters on disk
```

Roughly 5 minutes per Sentinel-2 composite and 2–6 for Landsat; the time is
network-bound on COG reads, not CPU. `--only s2_dry_2020` builds one composite
and anything already on disk is skipped, so an interrupted run resumes.
`--fail-fast` turns a recorded stage error into a non-zero exit for CI.

### What the engineering layer guarantees

| concern | how it is handled |
|---|---|
| reproducibility | pinned `requirements.txt`, `pyproject.toml`, Dockerfile, compose file; `make install` then `swuhi` |
| provenance | every composite writes `data/lineage/{sensor}_{season}_{year}.json`: exact STAC item IDs, cloud cover, processing baseline, thresholds in force, `METHOD_VERSION`, and a SHA-256 of the raster |
| transient failures | STAC search, SAS signing and COG reads retry with linear backoff; programming errors are re-raised immediately rather than retried |
| observability | structured logging with timestamps and stage names; `LOG_FORMAT=json` for a scheduler, `LOG_LEVEL` to quieten it; runtime warnings eliminated so CI logs stay legible |
| configuration | no credentials in source — `SWUHI_DB_*` / `SWUHI_DB_URL` env vars, documented in `.env.example` |
| database idempotency | `sql/schema.sql` is re-runnable; `db.run()` truncates and reloads, so a second run cannot double-count |
| static analysis | `ruff` (E,F,I,UP,B,SIM,ARG,PTH,RUF) and `mypy` clean across `src` |
| CI | `.github/workflows/ci.yml` in the repo history: ruff, mypy, pytest with a coverage gate, plus a PostGIS smoke job that asserts the schema loads and the committed figures regenerate byte-identically |
| tests | 54 tests, offline, 42% line coverage; index algebra, offset rules, rasteriser, cross-sensor agreement, lineage, retry policy and pipeline control flow |

`METHOD_VERSION` in `config.py` is bumped whenever a threshold or the grid
changes, so an old raster can always be traced to the code that produced it.

Outputs:

```
data/vectors/districts.geojson                districts + AOI
data/composites/{sensor}_{season}_{year}.tif  8-band composites, one shared grid
data/lineage/*.json                          per-composite provenance + hashes
data/stats/district_stats.csv                per-district table
data/stats/change_2020_2026.csv              deltas
data/stats/cross_sensor.csv                  S2 vs Landsat water agreement
data/stats/built_sensitivity.csv             built-up area across NDBI cuts
data/stats/within_season_spread.csv          scene-to-scene spread (noise floor)
data/run_report.json                         last run: stages, timings, errors
maps/*.png, maps/interactive.html            figures
```

PostGIS tables in schema `swuhi`: `districts` (geometry), `composite_meta`,
`district_stats`. Verify with:

```sql
SELECT d.name, s.sensor, s.season, s.water_km2, s.built_km2, s.lst_p90_c
FROM swuhi.district_stats s JOIN swuhi.districts d USING (district_id)
WHERE s.year = 2026 ORDER BY s.sensor, s.season, d.name;
```

## Data sources and attribution

| source | provider | licence |
|---|---|---|
| Sentinel-2 L2A | ESA / Copernicus, via Microsoft Planetary Computer | Copernicus Sentinel Data Terms — free, attribution required |
| Landsat Collection 2 Level-2 | USGS / NASA, via Microsoft Planetary Computer | public domain |
| Administrative boundaries (VNM ADM2, 2020) | geoBoundaries (William & Mary geoLab) | CC BY 3.0 IGO |

Landsat is a joint USGS/NASA programme; the thermal band used for LST is
USGS Collection 2 Level-2 surface temperature, not a custom retrieval.

Access is keyless: assets are cloud-optimised GeoTIFFs read over HTTPS with
short-lived SAS tokens (signed per request, never cached). Nothing is
redistributed here except derived statistics and figures.

## Caveats

- **Built-up area is not resolvable as a change at this resolution.** NDBI is a
  continuous index with no physical threshold, so `built_sensitivity.csv`
  sweeps five cuts. The area moves by tens of km² across that range, and the
  two sensors disagree on the *sign* of the change: in the dry season
  Sentinel-2 puts Hoa Vang at +7.4 km² and Landsat at −2.6 km², and the city
  total moves −6.5 km² on one sensor and +0.4 km² on the other. Treat built-up
  as "impervious or bare", use it for the spatial pattern, and do not quote a
  year-on-year total or a per-district delta. The reason is structural: at
  20 m with a two-month median composite, ~44 km² of pixels gain the class and
  ~38 km² lose it, so the churn is several times the net change.
- **Water totals include the sea.** District polygons reach the coastline, so
  the ocean inside them dominates every water number. The seasonal *difference*
  and the district-by-district breakdown are the meaningful figures.
- **LST is surface temperature at overpass time (~10:30 local), not air
  temperature.** It is a 30 m median over the available dry-season scenes, and
  absolute values drift with atmospheric correction; the year-to-year
  *difference* is the robust quantity. Wet-season Landsat coverage is thin
  (2020: 3 usable scenes), so wet LST is not comparable across years and is
  reported but not interpreted.
- **The dry-season NDVI rise is not resolvable.** The district-mean NDVI goes
  0.342 → 0.407, a delta of +0.065, while the scene-to-scene robust standard
  deviation inside a single season is ±0.058 (`within_season_spread.csv`). That
  is ~1.1σ — consistent with zero given how few overpasses each composite
  averages. It is reported, not interpreted. A third year and more scenes per
  season are what would settle it.
- **District boundaries are the 2020 vintage.** The 2025 national merger
  replaced Da Nang's seven districts with 94 commune-level units across a much
  larger province, so this series stops being district-comparable after that
  reform. Source: geoBoundaries `gbOpen` VNM ADM2, CC BY 3.0 IGO.
- **2026 is a partial-year comparison.** Dry 2026 (Feb–Apr) and wet 2026
  (Sep–Nov) are complete; any calendar-year claim is not.
- **20 m is the analysis grid for all sensors**, so Landsat's 30 m reflectance
  and thermal are resampled up. This keeps the sensors pixel-aligned for the
  cross-check at the cost of Landsat's native sharpness.

## Layout

```
src/swuhi/
  config.py       AOI, seasons, thresholds, band definitions, env-based DB URL
  log.py          structured logging (text or JSON)
  boundaries.py   geoBoundaries download + district/AOI vectors
  stac.py         STAC search, retry, offset-corrected loads, cloud masks
  composites.py   per-season index composites, water rule, land cover
  zonal.py        rasterise districts, per-district statistics
  crosscheck.py   Sentinel-2 vs Landsat water agreement
  sensitivity.py  built-up area across NDBI thresholds
  uncertainty.py  within-season spread (the noise floor)
  lineage.py      per-composite provenance, method snapshot, SHA-256
  db.py           PostGIS schema + load + verify
  parquet.py      GeoParquet vector export + Parquet table mirrors
  maps.py         matplotlib panels, folium map
  report.py       fills this README between markers
  pipeline.py     end-to-end runner (console script: `swuhi`)
tests/
  test_pipeline.py      index algebra, offsets, water rule, land cover, rasteriser
  test_analysis.py      composites, zonal statistics, cross-check, report rendering
  test_operations.py    retry policy, lineage, logging
  test_pipeline_flow.py stage order, failure policy, resumability
  test_db_payloads.py   upsert payloads: sensor normalisation, NaN -> NULL
  test_schema_views.py  live PostGIS: analytical views and CHECK constraints
  test_parquet.py       GeoParquet round-trip, CRS handling, refusals
  test_stac_offline.py  BOA offsets per baseline, proj:code -> proj:epsg, masks
  test_zonal_offline.py per-district means, p90 and pixel-area arithmetic
sql/schema.sql            PostGIS DDL, constraints and analytical views
docs/PIPELINE_CONTRACT.md the raster/table contract every stage obeys
Dockerfile, docker-compose.yml, Makefile, .github/workflows/ci.yml
```
