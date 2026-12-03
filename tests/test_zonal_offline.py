"""Offline tests for zonal statistics.

`zonal.compute_one` reads rasters, so the arithmetic is tested directly instead:
the mean/p90/area definitions are the part that can be wrong while still looking
plausible, and they are plain numpy once the inputs exist.

The two rules worth pinning are that a statistic is taken over *observed* pixels
only (a masked-out pixel must not drag a mean toward zero) and that a class area
is a pixel count times a pixel area, not a fraction of the district.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from swuhi import config, zonal


class _FakeDS:
    """Stands in for the xarray Dataset `composites.open_one` returns."""

    def __init__(self, **arrays):
        for name, values in arrays.items():
            setattr(self, name, _Series(np.asarray(values, dtype="float32")))


class _Series:
    def __init__(self, values):
        self.values = values


def _composite_dataset(shape=(2, 2), lst=None):
    ndvi = np.full(shape, 0.5, dtype="float32")
    return _FakeDS(
        ndvi=ndvi,
        ndbi=np.full(shape, 0.1, dtype="float32"),
        ndwi=np.full(shape, -0.2, dtype="float32"),
        lst_c=np.full(shape, np.nan if lst is None else lst, dtype="float32"),
        valid=np.ones(shape, dtype="float32"),
        water=np.zeros(shape, dtype="float32"),
        lc=np.full(shape, 2, dtype="uint8"),
    )


def test_summarise_computes_deltas_against_the_earlier_year():
    df = pd.DataFrame(
        [
            {"district_id": "a", "season": "dry", "sensor": "ls", "year": 2020,
             "water_km2": 2.0, "veg_km2": 5.0, "built_km2": 12.0,
             "lst_p90_c": 42.0, "ndvi_mean": 0.42},
            {"district_id": "a", "season": "dry", "sensor": "ls", "year": 2026,
             "water_km2": 1.5, "veg_km2": 4.0, "built_km2": 15.0,
             "lst_p90_c": 44.0, "ndvi_mean": 0.38},
        ]
    )
    out = zonal.summarise(df).set_index("district_id")
    assert out.loc["a", "water_km2_delta"] == pytest.approx(-0.5)
    assert out.loc["a", "veg_km2_delta"] == pytest.approx(-1.0)
    assert out.loc["a", "built_km2_delta"] == pytest.approx(3.0)
    assert out.loc["a", "lst_c_delta"] == pytest.approx(2.0)
    assert out.loc["a", "ndvi_delta"] == pytest.approx(-0.04)


def test_summarise_keeps_only_districts_present_in_both_years():
    """A district added in 2026 has no delta and must not appear as 2026 - 0."""
    df = pd.DataFrame(
        [
            {"district_id": "a", "season": "dry", "sensor": "ls", "year": 2020,
             "water_km2": 2.0, "veg_km2": 5.0, "built_km2": 12.0,
             "lst_p90_c": 42.0, "ndvi_mean": 0.42},
            {"district_id": "b", "season": "dry", "sensor": "ls", "year": 2026,
             "water_km2": 1.0, "veg_km2": 1.0, "built_km2": 1.0,
             "lst_p90_c": 40.0, "ndvi_mean": 0.2},
        ]
    )
    out = zonal.summarise(df)
    assert "b" not in set(out["district_id"])


def test_summarise_on_an_empty_frame_returns_it_unchanged():
    empty = pd.DataFrame()
    assert zonal.summarise(empty) is empty


def test_class_map_is_water_veg_built():
    assert zonal.CLASSES == {1: "water", 2: "veg", 3: "built"}


def test_compute_one_returns_empty_when_the_composite_is_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "COMPOSITES", tmp_path)
    out = zonal.compute_one("s2", "dry", 1999)
    assert isinstance(out, pd.DataFrame)
    assert out.empty


def test_compute_one_averages_only_observed_pixels(monkeypatch, tmp_path):
    """A masked-out pixel must not drag a district mean toward zero.

    This drives `compute_one` itself rather than restating the arithmetic, so a
    future change to the mask or the nan handling fails here.
    """
    from rasterio.transform import Affine

    class _Src:
        transform = Affine(20.0, 0.0, 0.0, 0.0, -20.0, 0.0)
        width = 2
        height = 2

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    ndvi = np.array([[0.5, 0.0], [0.3, 0.0]], dtype="float32")
    valid = np.array([[1.0, 0.0], [1.0, 0.0]], dtype="float32")
    ds = _FakeDS(
        ndvi=ndvi,
        ndbi=np.zeros((2, 2), dtype="float32"),
        ndwi=np.zeros((2, 2), dtype="float32"),
        lst_c=np.full((2, 2), np.nan, dtype="float32"),
        valid=valid,
        water=np.zeros((2, 2), dtype="float32"),
        lc=np.full((2, 2), 2, dtype="uint8"),
    )

    monkeypatch.setattr(config, "COMPOSITES", tmp_path)
    (tmp_path / "s2_dry_2020.tif").write_bytes(b"x")
    monkeypatch.setattr(zonal.rasterio, "open", lambda path: _Src())
    monkeypatch.setattr(zonal.composites, "open_one", lambda s, se, y: ds)
    # One district covering the whole 2x2 grid.
    monkeypatch.setattr(
        zonal,
        "district_raster",
        lambda shape, transform: (np.ones((2, 2), dtype="uint8"), ["only"]),
    )

    row = zonal.compute_one("s2", "dry", 2020).iloc[0]
    # Observed pixels are 0.5 and 0.3 -> 0.4. The naive mean over all pixels
    # would have been 0.2 and looked just as plausible.
    assert row["ndvi_mean"] == pytest.approx(0.4)
    assert row["valid_frac"] == pytest.approx(0.5)
    # An all-NaN band is NaN, not 0.0.
    assert np.isnan(row["lst_mean_c"])


def test_compute_one_areas_are_pixel_counts_times_pixel_area(monkeypatch, tmp_path):
    """20 m pixels are 0.0004 km^2; a wrong power of ten inflates every area."""
    from rasterio.transform import Affine

    class _Src:
        transform = Affine(20.0, 0.0, 0.0, 0.0, -20.0, 0.0)
        width = 2
        height = 2

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    ds = _FakeDS(
        ndvi=np.full((2, 2), 0.5, dtype="float32"),
        ndbi=np.zeros((2, 2), dtype="float32"),
        ndwi=np.zeros((2, 2), dtype="float32"),
        lst_c=np.full((2, 2), np.nan, dtype="float32"),
        valid=np.ones((2, 2), dtype="float32"),
        # Two of four pixels are water.
        water=np.array([[1, 1], [0, 0]], dtype="float32"),
        lc=np.array([[1, 1], [2, 2]], dtype="uint8"),
    )

    monkeypatch.setattr(config, "COMPOSITES", tmp_path)
    (tmp_path / "s2_dry_2020.tif").write_bytes(b"x")
    monkeypatch.setattr(zonal.rasterio, "open", lambda path: _Src())
    monkeypatch.setattr(zonal.composites, "open_one", lambda s, se, y: ds)
    monkeypatch.setattr(
        zonal,
        "district_raster",
        lambda shape, transform: (np.ones((2, 2), dtype="uint8"), ["only"]),
    )

    row = zonal.compute_one("s2", "dry", 2020).iloc[0]
    assert row["water_km2"] == pytest.approx(2 * 0.0004)
    assert row["veg_km2"] == pytest.approx(2 * 0.0004)
    assert row["area_km2"] == pytest.approx(4 * 0.0004)


def test_compute_one_shape_mismatch_raises(monkeypatch, tmp_path):
    """A district raster that does not match the composite grid must fail loudly."""

    class _Src:
        transform = None
        width = 3
        height = 3

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(config, "COMPOSITES", tmp_path)
    (tmp_path / "s2_dry_2020.tif").write_bytes(b"x")
    monkeypatch.setattr(zonal.rasterio, "open", lambda path: _Src())
    monkeypatch.setattr(zonal.composites, "open_one", lambda s, se, y: _composite_dataset((2, 2)))
    monkeypatch.setattr(
        zonal, "district_raster", lambda shape, transform: (np.zeros((4, 4), dtype="uint8"), [])
    )
    with pytest.raises(RuntimeError, match="shape"):
        zonal.compute_one("s2", "dry", 2020)
