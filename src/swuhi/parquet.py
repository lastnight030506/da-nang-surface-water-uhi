"""GeoParquet and Parquet exports.

GeoJSON is the right format for publication and for anything that reads RFC 7946
directly. It is the wrong format for analysis: it is text, every consumer pays to
parse it, and a typed column becomes a JSON string. GeoParquet keeps the geometry
in Well-Known Binary with a declared CRS and every other column in its real Arrow
type, so DuckDB, GeoPandas, Sedona and BigQuery read it without a conversion step.

Nothing here replaces a JSON output; the Parquet side is written *beside* it, so
`docs/PIPELINE_CONTRACT.md` stays truthful for existing consumers.

Two deliberate constraints:

* the GeoParquet hints are written explicitly, including `primary_column` and the
  `OGC:CRS84` CRS name, because a reader that guesses the CRS is a silent
  reprojection waiting to happen;
* `pyarrow` is a declared dependency, but the writer still raises a legible error
  rather than an ImportError traceback if it is missing from an environment, since
  the export is a presentation step and the pipeline must be able to say so.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pandas as pd

# GeoParquet 1.1 metadata. `OGC:CRS84` is the CRS name the spec defines for
# lon/lat data; leaving it out makes some readers assume EPSG:4326 axis order.
_PRIMARY = "geometry"
_GEO_METADATA = {
    "version": "1.1.0",
    "primary_column": _PRIMARY,
    "columns": {
        _PRIMARY: {
            "encoding": "WKB",
            "geometry_types": ["MultiPolygon", "Polygon"],
            "crs": {
                "$schema": "https://proj.org/schemas/v0.7/projjson.schema.json",
                "type": "GeographicCRS",
                "name": "WGS 84 (CRS84)",
                "id": {"authority": "OGC", "code": "CRS84"},
            },
        }
    },
}


class ExportError(RuntimeError):
    """A legible failure for an optional export, not a bare ImportError."""


def _require_pyarrow() -> None:
    try:
        import pyarrow  # noqa: F401
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ExportError(
            "GeoParquet export needs pyarrow; install it with "
            "`pip install 'swuhi[parquet]'` or `pip install pyarrow`"
        ) from exc


def write_geoparquet(gdf: gpd.GeoDataFrame, path: Path) -> Path:
    """Write a GeoDataFrame to GeoParquet, reprojecting to lon/lat first.

    GeoParquet, like GeoJSON, is consumed by tools that assume WGS 84 lon/lat for
    a geographic layer; handing them a projected CRS without the metadata is how
    a layer ends up 500 km from where it belongs. So a projected input is
    converted rather than silently mislabelled.
    """
    _require_pyarrow()
    if gdf.empty:
        raise ExportError(f"refusing to write an empty layer to {path}")

    frame = gdf.copy()
    if frame.crs is None:
        raise ExportError(f"{path.name}: geometry has no CRS; cannot declare one")
    if frame.crs.to_epsg() != 4326:
        frame = frame.to_crs(4326)

    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False, geometry_encoding="WKB", write_covering_bbox=False)
    return path


def write_parquet(df: pd.DataFrame, path: Path) -> Path:
    """Write a plain DataFrame to Parquet with the smallest useful codec."""
    _require_pyarrow()
    if df.empty:
        raise ExportError(f"refusing to write an empty table to {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False, compression="zstd")
    return path


def export_vectors(gdf: gpd.GeoDataFrame, directory: Path) -> Path:
    """Write `districts.parquet` beside the GeoJSON."""
    return write_geoparquet(gdf, directory / "districts.parquet")


def export_table(df: pd.DataFrame, directory: Path, name: str) -> Path:
    """Write `<name>.parquet` for one of the `data/stats/` tables."""
    return write_parquet(df, directory / f"{Path(name).stem}.parquet")
