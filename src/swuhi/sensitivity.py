"""Threshold sensitivity: is the built-up change bigger than the choice of cut?

NDBI is a continuous index and there is no physical threshold where "built"
begins. Any single cut is a choice, so the honest output is the change across a
range of cuts. If the sign of the change flips inside that range, the change is
not resolvable at this resolution and must be reported as such rather than as
the one number that happens to look like urban growth.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import composites, config


def sweep(season: str = "dry", sensor: str = "s2") -> pd.DataFrame:
    rows = []
    for cut in (-0.05, 0.0, 0.05, 0.10, 0.15):
        line: dict[str, object] = {"sensor": sensor, "season": season, "ndbi_cut": cut}
        for year in config.YEARS:
            try:
                d = composites.open_one(sensor, season, year)
            except FileNotFoundError:
                return pd.DataFrame()
            water = np.nan_to_num(d.water.values) == 1
            built = (d.ndbi.values > cut) & (d.ndvi.values < 0.2) & ~water
            line[f"built_km2_{year}"] = float(np.nansum(built) * config.RESOLUTION**2 / 1e6)
        after = line[f"built_km2_{config.YEARS[1]}"]
        before = line[f"built_km2_{config.YEARS[0]}"]
        line["delta_km2"] = float(after) - float(before)  # type: ignore[arg-type]
        rows.append(line)
    return pd.DataFrame(rows)


def build() -> pd.DataFrame:
    frames = [sweep(s, s2) for s in config.SEASONS for s2 in ("s2", "ls")]
    frames = [f for f in frames if not f.empty]
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if not df.empty:
        df.round(1).to_csv(config.STATS / "built_sensitivity.csv", index=False)
    return df


if __name__ == "__main__":
    print(build().to_string(index=False))
