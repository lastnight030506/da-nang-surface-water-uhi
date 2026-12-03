"""Offline tests for STAC item handling.

Every function here is pure: it takes item-like objects and returns a value. No
network, no Earth Search account, no raster read. That matters because the two
behaviours tested are the ones that produce *plausible but wrong* reflectance:
the per-baseline BOA offset, and the CRS metadata odc needs before it will load
an item at all.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
import xarray as xr

from swuhi import config, stac


def _item(*, baseline=None, crs_code=None, assets=("red",), epsg_legacy=None):
    properties = {}
    if baseline is not None:
        properties["s2:processing_baseline"] = baseline
    if crs_code is not None:
        properties["proj:code"] = crs_code
    if epsg_legacy is not None:
        properties["proj:epsg"] = epsg_legacy
    return SimpleNamespace(
        properties=properties,
        assets={name: SimpleNamespace(extra_fields={}) for name in assets},
    )


# ---------------------------------------------------------------------------
# _s2_offset: the per-baseline BOA offset
# ---------------------------------------------------------------------------
class TestS2Offset:
    def test_baseline_at_or_above_4_carries_minus_1000_dn(self):
        assert stac._s2_offset(_item(baseline="04.00")) == -1000.0
        assert stac._s2_offset(_item(baseline="05.10")) == -1000.0
        assert stac._s2_offset(_item(baseline=4.0)) == -1000.0

    def test_baseline_below_4_has_no_offset(self):
        assert stac._s2_offset(_item(baseline="03.00")) == 0.0
        assert stac._s2_offset(_item(baseline=3.99)) == 0.0

    def test_a_missing_or_unparseable_baseline_is_treated_as_zero_offset(self):
        """Guessing -1000 would subtract 0.1 reflectance from an uncorrected scene."""
        assert stac._s2_offset(_item()) == 0.0
        assert stac._s2_offset(_item(baseline="not-a-number")) == 0.0
        assert stac._s2_offset(_item(baseline=None)) == 0.0


# ---------------------------------------------------------------------------
# _normalise: proj:code -> proj:epsg, which odc needs per asset
# ---------------------------------------------------------------------------
class TestNormalise:
    def test_proj_code_is_propagated_to_every_asset(self):
        item = _item(crs_code="EPSG:32648", assets=("red", "nir", "SCL"))
        stac._normalise(item)
        for asset in item.assets.values():
            assert asset.extra_fields["proj:epsg"] == 32648

    def test_integer_proj_code_is_accepted(self):
        item = _item(crs_code=32648)
        stac._normalise(item)
        assert item.assets["red"].extra_fields["proj:epsg"] == 32648

    def test_legacy_proj_epsg_still_works(self):
        item = _item(epsg_legacy=32649)
        stac._normalise(item)
        assert item.assets["red"].extra_fields["proj:epsg"] == 32649

    def test_proj_code_wins_over_the_legacy_field(self):
        item = _item(crs_code="EPSG:32648", epsg_legacy=1111)
        stac._normalise(item)
        assert item.assets["red"].extra_fields["proj:epsg"] == 32648

    def test_item_without_any_crs_is_returned_unchanged(self):
        item = _item()
        assert stac._normalise(item) is item
        assert "proj:epsg" not in item.assets["red"].extra_fields

    def test_an_existing_asset_epsg_is_not_overwritten(self):
        """setdefault, not assignment: a per-asset value is more specific."""
        item = _item(crs_code="EPSG:32648")
        item.assets["red"].extra_fields["proj:epsg"] = 9999
        stac._normalise(item)
        assert item.assets["red"].extra_fields["proj:epsg"] == 9999


# ---------------------------------------------------------------------------
# Offset grouping: one scalar per baseline group, because odc mosaics granules
# ---------------------------------------------------------------------------
def _fake_load(monkeypatch, dn_by_band=None):
    """Replace odc loading with a synthetic DN dataset so no raster is read."""
    dn = dn_by_band or {"red": 2500.0, "nir": 3500.0}

    def fake_load(signed_items, bands):
        times = [np.datetime64("2020-01-01", "ns")]
        shape = (1, 2, 2)
        data = {}
        for band in bands:
            if band == "SCL":
                data[band] = (("time", "y", "x"), np.full(shape, 4, dtype="int16"))
            else:
                data[band] = (
                    ("time", "y", "x"),
                    np.full(shape, dn.get(band, 0.0), dtype="int16"),
                )
        return xr.Dataset(data, coords={"time": times})

    monkeypatch.setattr(stac, "_load", fake_load)
    monkeypatch.setattr(stac, "_signed", lambda items: items)


def test_load_s2_applies_the_offset_before_the_scale(monkeypatch):
    """(DN + offset) / 10000, not DN/10000 + offset.

    The off-by-a-factor-of-ten mistake here produces plausible reflectance, which
    is why it is pinned rather than trusted.
    """
    _fake_load(monkeypatch)
    items = [_item(baseline="04.00"), _item(baseline="04.00")]
    ds = stac.load_s2(items, bands=["red", "nir", "SCL"])

    # (2500 - 1000) / 10000 = 0.15 for a baseline-4 scene.
    assert ds["red"].values[0, 0, 0] == pytest.approx(0.15)
    assert ds["nir"].values[0, 0, 0] == pytest.approx(0.25)
    assert ds["red"].attrs["units"] == "surface_reflectance"


def test_load_s2_without_offset_keeps_the_plain_scale(monkeypatch):
    _fake_load(monkeypatch)
    ds = stac.load_s2([_item(baseline="03.00")], bands=["red", "nir", "SCL"])
    # 2500 / 10000, no offset.
    assert ds["red"].values[0, 0, 0] == pytest.approx(0.25)


def test_load_s2_splits_items_by_offset_so_a_mixed_batch_is_correct(monkeypatch):
    """A pre- and post-baseline scene cannot share one correction scalar."""
    _fake_load(monkeypatch)
    items = [_item(baseline="03.00"), _item(baseline="04.00"), _item(baseline="04.00")]
    ds = stac.load_s2(items, bands=["red", "nir", "SCL"])

    # Two groups -> two time steps after concat.
    assert ds.sizes["time"] == 2
    recorded = sorted(float(value) for value in ds.attrs["offsets"].split(","))
    assert recorded == [-1000.0, 0.0]
    values = sorted(np.unique(ds["red"].values).tolist())
    assert values == pytest.approx([0.15, 0.25])


def test_load_s2_records_which_offsets_were_applied(monkeypatch):
    _fake_load(monkeypatch)
    ds = stac.load_s2([_item(baseline="04.00")], bands=["red", "nir", "SCL"])
    assert ds.attrs["offsets"] == "-1000.0"
    assert ds.attrs["crs"] == config.AOI_CRS


def test_zero_dn_stays_masked_rather_than_becoming_reflectance(monkeypatch):
    """A no-data pixel must be NaN, not a dark-but-valid reading."""
    _fake_load(monkeypatch, dn_by_band={"red": 0.0, "nir": 2000.0})
    ds = stac.load_s2([_item(baseline="04.00")], bands=["red", "nir", "SCL"])
    assert np.isnan(ds["red"].values).all()


# ---------------------------------------------------------------------------
# Cloud masks
# ---------------------------------------------------------------------------
def test_s2_clear_keeps_only_vegetation_soil_and_water():
    scl = xr.DataArray(np.array([4, 5, 6, 7, 3, 8, 0], dtype="int16"), dims="x")
    clear = stac.s2_clear(scl)
    assert clear.values.tolist() == [True, True, True, True, False, False, False]


def test_ls_clear_requires_the_clear_bit():
    """Landsat C2 QA_PIXEL bit 6 (64) marks a clear pixel."""
    qa = xr.DataArray(np.array([64, 0], dtype="uint16"), dims="x")
    clear = stac.ls_clear(qa)
    assert clear.values.tolist() == [True, False]


@pytest.mark.parametrize(
    ("bit", "label"),
    [(2, "dilated cloud"), (4, "cirrus"), (8, "cloud"), (16, "cloud shadow")],
)
def test_ls_clear_rejects_each_obstruction_bit(bit, label):
    """Bits 1-4 disqualify a pixel even when bit 6 says clear."""
    qa = xr.DataArray(np.array([64 | bit], dtype="uint16"), dims="x")
    assert stac.ls_clear(qa).values.tolist() == [False], label


def test_ls_clear_treats_fill_and_nan_as_not_clear():
    qa = xr.DataArray(np.array([1, 64], dtype="float32"), dims="x")
    qa[1] = np.nan
    assert stac.ls_clear(qa).values.tolist() == [False, False]
