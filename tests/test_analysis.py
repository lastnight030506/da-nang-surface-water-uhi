"""Tests for the analysis stages that run offline on synthetic rasters.

`composites`, `zonal`, `crosscheck` and `report` hold most of the logic that
turns a composite into a published number, and none of it needs the network.
Building a synthetic composite here also pins the band-order contract that
`zonal` and `maps` rely on.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from swuhi import composites, config, crosscheck, report, zonal


@pytest.fixture
def synthetic_composite(tmp_path, monkeypatch):
    """A 6x6 composite with known classes, written where the pipeline looks.

    Layout, row by row:
      4 px water (mndwi>0.1, low NDVI), 8 px vegetation, 8 px built, rest other.
    """
    monkeypatch.setattr(config, "COMPOSITES", tmp_path)
    monkeypatch.setattr(composites, "COMPOSITES", tmp_path, raising=False)

    shape = (6, 6)
    ndvi = np.full(shape, 0.6, dtype="float32")  # vegetation by default
    ndbi = np.full(shape, -0.2, dtype="float32")
    ndwi = np.full(shape, -0.5, dtype="float32")
    mndwi = np.full(shape, -0.5, dtype="float32")
    lst = np.full(shape, np.nan, dtype="float32")
    valid = np.ones(shape, dtype="float32")
    water = np.zeros(shape, dtype="float32")

    ndvi[0, 0:2] = 0.05  # water pixels: low NDVI, high mNDWI
    mndwi[0, 0:2] = 0.4
    water[0, 0:2] = 1.0
    ndvi[0, 3:5] = 0.1  # bare/built: low NDVI, positive NDBI
    ndbi[0, 3:5] = 0.15
    valid[5, 5] = 0.0  # one nodata pixel
    ndvi[5, 5] = np.nan

    ds = xr.Dataset(
        {
            "ndvi": (("y", "x"), ndvi),
            "ndbi": (("y", "x"), ndbi),
            "ndwi": (("y", "x"), ndwi),
            "mndwi": (("y", "x"), mndwi),
            "lst_c": (("y", "x"), lst),
            "valid": (("y", "x"), valid),
            "water": (("y", "x"), water),
        }
    )
    ds["lc"] = composites.landcover(ds)
    return ds


def test_finalise_orders_bands_per_contract(synthetic_composite):
    out = composites.finalise(synthetic_composite)
    assert list(out.data_vars) == composites.BANDS


def test_finalise_nans_continuous_bands_but_keeps_valid_flag(synthetic_composite):
    """A reviewer must be able to tell "no observation" from "valid, zero"."""
    out = composites.finalise(synthetic_composite)
    assert np.isnan(out.ndvi.values[5, 5])
    assert out.valid.values[5, 5] == 0.0
    assert out.water.values[5, 5] == 0.0  # stays 0, not NaN


def test_landcover_assigns_known_pixels(synthetic_composite):
    lc = synthetic_composite.lc.values
    assert lc[0, 0] == 1  # water
    assert lc[0, 3] == 3  # built / bare
    assert lc[3, 3] == 2  # vegetation
    assert lc[5, 5] == 0  # nodata


# --------------------------------------------------------------------------
# Zonal statistics on a synthetic grid
# --------------------------------------------------------------------------
def test_zonal_areas_follow_pixel_count(synthetic_composite, tmp_path, monkeypatch):
    """Water area must equal count x pixel area, not a rescaled approximation."""
    monkeypatch.setattr(
        zonal, "district_raster", lambda shape, transform: (np.ones(shape, dtype="uint8"), ["all"])
    )
    monkeypatch.setattr(zonal.composites, "open_one", lambda *a, **k: synthetic_composite)

    raster = tmp_path / "s2_dry_2020.tif"
    # zonal only needs the transform and shape from this handle.
    import rasterio
    from rasterio.transform import from_origin

    profile = {
        "driver": "GTiff",
        "height": 6,
        "width": 6,
        "count": 1,
        "dtype": "float32",
        "crs": config.AOI_CRS,
        "transform": from_origin(0, 120, 20, 20),
    }
    with rasterio.open(raster, "w", **profile) as dst:
        dst.write(np.zeros((1, 6, 6), dtype="float32"))

    monkeypatch.setattr(composites, "path", lambda *a, **k: raster)
    monkeypatch.setattr(zonal.composites, "path", lambda *a, **k: raster, raising=False)

    df = zonal.compute_one("s2", "dry", 2020)
    assert len(df) == 1

    pixel_km2 = config.RESOLUTION**2 / 1e6
    assert df.water_km2.iloc[0] == pytest.approx(2 * pixel_km2)
    assert df.built_km2.iloc[0] == pytest.approx(2 * pixel_km2)
    assert df.valid_frac.iloc[0] == pytest.approx(35 / 36)
    # Sentinel-2 has no LST: the column must be NaN, not zero.
    assert np.isnan(df.lst_mean_c.iloc[0])


def test_zonal_returns_empty_when_composite_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(composites, "path", lambda *a, **k: tmp_path / "absent.tif")
    monkeypatch.setattr(
        zonal.composites, "path", lambda *a, **k: tmp_path / "absent.tif", raising=False
    )
    assert zonal.compute_one("s2", "dry", 2020).empty


# --------------------------------------------------------------------------
# Cross-sensor agreement
# --------------------------------------------------------------------------
def test_crosscheck_computes_iou_on_identical_masks(tmp_path, monkeypatch):
    import rasterio
    from rasterio.transform import from_origin

    monkeypatch.setattr(config, "COMPOSITES", tmp_path)
    monkeypatch.setattr(composites, "path", lambda s, *a: tmp_path / f"{s}.tif")

    data = np.zeros((8, 6, 6), dtype="float32")
    data[composites.BANDS.index("valid")] = 1.0
    data[composites.BANDS.index("water")][0, 0:3] = 1.0

    for sensor in ("s2", "ls"):
        profile = {
            "driver": "GTiff",
            "height": 6,
            "width": 6,
            "count": 8,
            "dtype": "float32",
            "crs": config.AOI_CRS,
            "transform": from_origin(0, 120, 20, 20),
        }
        with rasterio.open(tmp_path / f"{sensor}.tif", "w", **profile) as dst:
            dst.write(data)

    result = crosscheck.compare("dry", 2020)
    assert result is not None
    assert result["iou"] == pytest.approx(1.0)
    assert result["agree_pct"] == pytest.approx(100.0)


def test_crosscheck_returns_none_without_both_sensors(tmp_path, monkeypatch):
    monkeypatch.setattr(composites, "path", lambda s, *a: tmp_path / f"{s}.tif")
    assert crosscheck.compare("dry", 2020) is None


# --------------------------------------------------------------------------
# Report rendering
# --------------------------------------------------------------------------
def test_fmt_table_renders_missing_values_as_dash():
    df = pd.DataFrame({"a": [1.234, np.nan], "b": ["x", "y"]})
    out = report._fmt_table(df)
    assert "| a | b |" in out
    assert "1.23" in out
    assert "—" in out


def test_replace_only_touches_the_marked_block():
    template = "intro\n<!-- MAPS:START -->\nold\n<!-- MAPS:END -->\noutro"
    out = report._replace(template, report.MAPS_START, report.MAPS_END, "new")
    assert out == "intro\n<!-- MAPS:START -->\nnew\n<!-- MAPS:END -->\noutro"


def test_lst_change_block_reports_the_sign_of_the_change():
    df = pd.DataFrame(
        [
            {"district_id": "a", "season": "dry", "year": 2020, "sensor": "ls", "lst_p90_c": 40.0},
            {"district_id": "a", "season": "dry", "year": 2026, "sensor": "ls", "lst_p90_c": 43.0},
            {"district_id": "b", "season": "dry", "year": 2020, "sensor": "ls", "lst_p90_c": 42.0},
            {"district_id": "b", "season": "dry", "year": 2026, "sensor": "ls", "lst_p90_c": 41.0},
        ]
    )
    block = report.lst_change_block(df, {"a": "Alpha", "b": "Beta"})
    assert block is not None
    assert "+3.0" in block or "3.0" in block
    # Sorted descending: the warming district must come first.
    assert block.index("Alpha") < block.index("Beta")


def test_lst_change_block_returns_none_without_landsat(monkeypatch):
    monkeypatch.setattr(report.config, "YEARS", (2020, 2026))
    df = pd.DataFrame(
        [{"district_id": "a", "season": "dry", "year": 2020, "sensor": "s2", "lst_p90_c": np.nan}]
    )
    assert report.lst_change_block(df, {}) is None
