"""STAC access helpers.

Two traps this module exists to handle correctly:

1. Sentinel-2 L2A reflectance carries a per-item BOA offset of -1000 DN from
   processing baseline 04.00 onward, and Planetary Computer publishes no
   `raster:bands` for those assets — so the offset must be read from
   `properties["s2:processing_baseline"]`. Applying /1e4 alone inflates
   reflectance by +0.1 and turns water (NDWI ~0.6) into land (NDWI ~0.1).
2. Landsat Collection 2 Level-2 surface temperature is `DN * 0.00341802 + 149`
   kelvin, published under `assets["lwir11"]["raster:bands"]`. Landsat-7 items
   have `lwir` instead of `lwir11` and are dropped here.
"""

from __future__ import annotations

import time
from functools import wraps

import numpy as np
import odc.stac
import planetary_computer as pc
import pystac_client
import xarray as xr

from . import boundaries, config, log

log_ = log.get("stac")


def client() -> pystac_client.Client:
    return pystac_client.Client.open(config.STAC_URL)


def retry(times: int | None = None, backoff: float | None = None):
    """Retry a network-bound call on transient failure.

    A composite reads 20-50 remote COGs over several minutes; a single 5xx, a
    dropped TLS connection or an expired SAS token should cost seconds, not the
    whole run. Errors that are clearly our fault (bad query, missing asset) are
    re-raised immediately rather than retried.
    """
    times = times or config.NETWORK_RETRIES
    backoff = backoff if backoff is not None else config.NETWORK_BACKOFF_S

    def decorate(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            last: Exception | None = None
            for attempt in range(1, times + 1):
                try:
                    return fn(*args, **kwargs)
                except (KeyError, ValueError, AttributeError):
                    raise  # programming errors, not transient
                except Exception as exc:
                    last = exc
                    if attempt == times:
                        break
                    wait = backoff * attempt
                    log_.warning(
                        f"{fn.__name__} failed ({type(exc).__name__}), "
                        f"retry {attempt}/{times - 1} in {wait:.0f}s",
                        extra={"stage": "retry"},
                    )
                    time.sleep(wait)
            assert last is not None
            raise last

        return wrapper

    return decorate


def window(season: str, year: int) -> tuple[str, str]:
    (m0, d0), (m1, d1) = config.SEASONS[season]
    return f"{year}-{m0:02d}-{d0:02d}", f"{year}-{m1:02d}-{d1:02d}"


def _usable(collection: str, item) -> bool:
    # Landsat-7 carries `lwir`, not `lwir11`: no usable LST, so skip the scene
    # rather than fall back to a different band.
    if collection == config.LS_COLLECTION:
        return "lwir11" in item.assets
    return True


def _has_crs(item, band: str = "SCL") -> bool:
    """True if the published GeoTIFF actually carries a CRS.

    A handful of reprocessed 2026 granules are georeferenced in STAC but ship
    a GeoTIFF with no transform CRS, which makes the warp raise. Cheaper to
    drop the granule than to guess its CRS — every affected tile is covered by
    a neighbouring granule of the same pass.
    """
    import rasterio

    band = band if band in item.assets else ("red" if "red" in item.assets else "B04")
    try:
        with rasterio.open(pc.sign(item).assets[band].href) as src:
            return src.crs is not None
    except Exception:
        return False


def _drop_broken(items: list, band: str) -> list:
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as pool:
        ok = list(pool.map(lambda i: _has_crs(i, band), items))
    return [i for i, keep in zip(items, ok, strict=True) if keep]


@retry()
def _search_items(collection: str, bbox, when: str, query: dict) -> list:
    return list(
        client()
        .search(
            collections=[collection],
            bbox=list(bbox),
            datetime=when,
            query=query,
            max_items=1000,
        )
        .items()
    )


def search(
    collection: str,
    season: str,
    year: int,
    *,
    max_cloud: int | None = None,
    days: int | None = None,
) -> list:
    """All granules from the clearest overpasses of the season.

    Grouped by calendar day, not by datatake or by granule. Da Nang straddles
    the UTM 48/49 meridian, so a single overpass delivers 3-6 MGRS tiles whose
    footprints each cover part of the AOI; keeping only the lowest-cloud granule
    leaves 65% of the grid empty. Ranking *days* by their clearest scene and
    then keeping every granule of those days is what produces full coverage.
    """
    start, end = window(season, year)
    if collection == config.LS_COLLECTION:
        default_cloud, default_days = config.LS_MAX_CLOUD_PCT, config.LS_MAX_DAYS
        platform = {"platform": {"in": ["landsat-8", "landsat-9"]}}
    else:
        default_cloud, default_days = config.MAX_CLOUD_PCT, config.MAX_DAYS
        platform = {}
    q = {"eo:cloud_cover": {"lt": max_cloud or default_cloud}, **platform}

    items = [
        i
        for i in _search_items(collection, boundaries.bbox_4326(), f"{start}/{end}", q)
        if _usable(collection, i)
    ]

    by_day: dict[str, list] = {}
    for i in items:
        by_day.setdefault(i.datetime.strftime("%Y-%m-%d"), []).append(i)

    ranked = sorted(
        by_day.items(),
        key=lambda kv: min(i.properties.get("eo:cloud_cover", 100.0) for i in kv[1]),
    )
    keep = ranked[: days or default_days]
    selected = [i for _, granule_list in keep for i in granule_list]
    return _drop_broken(selected, "SCL" if collection == config.S2_COLLECTION else "red")


def geobox():
    from odc.geo import CRS
    from odc.geo.geobox import GeoBox

    return GeoBox.from_bbox(
        boundaries.bbox_utm(), CRS(config.AOI_CRS), resolution=config.RESOLUTION
    )


def _signed(items: list) -> list:
    """Sign each item's assets with a fresh SAS token.

    Tokens last about an hour, so signing must happen at read time; a manifest
    that cached signed hrefs would fail on replay.
    """
    return [pc.sign(_normalise(i)) for i in items]


@retry()
def _load(signed_items: list, bands: list[str]) -> xr.Dataset:
    return odc.stac.load(
        signed_items,
        bands=bands,
        geobox=geobox(),
        chunks={"x": 1024, "y": 1024},
        groupby="solar_day",
    )


def _s2_offset(item) -> float:
    """-1000 DN for processing baseline >= 04.00, else 0. Per item, not per date:
    reprocessed scenes from 2019 already carry the offset while bulk 2020
    acquisitions do not."""
    baseline = item.properties.get("s2:processing_baseline")
    try:
        return -1000.0 if float(baseline) >= 4.0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def _normalise(item):
    """Give odc >= 0.5 the asset-level `proj:epsg` it looks for.

    Items reprocessed after mid-2025 carry the CRS only at item level, and as
    STAC 1.1's `proj:code` ("EPSG:32648") rather than the older `proj:epsg`.
    odc reads `proj:epsg` per asset and otherwise raises on a missing CRS.
    Deriving one from the other is lossless for these UTM tiles.
    """
    props = item.properties
    code = props.get("proj:code") or props.get("proj:epsg")
    epsg = int(code.split(":")[1]) if isinstance(code, str) and code.startswith("EPSG:") else code
    if epsg is None:
        return item
    for asset in item.assets.values():
        asset.extra_fields.setdefault("proj:epsg", epsg)
    return item


def load_s2(items: list, bands: list[str] | None = None) -> xr.Dataset:
    """Load Sentinel-2 as surface reflectance, offset-corrected per baseline.

    odc mosaics all granules of one overpass into a single time slice (the AOI
    needs 3-6 MGRS tiles per pass), so the offset cannot be attached per item
    after loading. Items are therefore split by baseline, corrected with one
    scalar each, and concatenated along time.
    """
    bands = bands or config.S2_BANDS
    groups: dict[float, list] = {}
    for i in items:
        groups.setdefault(_s2_offset(i), []).append(i)

    parts = []
    for offset, group in groups.items():
        ds = _load(_signed(group), bands=bands)
        refl = {}
        for b in bands:
            if b == "SCL":
                refl[b] = ds[b]
                continue
            dn = ds[b].astype("float32")
            refl[b] = ((dn + offset) * 1e-4).where(dn > 0)
            refl[b].attrs["units"] = "surface_reflectance"
        parts.append(xr.Dataset(refl))

    out = xr.concat(parts, dim="time") if len(parts) > 1 else parts[0]
    out = out.sortby("time")
    out.attrs["crs"] = config.AOI_CRS
    out.attrs["offsets"] = ",".join(str(o) for o in groups)
    return out


def load_landsat(items: list, bands: list[str] | None = None) -> xr.Dataset:
    bands = bands or config.LS_BANDS
    ds = _load(_signed(items), bands=bands)
    # Reflectance scale/offset are published in raster:bands and are NOT applied
    # by the reader; thermal uses its own, much larger, offset.
    scales = {
        "red": 2.75e-05,
        "blue": 2.75e-05,
        "green": 2.75e-05,
        "nir08": 2.75e-05,
        "swir16": 2.75e-05,
        "swir22": 2.75e-05,
    }
    offsets = {
        "red": -0.2,
        "blue": -0.2,
        "green": -0.2,
        "nir08": -0.2,
        "swir16": -0.2,
        "swir22": -0.2,
    }

    out = {}
    for b in bands:
        if b in ("qa_pixel", "lwir11"):
            out[b] = ds[b]
            continue
        dn = ds[b].astype("float32")
        out[b] = (dn * scales[b] + offsets[b]).where(dn > 0)
        out[b].attrs["units"] = "surface_reflectance"

    if "lwir11" in out:
        dn = ds["lwir11"].astype("float32")
        k = dn * config.LS_ST_SCALE + config.LS_ST_OFFSET
        out["lst_k"] = k.where(dn > 0)
        out["lst_k"].attrs["units"] = "kelvin"

    ds_out = xr.Dataset(out)
    ds_out.attrs["crs"] = config.AOI_CRS
    return ds_out


def ls_clear(qa: xr.DataArray) -> xr.DataArray:
    """Landsat Collection 2 QA_PIXEL: keep pixels flagged clear, drop fill and
    the dilated-cloud / cirrus / cloud / shadow bits."""
    q = qa.fillna(0).astype("uint16")
    no_obstruction = (q & 0b11110) == 0  # bits 1-4: dilated, cirrus, cloud, shadow
    return ((q & 0b1000000) != 0) & no_obstruction  # bit 6: clear


def s2_clear(scl: xr.DataArray) -> xr.DataArray:
    return scl.isin(list(config.S2_CLEAR_SCL))


def describe(items: list, collection: str, season: str, year: int) -> dict:
    start, end = window(season, year)
    return {
        "season": season,
        "year": year,
        "sensor": collection,
        "scene_count": len(items),
        "window_start": start,
        "window_end": end,
        "first_scene": min((i.datetime for i in items), default=None),
        "last_scene": max((i.datetime for i in items), default=None),
        "cloud_pct_median": float(
            np.median([i.properties.get("eo:cloud_cover", np.nan) for i in items])
        )
        if items
        else None,
    }
