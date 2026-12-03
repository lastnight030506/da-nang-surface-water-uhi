"""Tests for the Parquet / GeoParquet exports.

The value of GeoParquet is that a reader gets a typed geometry column with a
declared CRS. Both halves are tested here: the round-trip has to return the same
features, and the metadata has to be present, because a file that opens but
carries no `geo` key silently degrades to an opaque binary column.
"""

from __future__ import annotations

import json

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import MultiPolygon, box

from swuhi import parquet


@pytest.fixture
def districts() -> gpd.GeoDataFrame:
    """Two adjacent square districts in lon/lat."""
    return gpd.GeoDataFrame(
        {
            "district_id": ["a", "b"],
            "name": ["A", "B"],
            "parent": ["Da Nang", "Da Nang"],
            "area_km2": [1.5, 2.5],
        },
        geometry=[
            MultiPolygon([box(108.0, 16.0, 108.1, 16.1)]),
            MultiPolygon([box(108.1, 16.0, 108.2, 16.1)]),
        ],
        crs=4326,
    )


def test_geoparquet_round_trips_the_features(districts, tmp_path):
    path = parquet.write_geoparquet(districts, tmp_path / "districts.parquet")
    back = gpd.read_parquet(path)
    assert len(back) == len(districts)
    assert back["district_id"].tolist() == districts["district_id"].tolist()
    assert back["area_km2"].tolist() == pytest.approx(districts["area_km2"].tolist())
    assert back.geometry.is_valid.all()


def test_geoparquet_carries_geo_metadata(districts, tmp_path):
    """Without the `geo` key a reader cannot tell this is a spatial file."""
    import pyarrow.parquet as pq

    path = parquet.write_geoparquet(districts, tmp_path / "districts.parquet")
    metadata = pq.read_table(path).schema.metadata or {}
    assert b"geo" in metadata
    geo = json.loads(metadata[b"geo"].decode())
    assert geo["primary_column"] == "geometry"
    assert geo["columns"]["geometry"]["encoding"] == "WKB"
    # The CRS name must be present so nothing assumes projected metres.
    assert geo["columns"]["geometry"]["crs"]["name"]


def test_projected_input_is_reprojected_not_mislabelled(districts, tmp_path):
    """A projected layer written as lon/lat is 500 km from where it belongs."""
    utm = districts.to_crs(32648)
    path = parquet.write_geoparquet(utm, tmp_path / "utm.parquet")
    back = gpd.read_parquet(path)
    assert back.crs is not None
    assert back.crs.to_epsg() == 4326
    # The geometry really moved, not just the label.
    assert back.total_bounds[0] < 180


def test_a_layer_without_a_crs_is_refused(districts, tmp_path):
    """Writing a no-CRS layer would produce a file nobody can georeference."""
    naked = districts.set_crs(None, allow_override=True)
    with pytest.raises(parquet.ExportError, match="no CRS"):
        parquet.write_geoparquet(naked, tmp_path / "naked.parquet")


def test_an_empty_layer_is_refused(districts, tmp_path):
    empty = districts.iloc[0:0]
    with pytest.raises(parquet.ExportError, match="empty"):
        parquet.write_geoparquet(empty, tmp_path / "empty.parquet")


def test_plain_parquet_round_trips_types(tmp_path):
    frame = pd.DataFrame(
        {
            "district_id": ["a", "b"],
            "water_km2": [1.25, 2.5],
            "year": [2020, 2026],
        }
    )
    path = parquet.write_parquet(frame, tmp_path / "stats.parquet")
    back = pd.read_parquet(path)
    assert back["district_id"].tolist() == ["a", "b"]
    assert back["water_km2"].tolist() == pytest.approx([1.25, 2.5])
    assert back["year"].dtype.kind in "iu"


def test_an_empty_table_is_refused(tmp_path):
    with pytest.raises(parquet.ExportError, match="empty"):
        parquet.write_parquet(pd.DataFrame(), tmp_path / "x.parquet")


def test_export_vectors_uses_the_contract_name(districts, tmp_path):
    path = parquet.export_vectors(districts, tmp_path)
    assert path.name == "districts.parquet"
    assert path.exists()


def test_export_table_stems_the_csv_name(tmp_path):
    frame = pd.DataFrame({"x": [1]})
    path = parquet.export_table(frame, tmp_path, "district_stats.csv")
    assert path.name == "district_stats.parquet"


def test_output_directory_is_created(tmp_path, districts):
    nested = tmp_path / "a" / "b"
    parquet.write_geoparquet(districts, nested / "d.parquet")
    assert (nested / "d.parquet").exists()
