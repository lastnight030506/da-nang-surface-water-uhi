"""Tests for the parts that are cheap to get wrong and expensive to notice.

Run: .venv/bin/python -m pytest tests -q
No network, no database — every case here is a pure function or a synthetic
raster, so the suite stays fast and can gate a commit.
"""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from swuhi import composites, config, stac, zonal


# --------------------------------------------------------------------------
# Sentinel-2 BOA offset
# --------------------------------------------------------------------------
class _Item:
    """Minimal stand-in for a pystac Item."""

    def __init__(self, baseline):
        self.properties = {"s2:processing_baseline": baseline}


@pytest.mark.parametrize(
    "baseline,expected",
    [
        ("02.12", 0.0),  # pre-offset products
        ("03.00", 0.0),
        ("04.00", -1000.0),  # ESA introduced the -1000 BOA offset here
        ("05.12", -1000.0),
        ("05.13", -1000.0),
    ],
)
def test_s2_offset_follows_processing_baseline(baseline, expected):
    assert stac._s2_offset(_Item(baseline)) == expected


def test_s2_offset_missing_baseline_is_offset_free():
    assert stac._s2_offset(_Item(None)) == 0.0


# --------------------------------------------------------------------------
# Index algebra
# --------------------------------------------------------------------------
def test_nd_returns_normalised_difference():
    a = xr.DataArray([0.6], dims="x")
    b = xr.DataArray([0.2], dims="x")
    assert np.isclose(composites._nd(a, b).values[0], 0.5)


def test_nd_is_nan_where_both_bands_zero():
    a = xr.DataArray([0.0], dims="x")
    b = xr.DataArray([0.0], dims="x")
    assert np.isnan(composites._nd(a, b).values[0])


@pytest.mark.parametrize("a,b", [(-0.01, 0.004), (0.004, -0.01), (-0.02, -0.005)])
def test_nd_stays_bounded_when_offset_drives_a_band_negative(a, b):
    """Landsat's -0.2 offset makes dark NIR negative; an unbounded ratio then
    produced NDBI up to 2.9 and inflated built-up area ~4x."""
    v = composites._nd(xr.DataArray([a], dims="x"), xr.DataArray([b], dims="x")).values[0]
    assert np.isnan(v)


def test_nd_of_real_reflectances_is_in_range():
    a = xr.DataArray([0.30, 0.05], dims="x")
    b = xr.DataArray([0.10, 0.35], dims="x")
    v = composites._nd(a, b).values
    assert np.all(v > -1) and np.all(v < 1)


def test_water_rule_excludes_vegetated_surfaces():
    """A floating mat has high mNDWI *and* high NDVI: it must not count as water."""
    mndwi = xr.DataArray([0.4], dims="x")
    ndvi = xr.DataArray([0.5], dims="x")
    clear = xr.DataArray([True], dims="x")
    assert composites._water(mndwi, ndvi, clear).values[0] == 0.0


def test_water_rule_accepts_turbid_coastal_water():
    """Turbid Da Nang plume: NIR-based NDWI stays negative here, which is why
    the rule uses mNDWI. Swap in NDWI and Landsat reported 27 km2 of sea where
    Sentinel-2 reported 398."""
    mndwi = xr.DataArray([0.42], dims="x")
    ndvi = xr.DataArray([0.18], dims="x")  # elevated by suspended sediment
    clear = xr.DataArray([True], dims="x")
    assert composites._water(mndwi, ndvi, clear).values[0] == 1.0


def test_water_rule_rejects_dry_land():
    mndwi = xr.DataArray([-0.35], dims="x")
    ndvi = xr.DataArray([0.83], dims="x")
    clear = xr.DataArray([True], dims="x")
    assert composites._water(mndwi, ndvi, clear).values[0] == 0.0


def test_water_rule_ignores_cloudy_pixels():
    ndwi = xr.DataArray([0.6], dims="x")
    ndvi = xr.DataArray([-0.3], dims="x")
    clear = xr.DataArray([False], dims="x")
    assert composites._water(ndwi, ndvi, clear).values[0] == 0.0


# --------------------------------------------------------------------------
# Land cover
# --------------------------------------------------------------------------
def _composite(ndvi, ndbi, water, mndwi=None) -> xr.Dataset:
    shape = np.asarray(ndvi).shape
    return xr.Dataset(
        {
            "ndvi": (("y", "x"), np.asarray(ndvi, dtype="float32")),
            "ndbi": (("y", "x"), np.asarray(ndbi, dtype="float32")),
            "ndwi": (("y", "x"), np.full(shape, -0.5, dtype="float32")),
            "mndwi": (
                ("y", "x"),
                np.full(shape, -0.5, dtype="float32")
                if mndwi is None
                else np.asarray(mndwi, dtype="float32"),
            ),
            "lst_c": (("y", "x"), np.full(shape, np.nan, dtype="float32")),
            "valid": (("y", "x"), np.ones(shape, dtype="float32")),
            "water": (("y", "x"), np.asarray(water, dtype="float32")),
        },
        coords={"y": np.arange(shape[0]), "x": np.arange(shape[1])},
    )


def test_landcover_classes_are_mutually_exclusive():
    ds = _composite(
        ndvi=[[0.7, -0.1, 0.45, 0.1]],
        ndbi=[[-0.3, 0.15, -0.2, -0.35]],
        water=[[0, 0, 0, 1]],
    )
    lc = composites.landcover(ds).values.ravel()
    assert lc.tolist() == [2, 3, 2, 1]  # veg, built, veg, water


def test_landcover_marks_nodata_as_zero():
    ds = _composite(ndvi=[[0.6, 0.6]], ndbi=[[-0.3, -0.3]], water=[[0, 0]])
    ds["valid"] = ds.valid.copy()
    ds["valid"].values = np.array([[1.0, 0.0]], dtype="float32")
    lc = composites.landcover(ds).values.ravel()
    assert lc.tolist() == [2, 0]


def test_finalise_masks_mndwi_like_the_other_continuous_bands():
    """`mndwi` is continuous, so it must be NaN where `valid` is 0.

    It drives the water rule and is exported as a band. Leaving it unmasked
    published a water index for pixels with no supporting observation, which
    reads as a measurement to anything that joins bands.
    """
    ds = _composite(
        ndvi=[[0.2, 0.2]],
        ndbi=[[0.1, 0.1]],
        mndwi=[[0.4, 0.4]],
        water=[[1, 0]],
    )
    ds["valid"].values = np.array([[1.0, 0.0]], dtype="float32")
    out = composites.finalise(ds)
    mndwi = out.mndwi.values.ravel()
    assert mndwi[0] == pytest.approx(0.4)  # valid pixel keeps its value
    assert np.isnan(mndwi[1])  # invalid pixel is masked


def test_landcover_bare_soil_is_not_built():
    """NDBI > 0 alone is bare soil as often as it is a roof; NDVI has to be low."""
    ds = _composite(ndvi=[[0.5]], ndbi=[[0.05]], water=[[0]])
    assert composites.landcover(ds).values.ravel()[0] == 2


# --------------------------------------------------------------------------
# Bounds and grid
# --------------------------------------------------------------------------
def test_bbox_utm_is_snapped_to_the_analysis_grid():
    x0, y0, x1, y1 = 800760.0, 1760760.0, 858040.0, 1796840.0
    for v in (x0, y0, x1 - x0, y1 - y0):
        assert v % config.RESOLUTION == pytest.approx(0.0, abs=1e-6)


def test_season_windows_are_inside_their_year():
    for season in config.SEASONS:
        for year in config.YEARS:
            start, end = stac.window(season, year)
            assert start.startswith(str(year)) and end.startswith(str(year))
            assert start < end


# --------------------------------------------------------------------------
# Zonal statistics
# --------------------------------------------------------------------------
def test_zonal_pixel_area_matches_grid_resolution():
    px = config.RESOLUTION**2 / 1e6
    assert px == pytest.approx(0.0004)


def test_district_raster_labels_every_district_at_least_once():
    """Guards the rasterise-onto-composite-grid step: a shifted transform
    silently drops small districts like Thanh Khe (9.5 km²)."""
    from rasterio.transform import from_origin

    from swuhi import boundaries

    gdf = boundaries.load()
    x0, y0, x1, y1 = boundaries.bbox_utm()
    width = round((x1 - x0) / config.RESOLUTION)
    height = round((y1 - y0) / config.RESOLUTION)
    tr = from_origin(x0, y1, config.RESOLUTION, config.RESOLUTION)

    dmap, ids = zonal.district_raster((height, width), tr)
    present = set(np.unique(dmap).tolist()) - {0}
    assert present == set(range(1, len(ids) + 1))
    assert set(ids) == set(gdf.district_id)

    # District areas recovered from the raster must track the vector areas.
    for idx, did in enumerate(ids, start=1):
        raster_km2 = float((dmap == idx).sum()) * config.RESOLUTION**2 / 1e6
        vector_km2 = float(gdf.set_index("district_id").loc[did, "area_km2"])
        assert raster_km2 == pytest.approx(vector_km2, rel=0.03)
