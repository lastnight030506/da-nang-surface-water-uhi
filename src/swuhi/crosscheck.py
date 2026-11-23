from __future__ import annotations

"""Cross-sensor agreement: does Sentinel-2 see the same water as Landsat?

Cheap independent check on the 20 m water mask. Written as its own module
because it consumes two composites and produces one number per pair, which
makes it easy to inspect when a season disagrees.
"""

import numpy as np
import pandas as pd
import rasterio

from . import composites, config

# Band positions are fixed by docs/PIPELINE_CONTRACT.md and by
# composites.BANDS. `valid` and `water` are read by index rather than by band
# description: descriptions are human-facing text.
VALID_BAND = composites.BANDS.index("valid") + 1
WATER_BAND = composites.BANDS.index("water") + 1


def compare(season: str, year: int) -> dict | None:
    s2 = composites.path("s2", season, year)
    ls = composites.path("ls", season, year)
    if not (s2.exists() and ls.exists()):
        return None

    with rasterio.open(s2) as src:
        w2 = src.read(WATER_BAND) == 1
        v2 = src.read(VALID_BAND) == 1
    with rasterio.open(ls) as src:
        wl = src.read(WATER_BAND) == 1
        vl = src.read(VALID_BAND) == 1

    both = v2 & vl
    if both.sum() == 0:
        return None
    a, b = w2[both], wl[both]
    inter = int((a & b).sum())
    union = int((a | b).sum())
    with rasterio.open(s2) as src:
        pixel_km2 = abs(src.transform.a * src.transform.e) / 1e6
    return {
        "season": season,
        "year": year,
        "s2_water_km2": float(a.sum() * pixel_km2),
        "ls_water_km2": float(b.sum() * pixel_km2),
        "iou": float(inter / union) if union else np.nan,
        "s2_only_pct": float((a & ~b).sum() / len(a) * 100),
        "ls_only_pct": float((b & ~a).sum() / len(a) * 100),
        "agree_pct": float((a == b).mean() * 100),
        "overlap_frac": float(both.mean()),
    }


def build() -> pd.DataFrame:
    rows = [r for s in config.SEASONS for y in config.YEARS
            if (r := compare(s, y)) is not None]
    df = pd.DataFrame(rows)
    if not df.empty:
        df.to_csv(config.STATS / "cross_sensor.csv", index=False)
    return df


if __name__ == "__main__":
    print(build().to_string(index=False))
