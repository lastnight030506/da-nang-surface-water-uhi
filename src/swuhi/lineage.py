"""Data lineage: a machine-readable record of exactly what produced each number.

For a remote-sensing deliverable this is the difference between "a map" and "an
auditable result". Every composite writes a manifest listing the STAC item IDs
it consumed, their cloud cover and processing baseline, the thresholds in force,
the code version, and a SHA-256 of the output raster. Anyone can then re-run or
challenge a specific figure without trusting the author.

Written to `data/lineage/`:
  {sensor}_{season}_{year}.json   per composite
  manifest.json                   index of all composites + figures + tables
"""

from __future__ import annotations

import hashlib
import json
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import config

LINEAGE = config.DATA / "lineage"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot(m: dict) -> dict:
    """The method definition in force, captured verbatim into every manifest."""
    return {
        "method_version": config.METHOD_VERSION,
        "resolution_m": config.RESOLUTION,
        "crs": config.AOI_CRS,
        "seasons": {
            k: [f"{m0:02d}-{d0:02d}", f"{m1:02d}-{d1:02d}"]
            for k, ((m0, d0), (m1, d1)) in config.SEASONS.items()
        },
        "max_cloud_pct": {"s2": config.MAX_CLOUD_PCT, "ls": config.LS_MAX_CLOUD_PCT},
        "max_overpass_days": {"s2": config.MAX_DAYS, "ls": config.LS_MAX_DAYS},
        "s2_clear_scl": list(config.S2_CLEAR_SCL),
        "water_rule": {
            "index": config.WATER_INDEX,
            "mndwi_threshold": config.WATER_MNDWI_THRESHOLD,
            "ndvi_max": config.WATER_NDVI_MAX,
        },
        "built_rule": {"ndbi_threshold": config.BUILT_NDBI_THRESHOLD, "ndvi_max": 0.2},
        "veg_ndvi_threshold": config.VEG_NDVI_THRESHOLD,
        "landsat_st": {"scale": config.LS_ST_SCALE, "offset": config.LS_ST_OFFSET},
        "bands": list(m.get("bands", [])),
    }


def environment() -> dict:
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "generated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def _rel(path: Path) -> str:
    """Path relative to the project root when inside it, absolute otherwise.

    The pipeline always writes inside the repo, but keeping the writer robust to
    an out-of-tree raster lets it be called from a notebook or against a mounted
    volume without changing the manifest format.
    """
    try:
        return str(path.resolve().relative_to(config.ROOT.resolve()))
    except ValueError:
        return str(path.resolve())


def record_composite(
    sensor: str, season: str, year: int, items: list, meta: dict, raster: Path
) -> dict:
    """Write the per-composite manifest and return it."""
    LINEAGE.mkdir(parents=True, exist_ok=True)

    scenes = []
    for item in items:
        props = item.properties
        scenes.append(
            {
                "id": item.id,
                "datetime": str(item.datetime),
                "cloud_cover_pct": props.get("eo:cloud_cover"),
                "processing_baseline": props.get("s2:processing_baseline"),
                "platform": props.get("platform"),
                "stac_collection": props.get("collection") or meta.get("sensor"),
            }
        )

    manifest = {
        "composite": f"{sensor}_{season}_{year}",
        "sensor": sensor,
        "season": season,
        "year": year,
        "window": [meta.get("window_start"), meta.get("window_end")],
        "scene_count": len(items),
        "scenes": scenes,
        "valid_frac": meta.get("valid_frac"),
        "raster": {
            "path": _rel(raster),
            "sha256": _sha256(raster),
            "bytes": raster.stat().st_size,
        },
        "method": snapshot(meta),
        "environment": environment(),
    }

    out = LINEAGE / f"{sensor}_{season}_{year}.json"
    out.write_text(json.dumps(manifest, indent=2, default=str))
    return manifest


def build_index() -> dict:
    """Collect every manifest plus the derived tables and figures."""
    LINEAGE.mkdir(parents=True, exist_ok=True)
    composites = []
    for p in sorted(LINEAGE.glob("*_*.json")):
        if p.name == "manifest.json":
            continue
        data = json.loads(p.read_text())
        composites.append(
            {
                "composite": data["composite"],
                "scene_count": data["scene_count"],
                "valid_frac": data["valid_frac"],
                "raster_sha256": data["raster"]["sha256"],
                "method_version": data["method"]["method_version"],
            }
        )

    def _files(pattern: str, base: Path) -> list[dict]:
        return [{"path": _rel(f), "sha256": _sha256(f)} for f in sorted(base.glob(pattern))]

    index = {
        "method_version": config.METHOD_VERSION,
        "generated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": environment(),
        "composites": composites,
        "tables": _files("*.csv", config.STATS),
        "figures": _files("*.png", config.MAPS),
    }
    (LINEAGE / "manifest.json").write_text(json.dumps(index, indent=2))
    return index


if __name__ == "__main__":
    print(json.dumps(build_index(), indent=2))
