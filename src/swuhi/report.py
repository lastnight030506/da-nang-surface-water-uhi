"""Render the README: embed maps and the results tables between markers.

Kept separate from `maps.py` because it is the only stage that edits a tracked
file, and it should be re-runnable on its own after any statistics change.
"""

from __future__ import annotations

import re

import pandas as pd

from . import config

MAPS_START, MAPS_END = "<!-- MAPS:START -->", "<!-- MAPS:END -->"
RES_START, RES_END = "<!-- RESULTS:START -->", "<!-- RESULTS:END -->"

# Figure order and captions in the README. Keys are filenames produced by maps.py.
FIGURES = [
    (
        "lst_dry_2020_vs_2026.png",
        "Land surface temperature, dry season. Left/centre: absolute LST from the "
        "Landsat 8/9 median composite. Right: the 2020→2026 difference, which "
        "cancels most atmospheric and calibration drift shared by the two years.",
    ),
    (
        "water_s2_2026.png",
        "Surface water in 2026, dry vs wet season, clipped to district polygons. "
        "Dark blue is water in both seasons, light blue appears only in the wet "
        "season, orange is dry-season residual (ponds, irrigated fields) that the "
        "wet-season composite no longer sees. The sea inside the polygons "
        "dominates the totals; the seasonal difference is the informative part.",
    ),
    (
        "landcover_2026.png",
        "Land cover and impervious area by district. The right panel deliberately "
        "shows net area rather than a pixel-wise 'newly built' mask: ~44 km\u00b2 of "
        "pixels gain the class and 38 km\u00b2 lose it while the city total moves by "
        "~6 km\u00b2, so "
        "a change map would present classification noise as construction.",
    ),
    (
        "indices_dry_2026.png",
        "The indices the classes are derived from, so the classification can be "
        "checked against its inputs rather than trusted. NDWI and mNDWI are shown "
        "side by side because that comparison is what motivated the water rule.",
    ),
]


def _fmt_table(df: pd.DataFrame, floatfmt: str = "{:.2f}") -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, row in df.iterrows():
        cells = []
        for c in cols:
            v = row[c]
            cells.append(
                floatfmt.format(v)
                if isinstance(v, (int, float)) and pd.notna(v)
                else ("—" if pd.isna(v) else str(v))
            )
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def lst_change_block(df: pd.DataFrame, names: dict) -> str | None:
    """The headline: dry-season LST change per district, the one spatially
    coherent result in this project."""
    ls_all = df[(df.sensor == "ls") & df.lst_p90_c.notna()]
    if not ls_all.empty:
        d0 = ls_all[(ls_all.season == "dry") & (ls_all.year == config.YEARS[0])]
        d1 = ls_all[(ls_all.season == "dry") & (ls_all.year == config.YEARS[1])]
        if not d0.empty and not d1.empty:
            d0 = d0.set_index("district_id").lst_p90_c
            d1 = d1.set_index("district_id").lst_p90_c
            common = d0.index.intersection(d1.index)
            head = pd.DataFrame(
                {
                    "District": [names.get(i, i) for i in common],
                    f"LST p90 {config.YEARS[0]} °C": d0.loc[common].round(1).to_numpy(),
                    f"LST p90 {config.YEARS[1]} °C": d1.loc[common].round(1).to_numpy(),
                    "Δ °C": (d1.loc[common] - d0.loc[common]).round(1).to_numpy(),
                }
            ).sort_values("Δ °C", ascending=False)
            return (
                "**Land surface temperature change, dry season, "
                f"{config.YEARS[0]} → {config.YEARS[1]}** — Landsat 8/9, 90th percentile "
                "per district\n\n"
                "The five inland districts warm by 0.6–2.4 °C; the two districts with "
                "the most tree cover and sea exposure cool slightly. This is the one "
                "result here that is spatially coherent and larger than the noise.\n\n"
                + _fmt_table(head)
            )
    return None


def results_block() -> str:
    stats_p = config.STATS / "district_stats.csv"
    if not stats_p.exists():
        return "_No statistics yet — run `python -m swuhi.pipeline`._"
    df = pd.read_csv(stats_p)
    out = []

    from . import boundaries

    names = {}
    try:
        names = boundaries.load().set_index("district_id")["name"].to_dict()
    except Exception:
        names = {d: d for d in df.district_id.unique()}

    headline = lst_change_block(df, names)
    if headline:
        out.append(headline)

    # --- district table, satellite water, 2026
    s2 = df[df.sensor == "s2"]
    for season, label in (("dry", "Dry season (Feb–Apr)"), ("wet", "Wet season (Sep–Nov)")):
        sub = s2[(s2.season == season) & (s2.year == config.YEARS[1])].copy()
        if sub.empty:
            continue
        sub["District"] = sub.district_id.map(names)
        sub["Water km²"] = sub.water_km2.round(2)
        sub["Vegetation km²"] = sub.veg_km2.round(1)
        sub["Built / bare km²"] = sub.built_km2.round(1)
        sub["NDVI"] = sub.ndvi_mean.round(3)
        sub = sub.sort_values("Water km²", ascending=False)
        out.append(
            f"**{label}, {config.YEARS[1]}** — Sentinel-2\n\n"
            + _fmt_table(
                sub[["District", "Water km²", "Vegetation km²", "Built / bare km²", "NDVI"]]
            )
        )

    # --- change 2020 -> 2026
    chg = config.STATS / "change_2020_2026.csv"
    if chg.exists():
        c = pd.read_csv(chg)
        c = c[c.sensor == "s2"].copy()
        if not c.empty:
            c["District"] = c.district_id.map(names)
            c["Season"] = c.season
            c = c.sort_values(["season", "built_km2_delta"], ascending=[True, False])
            out.append(
                f"**Change {config.YEARS[0]} → {config.YEARS[1]}** — Sentinel-2, "
                "built/bare and vegetation area per district\n\n"
                + _fmt_table(
                    c[
                        [
                            "District",
                            "Season",
                            "water_km2_delta",
                            "veg_km2_delta",
                            "built_km2_delta",
                            "ndvi_delta",
                        ]
                    ].rename(
                        columns={
                            "water_km2_delta": "ΔWater km²",
                            "veg_km2_delta": "ΔVeg km²",
                            "built_km2_delta": "ΔBuilt km²",
                            "ndvi_delta": "ΔNDVI",
                        }
                    )
                )
            )

    # --- temperature
    ls = df[(df.sensor == "ls") & df.lst_p90_c.notna()]
    if not ls.empty:
        t = ls.copy()
        t["District"] = t.district_id.map(names)
        t = t[t.year == config.YEARS[1]]
        if not t.empty:
            t["Season"] = t.season
            t["LST mean °C"] = t.lst_mean_c.round(1)
            t["LST p90 °C"] = t.lst_p90_c.round(1)
            t = t.sort_values(["season", "LST p90 °C"], ascending=[True, False])
            out.append(
                f"**Land surface temperature, {config.YEARS[1]}** — Landsat 8/9\n\n"
                + _fmt_table(t[["District", "Season", "LST mean °C", "LST p90 °C"]])
            )

    # --- cross-sensor agreement
    cs = config.STATS / "cross_sensor.csv"
    if cs.exists():
        c = pd.read_csv(cs)
        if not c.empty:
            c = c.rename(
                columns={
                    "season": "Season",
                    "year": "Year",
                    "s2_water_km2": "S2 water km²",
                    "ls_water_km2": "Landsat water km²",
                    "iou": "IoU",
                    "agree_pct": "Pixel agreement %",
                }
            )
            c["Year"] = c["Year"].astype(int).astype(str)
            cols = [
                "Season",
                "Year",
                "S2 water km²",
                "Landsat water km²",
                "IoU",
                "Pixel agreement %",
            ]
            out.append(
                "**Cross-sensor check** — the two instruments must agree "
                "about where the water is, or the mask is suspect\n\n"
                + _fmt_table(c[cols], floatfmt="{:.2f}")
            )

    return "\n\n".join(out)


def maps_block() -> str:
    parts = []
    for fname, caption in FIGURES:
        if not (config.MAPS / fname).exists():
            continue
        parts.append(f"![{caption.split('.')[0]}](maps/{fname})\n\n*{caption}*")
    return "\n\n".join(parts) if parts else "_No maps yet._"


def _replace(readme: str, start: str, end: str, body: str) -> str:
    pattern = re.compile(rf"{re.escape(start)}.*?{re.escape(end)}", re.S)
    return pattern.sub(f"{start}\n{body}\n{end}", readme)


def build() -> str:
    path = config.ROOT / "README.md"
    text = path.read_text()
    text = _replace(text, MAPS_START, MAPS_END, maps_block())
    text = _replace(text, RES_START, RES_END, results_block())
    path.write_text(text)
    return str(path)


if __name__ == "__main__":
    print(build())
