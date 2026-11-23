"""Administrative boundaries for the Da Nang AOI.

Source: geoBoundaries gbOpen VNM ADM2 (2020 vintage, CC BY 3.0 IGO), which is
the last vintage with Da Nang's seven districts. The 2025 national merger
folded Da Nang, Quang Nam and parts of Hue into one 94-commune province, so a
district-keyed series after 2025 is not comparable — see README.
"""

from __future__ import annotations

import json
import re
import unicodedata

import geopandas as gpd
import requests

from . import config

ADM2_URL = (
    "https://github.com/wmgeolab/geoBoundaries/raw/9469f09/"
    "releaseData/gbOpen/VNM/ADM2/geoBoundaries-VNM-ADM2_simplified.geojson"
)

# geoBoundaries stores ASCII-folded names; these are the seven Da Nang units.
DISTRICTS = {
    "Hai Chau": "hai_chau",
    "Thanh Khe": "thanh_khe",
    "Son Tra": "son_tra",
    "Ngu Hanh Son": "ngu_hanh_son",
    "Lien Chieu": "lien_chieu",
    "Cam Le": "cam_le",
    "Hoa Vang": "hoa_vang",
}


def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def build(*, force: bool = False) -> gpd.GeoDataFrame:
    """Download, filter and write `districts.geojson` + `aoi.geojson`."""
    out = config.VECTORS / "districts.geojson"
    if out.exists() and not force:
        return gpd.read_file(out)

    raw = config.RAW / "geoBoundaries-VNM-ADM2.geojson"
    if not raw.exists() or force:
        r = requests.get(ADM2_URL, timeout=180)
        r.raise_for_status()
        raw.write_bytes(r.content)

    adm2 = gpd.read_file(raw)
    if adm2.crs is None:
        adm2 = adm2.set_crs(4326)
    elif adm2.crs.to_epsg() != 4326:
        adm2 = adm2.to_crs(4326)

    sel = adm2[adm2["shapeName"].isin(DISTRICTS)].copy()
    missing = set(DISTRICTS) - set(sel["shapeName"])
    if missing:
        raise RuntimeError(f"districts missing from geoBoundaries: {sorted(missing)}")

    sel["district_id"] = sel["shapeName"].map(DISTRICTS)
    sel["name"] = sel["shapeName"]
    sel["parent"] = "Da Nang"
    sel["area_km2"] = sel.to_crs(config.AOI_CRS).area / 1e6
    sel = sel[["district_id", "name", "parent", "area_km2", "geometry"]]
    sel = sel.sort_values("district_id").reset_index(drop=True)

    # Repair the rare invalid ring before writing: rasterising a broken polygon
    # silently drops area.
    sel["geometry"] = sel.geometry.buffer(0)
    sel["geometry"] = sel.geometry.apply(
        lambda g: g if g.geom_type == "MultiPolygon" else gpd.GeoSeries([g]).union_all()
    )
    sel = gpd.GeoDataFrame(sel, geometry="geometry", crs=4326)
    sel.to_file(out, driver="GeoJSON")

    aoi = gpd.GeoDataFrame(
        {"name": ["Da Nang AOI"], "geometry": [sel.union_all()]}, geometry="geometry", crs=4326
    )
    aoi["area_km2"] = aoi.to_crs(config.AOI_CRS).area / 1e6
    aoi.to_file(config.VECTORS / "aoi.geojson", driver="GeoJSON")
    return sel


def load() -> gpd.GeoDataFrame:
    p = config.VECTORS / "districts.geojson"
    if not p.exists():
        return build()
    return gpd.read_file(p)


def bbox_4326(pad: float = 0.01) -> tuple[float, float, float, float]:
    """Envelope of the district polygons, padded so edge pixels stay complete."""
    w, s, e, n = load().total_bounds
    return (w - pad, s - pad, e + pad, n + pad)


def bbox_utm(pad: float = 0.01) -> tuple[float, float, float, float]:
    """AOI envelope in EPSG:32648, snapped outward to whole pixels."""
    from pyproj import Transformer

    tr = Transformer.from_crs(4326, config.AOI_CRS, always_xy=True)
    w, s, e, n = bbox_4326(pad)
    xs, ys = tr.transform([w, e], [s, n])
    r = config.RESOLUTION
    x0 = (min(xs) // r) * r
    y0 = (min(ys) // r) * r
    x1 = -((-max(xs)) // r) * r + r
    y1 = -((-max(ys)) // r) * r + r
    return (x0, y0, x1, y1)


if __name__ == "__main__":
    g = build(force=True)
    print(json.dumps(json.loads(g.drop(columns="geometry").to_json(orient="records")), indent=2))
