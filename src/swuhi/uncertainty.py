"""Within-season reproducibility: how big is the noise on a district mean?

A median composite hides a real quantity: the scenes disagree. For each
season-year this module computes the index value per scene (AOI-wide), then
reports the spread across scenes. That spread is the floor below which a
"change" between two years should not be reported — it is not measurement noise
in the instrument, it is genuine scene-to-scene variation (phenology, haze,
view angle) that a five-day stratified sample does not average away.

Cheap: reuses the same STAC search and one pass per season-year, no new
composites.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import composites, config, log, stac

log_ = log.get("uncertainty")


def aoi_spread(season: str, year: int, sensor: str = "s2", days: int = 5) -> dict | None:
    items = stac.search(
        config.S2_COLLECTION if sensor == "s2" else config.LS_COLLECTION,
        season,
        year,
        days=days,
    )
    if not items:
        return None

    if sensor == "s2":
        ds = stac.load_s2(items)
        clear = stac.s2_clear(ds.SCL)
        red, nir, swir, green = ds.B04, ds.B08, ds.B11, ds.B03
    else:
        ds = stac.load_landsat(items)
        clear = stac.ls_clear(ds.qa_pixel)
        red, nir, swir, green = ds.red, ds.nir08, ds.swir16, ds.green

    per_scene = {}
    for name, a, b in (("ndvi", nir, red), ("ndbi", swir, nir), ("ndwi", green, nir)):
        d = composites._nd(a, b).where(clear)
        per_scene[name] = d.median(dim=["x", "y"]).compute().values

    row = {
        "sensor": sensor,
        "season": season,
        "year": year,
        "scenes": len(next(iter(per_scene.values()))),
    }
    for name, vals in per_scene.items():
        vals = vals[np.isfinite(vals)]
        if vals.size < 2:
            row[f"{name}_sd"] = np.nan
            row[f"{name}_range"] = np.nan
            continue
        # 1.4826*MAD is the robust analogue of an SD; with 5 scenes a single
        # hazy day would otherwise dominate a plain standard deviation.
        mad = np.median(np.abs(vals - np.median(vals)))
        row[f"{name}_sd"] = float(1.4826 * mad)
        row[f"{name}_range"] = float(vals.max() - vals.min())
    return row


def build(days: int = 5) -> pd.DataFrame:
    rows = []
    for sensor in ("s2", "ls"):
        for season in config.SEASONS:
            for year in config.YEARS:
                try:
                    r = aoi_spread(season, year, sensor, days=days)
                except Exception as exc:
                    log_.warning(
                        f"{sensor} {season} {year}: {type(exc).__name__}: {exc}",
                        extra={
                            "stage": "uncertainty",
                            "sensor": sensor,
                            "season": season,
                            "year": year,
                        },
                    )
                    continue
                if r:
                    rows.append(r)
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values(["sensor", "season", "year"])
        df.to_csv(config.STATS / "within_season_spread.csv", index=False)
    return df


def main() -> int:
    df = build()
    print(df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
