"""Project constants: AOI, seasons, paths, band definitions.

Everything that a reader might want to re-point at a different city lives here.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
RAW = DATA / "raw"
COMPOSITES = DATA / "composites"
VECTORS = DATA / "vectors"
STATS = DATA / "stats"
MAPS = ROOT / "maps"

for _p in (RAW, COMPOSITES, VECTORS, STATS, MAPS):
    try:
        _p.mkdir(parents=True, exist_ok=True)
    except PermissionError as _exc:
        # Almost always a container running as a uid that does not own a
        # bind-mounted data/ or maps/. A bare traceback at import time gives no
        # hint what to do, and this is the first thing a new user hits.
        raise PermissionError(
            f"cannot create output directory {_p}. If you are running in Docker "
            'with a bind mount, pass --user "$(id -u):$(id -g)" (docker compose '
            "does this for you via the `user:` key)."
        ) from _exc

# --------------------------------------------------------------------------
# Area of interest
# --------------------------------------------------------------------------
# Da Nang administrative area (2020 vintage) plus a ~5 km margin so district
# polygons that straddle the coast or the Quang Nam border stay fully inside.
AOI_BBOX = (107.68, 15.85, 108.36, 16.32)  # (west, south, east, north), EPSG:4326
# The analysis grid is derived from the district polygons themselves
# (boundaries.bbox_4326); AOI_BBOX is only a sanity bound.
AOI_CRS = "EPSG:32648"  # UTM 48N — metres, right for Da Nang
RESOLUTION = 20.0  # metres; Sentinel-2 20 m bands drive the analysis grid
TARGET_CRS_LATLON = "EPSG:4326"

# --------------------------------------------------------------------------
# Time windows
# --------------------------------------------------------------------------
YEARS = (2020, 2026)

# Da Nang climate: dry season Feb–Apr (little rain, maximum urban heating),
# wet season Sep–Nov (peak discharge of the Vu Gia – Thu Bon system).
SEASONS = {
    "dry": ((2, 1), (4, 30)),
    "wet": ((9, 1), (11, 15)),
}

# Scene-level cloud cover is a weak filter here: partial cloud over a 100 km
# AOI still leaves usable pixels, and too tight a filter starves the wet season
# (9 S2 scenes at <20% vs 65 at <80%). The real control is how many overpass
# *days* are kept — see stac.search.
MAX_CLOUD_PCT = 60
MAX_DAYS = 10  # overpass days per composite
# Landsat has no tile-splitting problem (one WRS-2 path/row covers the AOI),
# so a lower cloud cut is affordable and avoids resampling artefacts.
LS_MAX_CLOUD_PCT = 40
LS_MAX_DAYS = 8

S2_COLLECTION = "sentinel-2-l2a"
LS_COLLECTION = "landsat-c2-l2"
STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"

# --------------------------------------------------------------------------
# Band sets (asset keys as published by Planetary Computer)
# --------------------------------------------------------------------------
S2_BANDS = ["B03", "B04", "B08", "B11", "SCL"]  # green, red, nir, swir1, scene class
LS_BANDS = ["green", "red", "nir08", "swir16", "lwir11", "qa_pixel"]

# --------------------------------------------------------------------------
# Thresholds — documented, not magic
# --------------------------------------------------------------------------
# SCL classes kept as clear-sky land/ocean; 3=shadow, 8/9/10=clouds, 1=saturated.
S2_CLEAR_SCL = (2, 4, 5, 6, 7, 11)

# Water index. McFeeters NDWI (green/NIR) fails on this coast: Da Nang's
# turbid river plume and resuspended coastal water carry enough NIR that
# NDWI stays below zero over open sea. Measured on the wet-2026 composite,
# NDWI gave Landsat 164 km2 of water where mNDWI gave 350 km2.
# mNDWI (green/SWIR, Xu 2006) is sediment-tolerant and the two sensors agree on
# it over open sea (+0.47 vs +0.42) and in the Han river corridor.
WATER_INDEX = "mndwi"
WATER_MNDWI_THRESHOLD = 0.10
WATER_NDVI_MAX = 0.30  # exclude vegetated (floating / riparian) surfaces
BUILT_NDBI_THRESHOLD = 0.0  # bare soil also crosses 0; see README caveat
VEG_NDVI_THRESHOLD = 0.4

# Landsat Collection 2 Level-2 surface temperature is DN * 0.00341802 + 149 (K).
# Read from the STAC item at runtime; this is the fallback.
LS_ST_SCALE = 0.00341802
LS_ST_OFFSET = 149.0
KELVIN = 273.15

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
# Credentials never live in source. Set SWUHI_DB_URL to override the whole
# DSN, or the individual SWUHI_DB_* parts. The default below matches the
# throwaway container in the README and is not a secret.
DB_URL = os.environ.get(
    "SWUHI_DB_URL",
    "postgresql+psycopg://{user}:{password}@{host}:{port}/{name}".format(
        user=os.environ.get("SWUHI_DB_USER", "postgres"),
        password=os.environ.get("SWUHI_DB_PASSWORD", "swuhi"),
        host=os.environ.get("SWUHI_DB_HOST", "127.0.0.1"),
        port=os.environ.get("SWUHI_DB_PORT", "55432"),
        name=os.environ.get("SWUHI_DB_NAME", "swuhi"),
    ),
)

# --------------------------------------------------------------------------
# Runtime
# --------------------------------------------------------------------------
# Bump this whenever a threshold, grid or method changes. It is written into
# every composite's metadata so an old raster can be traced to the code that
# made it.
METHOD_VERSION = "1.0.0"

# Retries for network reads. Planetary Computer occasionally returns 5xx or a
# stale SAS token; a transient failure should not abort a 4-minute composite.
NETWORK_RETRIES = 3
NETWORK_BACKOFF_S = 2.0
