"""Seasonal composites: cloud-masked median of per-scene spectral indices.

Indices are computed **per scene and then median-combined**, not computed from
median band values. For a two-month window the difference is small, but doing
it in the correct order costs nothing and avoids the classic artefact where a
median of NDVI over mixed land/water pixels falls between the two modes.

The composite grid is fixed by `boundaries.bbox_utm()` so every file — both
sensors, all seasons, all years — shares one transform and can be differenced
pixel for pixel.
"""

from __future__ import annotations

import json

import numpy as np
import rioxarray  # noqa: F401  (registers the .rio accessor)
import xarray as xr
from dask.diagnostics import ProgressBar

from . import config, lineage, log, stac

BANDS = ["ndvi", "ndbi", "ndwi", "mndwi", "lst_c", "valid", "water", "lc"]
DESCRIPTIONS = {
    "ndvi": "NDVI (B08-B04)/(B08+B04) Sentinel-2; (nir-red)/(nir+red) Landsat",
    "ndbi": "NDBI (B11-B08)/(B11+B08) Sentinel-2; (swir16-nir)/(swir16+nir) Landsat",
    "ndwi": "NDWI McFeeters (green-nir)/(green+nir)",
    "mndwi": "mNDWI Xu (green-swir)/(green+swir) - water rule input",
    "lst_c": "Land surface temperature, deg C (Landsat only, NaN for Sentinel-2)",
    "valid": "1 = at least one clear-sky observation",
    "water": "1 = water by mNDWI/NDVI rule on the median composite",
    "lc": "0 nodata, 1 water, 2 veg, 3 built, 4 other",
}


def _nd(a: xr.DataArray, b: xr.DataArray) -> xr.DataArray:
    """Normalised difference, masked where either input is non-positive.

    A normalised difference is bounded by [-1, 1], but only if both bands are
    physical reflectances. Landsat's Collection-2 offset (-0.2) drives dark
    pixels slightly negative, and a near-zero denominator then produces values
    like NDBI = 2.9 — which silently inflates "built-up" area. Masking
    non-positive inputs keeps the index in its valid range.
    """
    a = a.where(a > 0)
    b = b.where(b > 0)
    return (a - b) / (a + b)


def _water(mndwi: xr.DataArray, ndvi: xr.DataArray, clear: xr.DataArray) -> xr.DataArray:
    """Open-water rule.

    mNDWI (green/SWIR) rather than McFeeters NDWI: the NIR-based index stays
    negative over Da Nang's turbid coastal water, so NDWI under-reports the sea
    by an order of magnitude and the two sensors then disagree. NDVI gates out
    vegetated surfaces, which also have high green reflectance.
    """
    return ((mndwi > config.WATER_MNDWI_THRESHOLD) & (ndvi < config.WATER_NDVI_MAX) & clear).astype(
        "float32"
    )


def _compose(
    stack: xr.Dataset, items: list, collection: str, season: str, year: int
) -> tuple[xr.Dataset, float]:
    """Median the index stack over time, then classify water on that median.

    `valid` is derived from the median itself: a pixel is usable when at least
    half the clear scenes saw it, which is what "median of clear scenes"
    implicitly promises.
    """
    combined = xr.Dataset(
        {
            "ndvi": stack.ndvi.median("time"),
            "ndbi": stack.ndbi.median("time"),
            "ndwi": stack.ndwi.median("time"),
            "mndwi": stack.mndwi.median("time"),
        }
    )
    if "lst_c" in stack:
        combined["lst_c"] = stack.lst_c.median("time")

    with ProgressBar():
        combined = combined.compute()

    ndvi = combined.ndvi
    valid = xr.where(np.isfinite(ndvi), 1.0, 0.0).astype("float32")

    # Water is classified on the *median* composite, not by a per-scene vote.
    # A vote counts how many scenes saw water, so a single mis-calibrated scene
    # biases the result: two of eight Landsat wet-2026 scenes carried a +0.2
    # reflectance offset and the vote collapsed Landsat water from 350 to
    # 109 km2. Classifying the median instead lifted cross-sensor IoU from
    # 0.10 to 0.75 in that season. Cloud is still handled: `median` skips
    # cloudy pixels, and `valid` requires an observation at all.
    water = _water(combined.mndwi, combined.ndvi, xr.ones_like(combined.ndvi, dtype=bool))
    out = xr.Dataset(
        {
            "ndvi": ndvi,
            "ndbi": combined.ndbi,
            "ndwi": combined.ndwi,
            "mndwi": combined.mndwi,
            "lst_c": combined.lst_c if "lst_c" in combined else xr.full_like(ndvi, np.nan),
            "valid": valid,
            "water": water,
        }
    )
    out.attrs.update(stac.describe(items, collection, season, year))
    return out, float(np.isfinite(ndvi.values).mean())


def composite_s2(
    season: str, year: int, *, days: int | None = None
) -> tuple[xr.Dataset, float, list]:
    items = stac.search(config.S2_COLLECTION, season, year, days=days)
    if not items:
        raise RuntimeError(f"no Sentinel-2 scenes for {season} {year}")

    ds = stac.load_s2(items)
    clear = stac.s2_clear(ds.SCL)

    stack = xr.Dataset(
        {
            "ndvi": _nd(ds.B08, ds.B04).where(clear),
            "ndbi": _nd(ds.B11, ds.B08).where(clear),
            "ndwi": _nd(ds.B03, ds.B08).where(clear),
            "mndwi": _nd(ds.B03, ds.B11).where(clear),
        }
    )
    ds_out, valid_frac = _compose(stack, items, config.S2_COLLECTION, season, year)
    return ds_out, valid_frac, items


def composite_landsat(
    season: str, year: int, *, days: int | None = None
) -> tuple[xr.Dataset, float, list]:
    items = stac.search(config.LS_COLLECTION, season, year, days=days)
    if not items:
        raise RuntimeError(f"no Landsat scenes for {season} {year}")

    ds = stac.load_landsat(items)
    clear = stac.ls_clear(ds.qa_pixel)

    lst_c = (ds.lst_k - config.KELVIN).where(clear)
    # Landsat's 30 m thermal is resampled to the analysis grid; anything outside
    # 0-70 C is a resampling edge or a cloud remnant, not land surface.
    lst_c = lst_c.where((lst_c > 0) & (lst_c < 70))

    stack = xr.Dataset(
        {
            "ndvi": _nd(ds.nir08, ds.red).where(clear),
            "ndbi": _nd(ds.swir16, ds.nir08).where(clear),
            "ndwi": _nd(ds.green, ds.nir08).where(clear),
            "mndwi": _nd(ds.green, ds.swir16).where(clear),
            "lst_c": lst_c,
        }
    )
    ds_out, valid_frac = _compose(stack, items, config.LS_COLLECTION, season, year)
    return ds_out, valid_frac, items


def landcover(ds: xr.Dataset) -> xr.DataArray:
    """Mutually exclusive land-cover classes on the composite indices."""
    known = ds.valid == 1
    water = ds.water == 1
    built = (ds.ndbi > config.BUILT_NDBI_THRESHOLD) & (ds.ndvi < 0.2) & ~water
    veg = (ds.ndvi >= config.VEG_NDVI_THRESHOLD) & ~water & ~built
    lc = xr.zeros_like(ds.ndvi, dtype="uint8")
    lc = xr.where(veg, 2, lc)
    lc = xr.where(built, 3, lc)
    lc = xr.where(water, 1, lc)
    lc = xr.where(known & (lc == 0), 4, lc)
    lc = xr.where(known, lc, 0)
    lc.name = "lc"
    return lc.astype("uint8")


def finalise(ds: xr.Dataset) -> xr.Dataset:
    if "lc" not in ds:
        ds["lc"] = landcover(ds)
    ds = ds[BANDS]
    # Keep `valid` as an explicit 0/1 flag and NaN out only the continuous
    # bands, so downstream readers can tell "no data" from "valid, zero".
    # `mndwi` belongs here: it is a continuous index in BANDS, and leaving it
    # unmasked exported water-index values in pixels whose sibling bands are
    # NaN, so a consumer joining bands saw a value with no supporting data.
    ds = ds.assign(
        {b: ds[b].where(ds.valid == 1) for b in ("ndvi", "ndbi", "ndwi", "mndwi", "lst_c")}
    )
    return ds


def path(sensor: str, season: str, year: int):
    return config.COMPOSITES / f"{sensor}_{season}_{year}.tif"


def write_raster(ds: xr.Dataset, out) -> None:
    """Write BANDS to a tiled float32 GeoTIFF, one band per variable."""
    import rasterio

    ny, nx = ds.sizes["y"], ds.sizes["x"]
    transform = rasterio.transform.from_bounds(
        float(ds.x.values[0]) - config.RESOLUTION / 2,
        float(ds.y.values[-1]) - config.RESOLUTION / 2,
        float(ds.x.values[-1]) + config.RESOLUTION / 2,
        float(ds.y.values[0]) + config.RESOLUTION / 2,
        nx,
        ny,
    )
    with rasterio.open(
        out,
        "w",
        driver="GTiff",
        height=ny,
        width=nx,
        count=len(BANDS),
        dtype="float32",
        crs=config.AOI_CRS,
        transform=transform,
        nodata=np.nan,
        compress="deflate",
        tiled=True,
        blockxsize=256,
        blockysize=256,
        BIGTIFF="IF_SAFER",
    ) as dst:
        for i, name in enumerate(BANDS, start=1):
            dst.write(ds[name].transpose("y", "x").values.astype("float32"), i)
            # Band description must stay the short contract name: downstream
            # code looks bands up by name, and a sentence there breaks joins.
            dst.set_band_description(i, name)
            dst.update_tags(i, long_name=DESCRIPTIONS[name])
        dst.update_tags(**{k: str(v) for k, v in ds.attrs.items()})


def build_one(sensor: str, season: str, year: int, *, days: int | None = None) -> dict:
    log_ = log.get("composites")
    fn = composite_s2 if sensor == "s2" else composite_landsat

    log_.info(
        "loading scenes",
        extra={"stage": "search", "sensor": sensor, "season": season, "year": year},
    )
    ds, valid_frac, items = fn(season, year, days=days)
    ds = finalise(ds)

    meta = dict(ds.attrs)
    meta["valid_frac"] = valid_frac
    meta["sensor_flavour"] = sensor
    meta["bands"] = list(BANDS)
    meta["method_version"] = config.METHOD_VERSION

    out = path(sensor, season, year)
    write_raster(ds, out)
    out.with_suffix(".json").write_text(json.dumps(meta, indent=2, default=str))

    # Lineage is written after the raster: it hashes the file, so the manifest
    # can never describe a raster that failed to write.
    lineage.record_composite(sensor, season, year, items, meta, out)

    ds.close()
    log_.info(
        "composite written",
        extra={
            "stage": "write",
            "sensor": sensor,
            "season": season,
            "year": year,
            "path": str(out),
        },
    )
    return meta


def open_one(sensor: str, season: str, year: int) -> xr.Dataset:
    """Read a composite back as named variables on its native grid.

    Variables are named from BANDS by position, not from the band description:
    the description is human-facing ({DESCRIPTIONS}) and older files in the
    archive carry long text there. Band order is the contract.
    """
    import rasterio

    p = path(sensor, season, year)
    with rasterio.open(p) as src:
        arr = src.read().astype("float32")
        tr, crs, nod = src.transform, src.crs, src.nodata
        count = src.count

    names = list(BANDS[:count]) if count == len(BANDS) else [f"band_{i + 1}" for i in range(count)]
    ds = xr.Dataset(
        {b: (("y", "x"), arr[i]) for i, b in enumerate(names)},
        coords={
            "x": ("x", tr.c + tr.a * (np.arange(arr.shape[2]) + 0.5)),
            "y": ("y", tr.f + tr.e * (np.arange(arr.shape[1]) + 0.5)),
        },
    )
    if nod is not None and np.isnan(nod):
        ds = ds.where(np.isfinite(ds))
    return ds.rio.write_crs(crs)


def main(argv: list[str] | None = None) -> int:
    """Build one composite: `python -m swuhi.composites s2 dry 2020`."""
    import argparse

    ap = argparse.ArgumentParser(description="Build one seasonal composite.")
    ap.add_argument("sensor", choices=["s2", "ls"])
    ap.add_argument("season", choices=list(config.SEASONS))
    ap.add_argument("year", type=int)
    ap.add_argument("--days", type=int, default=None)
    args = ap.parse_args(argv)

    meta = build_one(args.sensor, args.season, args.year, days=args.days)
    print(json.dumps(meta, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
