"""Zonal statistics: composite rasters -> per-district table -> PostGIS.

Vectorised rasterisation rather than `rasterstats`. `rasterio.features.rasterize`
gives the district id raster once, and every statistic is then a masked reduce
over numpy — one pass instead of one re-read per polygon, and it keeps the
mean/p90/area definitions explicit instead of hiding them in a dependency.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import rasterio
from rasterio.features import rasterize
from rasterio.transform import Affine

from . import boundaries, composites, config

CLASSES = {1: "water", 2: "veg", 3: "built"}


def district_raster(shape: tuple[int, int], transform: Affine) -> tuple[np.ndarray, list[str]]:
    """Rasterise district polygons onto the composite grid.

    Pixel is assigned to the district covering its centre. Districts are
    disjoint, so `all_touched=False` gives a unique label per pixel.
    """
    gdf = boundaries.load().to_crs(config.AOI_CRS)
    ids = gdf["district_id"].tolist()
    shapes = [
        (geom, i + 1)
        for i, geom in enumerate(gdf.geometry)
        if geom is not None and not geom.is_empty
    ]
    raster = rasterize(
        shapes,
        out_shape=shape,
        transform=transform,
        fill=0,
        all_touched=False,
        dtype="uint8",
    )
    return raster, ids


def compute_one(sensor: str, season: str, year: int) -> pd.DataFrame:
    p = composites.path(sensor, season, year)
    if not p.exists():
        return pd.DataFrame()

    ds = composites.open_one(sensor, season, year)
    with rasterio.open(p) as src:
        transform, shape = src.transform, (src.height, src.width)

    dmap, ids = district_raster(shape, transform)
    if dmap.shape != shape:
        raise RuntimeError(f"district raster shape {dmap.shape} != composite {shape}")

    pixel_km2 = abs(transform.a * transform.e) / 1e6

    ndvi = ds.ndvi.values
    ndbi = ds.ndbi.values
    ndwi = ds.ndwi.values
    lst = ds.lst_c.values
    valid = ds.valid.values == 1
    water = ds.water.values == 1
    lc = ds.lc.values

    rows = []
    for idx, district_id in enumerate(ids, start=1):
        sel = dmap == idx
        if not sel.any():
            continue
        obs = sel & valid

        def band_mean(arr: np.ndarray, observed: np.ndarray = obs) -> float:
            """Mean over observed pixels; NaN when the band is absent.

            Sentinel-2 composites carry an all-NaN LST band by design, so
            nanmean on it warns on every district of every scene. Suppressing
            the warning would hide a real all-NaN band; testing for it first
            keeps the distinction and keeps CI logs readable.

            `observed` is bound as a default so the closure captures this
            district's mask rather than the loop variable.
            """
            if not observed.any():
                return np.nan
            vals = arr[observed]
            vals = vals[np.isfinite(vals)]
            return float(vals.mean()) if vals.size else np.nan

        def band_p90(arr: np.ndarray, observed: np.ndarray = obs) -> float:
            if not observed.any():
                return np.nan
            vals = arr[observed]
            vals = vals[np.isfinite(vals)]
            return float(np.percentile(vals, 90)) if vals.size else np.nan

        row = {
            "district_id": district_id,
            "season": season,
            "year": year,
            "sensor": sensor,
            "ndvi_mean": band_mean(ndvi),
            "ndbi_mean": band_mean(ndbi),
            "ndwi_mean": band_mean(ndwi),
            "lst_mean_c": band_mean(lst),
            "lst_p90_c": band_p90(lst),
            "water_km2": float((water & obs).sum() * pixel_km2),
            "veg_km2": float(((lc == 2) & obs).sum() * pixel_km2),
            "built_km2": float(((lc == 3) & obs).sum() * pixel_km2),
            "valid_frac": float(obs.sum() / sel.sum()),
            "area_km2": float(sel.sum() * pixel_km2),
        }
        rows.append(row)

    return pd.DataFrame(rows)


def build_all(sensors: tuple[str, ...] = ("s2", "ls")) -> pd.DataFrame:
    frames = []
    for sensor in sensors:
        for season in config.SEASONS:
            for year in config.YEARS:
                df = compute_one(sensor, season, year)
                if not df.empty:
                    frames.append(df)
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    out = out.sort_values(["sensor", "season", "year", "district_id"])
    out.to_csv(config.STATS / "district_stats.csv", index=False)
    return out


def summarise(df: pd.DataFrame) -> pd.DataFrame:
    """Change table: 2020 -> 2026 per district, season and sensor."""
    if df.empty:
        return df
    idx = ["district_id", "season", "sensor"]
    a = df[df.year == config.YEARS[0]].set_index(idx)
    b = df[df.year == config.YEARS[1]].set_index(idx)
    common = a.index.intersection(b.index)
    out = pd.DataFrame(index=common)
    out["water_km2_2020"] = a.loc[common, "water_km2"]
    out["water_km2_2026"] = b.loc[common, "water_km2"]
    out["water_km2_delta"] = out.water_km2_2026 - out.water_km2_2020
    out["veg_km2_delta"] = b.loc[common, "veg_km2"] - a.loc[common, "veg_km2"]
    out["built_km2_delta"] = b.loc[common, "built_km2"] - a.loc[common, "built_km2"]
    out["lst_c_delta"] = b.loc[common, "lst_p90_c"] - a.loc[common, "lst_p90_c"]
    out["ndvi_delta"] = b.loc[common, "ndvi_mean"] - a.loc[common, "ndvi_mean"]
    return out.reset_index()


if __name__ == "__main__":
    df = build_all()
    print(df.to_string(index=False))
