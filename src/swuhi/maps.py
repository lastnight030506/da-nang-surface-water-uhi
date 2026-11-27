"""Maps: static matplotlib panels (README) and an interactive folium page.

Everything here reads the composite GeoTIFFs described in
docs/PIPELINE_CONTRACT.md, so it can run the moment one composite exists.
"""

from __future__ import annotations

import json

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import rasterio
from matplotlib.colors import ListedColormap
from matplotlib.patches import Patch

from . import boundaries, composites, config, log

log_ = log.get("maps")

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "figure.dpi": 150,
        "savefig.dpi": 200,
        "axes.titlesize": 11,
        "axes.titleweight": "bold",
        "figure.facecolor": "white",
    }
)

LC_COLORS = ["#00000000", "#2f7fbf", "#2f7d3a", "#b3452f", "#c8bda6"]
LC_LABELS = ["No data", "Water", "Vegetation", "Built-up", "Other"]


def _grid():
    """Extent in AOI CRS for imshow, plus the boundary overlay in that CRS."""
    from odc.geo import CRS
    from odc.geo.geobox import GeoBox

    gb = GeoBox.from_bbox(boundaries.bbox_utm(), CRS(config.AOI_CRS), resolution=config.RESOLUTION)
    extent = (gb.boundingbox.left, gb.boundingbox.right, gb.boundingbox.bottom, gb.boundingbox.top)
    gdf = boundaries.load().to_crs(config.AOI_CRS)
    return extent, gdf


def _read(sensor: str, season: str, year: int) -> dict[str, np.ndarray] | None:
    p = composites.path(sensor, season, year)
    if not p.exists():
        return None
    with rasterio.open(p) as src:
        # Named by contract order, not by band description (see composites.open_one).
        names = list(composites.BANDS[: src.count])
        return {n: src.read(i) for i, n in enumerate(names, start=1)}


def _overlay(ax, gdf, *, labels: bool = True, lw: float = 0.7) -> None:
    gdf.boundary.plot(ax=ax, color="white", linewidth=lw + 0.6, alpha=0.85)
    gdf.boundary.plot(ax=ax, color="#1b1b1b", linewidth=lw, alpha=0.9)
    if labels:
        for _, row in gdf.iterrows():
            pt = row.geometry.representative_point()
            ax.annotate(
                row["name"],
                (pt.x, pt.y),
                ha="center",
                va="center",
                fontsize=5.5,
                color="white",
                weight="bold",
                path_effects=[pe.withStroke(linewidth=2.0, foreground="#1b1b1b")],
            )


def _style(ax, title: str, extent) -> None:
    ax.set_title(title, loc="left", pad=6)
    ax.set_xlim(extent[0], extent[1])
    ax.set_ylim(extent[2], extent[3])
    ax.set_aspect("equal")
    ax.set_xticks([])
    ax.set_yticks([])
    # Map panels carry a scale bar and a north-up projection; UTM easting /
    # northing tick labels are noise in a published figure.
    ax.set_xlabel("")
    ax.set_ylabel("")
    for s in ax.spines.values():
        s.set_visible(False)


def _ticks(ax, extent) -> None:
    """Scale bar, bottom-left of the given axes.

    Takes `ax` explicitly: `plt.gca()` returns whichever axes was created last,
    which silently stamped a map-scale bar onto the statistics panel and blew
    its x-axis out to 8,000,000 km².
    """
    # Bottom-right, so it never lands under a legend (all legends are lower-left).
    km = 5
    x1 = extent[1] - (extent[1] - extent[0]) * 0.04
    y0 = extent[2] + (extent[3] - extent[2]) * 0.05
    ax.plot(
        [x1 - km * 1000, x1],
        [y0, y0],
        color="white",
        lw=3.0,
        solid_capstyle="butt",
        path_effects=[pe.withStroke(linewidth=5.5, foreground="#1b1b1b")],
        zorder=6,
    )
    ax.annotate(
        f"{km} km",
        xy=(x1 - km * 500, y0),
        xytext=(0, 7),
        textcoords="offset points",
        ha="center",
        va="bottom",
        fontsize=7,
        color="white",
        weight="bold",
        zorder=7,
        path_effects=[pe.withStroke(linewidth=2.2, foreground="#1b1b1b")],
    )


def fig_lst_comparison(
    year_a: int = 2020, year_b: int = 2026, season: str = "dry", out: str | None = None
) -> str | None:
    """Land surface temperature, dry season, year A vs year B, plus the delta."""
    a = _read("ls", season, year_a)
    b = _read("ls", season, year_b)
    if a is None or b is None:
        return None

    extent, gdf = _grid()
    inside = _district_mask(a["lst_c"].shape)

    def clip(v: np.ndarray) -> np.ndarray:
        return np.where(inside, v, np.nan)

    vmin, vmax = 24, 48
    fig, axes = plt.subplots(1, 3, figsize=(15, 5.4))

    for ax, data, title in ((axes[0], a, f"{year_a}"), (axes[1], b, f"{year_b}")):
        im = ax.imshow(
            clip(data["lst_c"]),
            cmap="inferno",
            vmin=vmin,
            vmax=vmax,
            extent=extent,
            interpolation="nearest",
        )
        _overlay(ax, gdf)
        _style(ax, f"LST — dry season {title}", extent)

    # Difference of the clipped fields, so ocean pixels (NaN) stay blank.
    diff = clip(b["lst_c"]) - clip(a["lst_c"])
    im2 = axes[2].imshow(
        diff, cmap="RdBu_r", vmin=-6, vmax=6, extent=extent, interpolation="nearest"
    )
    _overlay(axes[2], gdf)
    _style(axes[2], f"Change {year_b} − {year_a}", extent)

    for ax in axes:
        _ticks(ax, extent)

    # Inset colourbars: children of their axes, so tight_layout can still see
    # the only real axes and does not leave a colourbar-sized hole.
    for ax, mappable, label in ((axes[1], im, "LST (°C)"), (axes[2], im2, "Δ LST (°C)")):
        cax = ax.inset_axes((0.0, -0.10, 1.0, 0.035))
        cb = fig.colorbar(mappable, cax=cax, orientation="horizontal")
        cb.set_label(label, fontsize=8)
        cb.ax.tick_params(labelsize=7)

    n_a = int((np.nan_to_num(a.get("valid", np.array([1]))) == 1)[inside].sum())
    n_b = int((np.nan_to_num(b.get("valid", np.array([1]))) == 1)[inside].sum())
    fig.suptitle(
        f"Da Nang urban heat — Landsat 8/9 land surface temperature, dry season (Feb–Apr) "
        f"{year_a} vs {year_b}\nmedian of clear scenes, clipped to district boundaries   ·   "
        f"{n_a / 1000:.0f}k / {n_b / 1000:.0f}k valid 20 m pixels",
        fontsize=10,
        x=0.008,
        ha="left",
        va="top",
        y=0.995,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.955))

    out = out or str(config.MAPS / f"lst_{season}_{year_a}_vs_{year_b}.png")
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def _district_mask(shape) -> np.ndarray:
    """True inside a district polygon.

    The composite grid is padded beyond the district envelope, so ocean east of
    Son Tra and neighbouring Quang Nam land are in the raster. Counting those
    as "wet-season water gain" inflates the number by two orders of magnitude,
    so every water/landcover map is clipped to the districts.
    """
    from rasterio.transform import from_origin

    from .zonal import district_raster

    x0, _y0, _x1, y1 = boundaries.bbox_utm()
    transform = from_origin(x0, y1, config.RESOLUTION, config.RESOLUTION)
    dmap, _ = district_raster(shape, transform)
    return dmap > 0


def fig_water_seasonality(
    year: int = 2026, sensor: str = "s2", out: str | None = None
) -> str | None:
    """Wet vs dry surface water for one year, plus the gain/loss map."""
    wet = _read(sensor, "wet", year)
    dry = _read(sensor, "dry", year)
    if wet is None or dry is None:
        return None

    extent, gdf = _grid()
    inside = _district_mask(wet["water"].shape)
    w_wet = (np.nan_to_num(wet["water"]) == 1) & inside
    w_dry = (np.nan_to_num(dry["water"]) == 1) & inside

    # 0 outside districts, 1 water both seasons, 2 wet only, 3 dry only, 4 land
    code = np.full(w_wet.shape, 4, dtype="uint8")
    code[w_wet & ~w_dry] = 2
    code[w_dry & ~w_wet] = 3
    code[w_wet & w_dry] = 1
    code[~inside] = 0

    fig, axes = plt.subplots(1, 2, figsize=(13.2, 6.2), gridspec_kw={"width_ratios": [1.55, 1]})

    axes[0].imshow(
        code,
        cmap=ListedColormap(["#ffffff", "#2f7fbf", "#43a8c4", "#d1704a", "#f2f0eb"]),
        vmin=-0.5,
        vmax=4.5,
        extent=extent,
        interpolation="nearest",
    )
    _overlay(axes[0], gdf)
    _style(axes[0], f"Surface water: dry (Feb–Apr) vs wet (Sep–Nov) {year}", extent)

    axes[0].legend(
        handles=[
            Patch(facecolor="#f2f0eb", edgecolor="#999", label="Land / no water"),
            Patch(facecolor="#2f7fbf", label="Water in both seasons"),
            Patch(facecolor="#43a8c4", label="Wet season only"),
            Patch(facecolor="#d1704a", label="Dry season only (residual)"),
        ],
        loc="lower left",
        fontsize=6.5,
        framealpha=0.92,
        ncol=2,
    )
    _ticks(axes[0], extent)

    # Per-district water area, dry vs wet.
    stats = _district_water(wet, dry, sensor, year)
    ax = axes[1]
    y = np.arange(len(stats))
    ax.barh(y - 0.19, stats["dry_km2"], height=0.36, color="#d1704a", label="Dry season")
    ax.barh(y + 0.19, stats["wet_km2"], height=0.36, color="#2f7fbf", label="Wet season")
    ax.set_yticks(y)
    ax.set_yticklabels(stats["name"], fontsize=7)
    ax.invert_yaxis()
    ax.set_xlabel("Surface water (km²)", fontsize=8)
    ax.set_title("Water by district", loc="left")
    ax.grid(axis="x", alpha=0.25, lw=0.6)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.legend(fontsize=7, loc="lower right")

    gain_km2 = int((code == 2).sum()) * (config.RESOLUTION**2 / 1e6)
    loss_km2 = int((code == 3).sum()) * (config.RESOLUTION**2 / 1e6)
    fig.suptitle(
        f"Da Nang surface-water dynamics {year} · "
        f"mNDWI>{config.WATER_MNDWI_THRESHOLD:.2f}, NDVI<{config.WATER_NDVI_MAX:.2f} "
        f"on the median composite · inside district boundaries only\n"
        f"wet-season-only water {gain_km2:.1f} km²  ·  dry-season-only residual {loss_km2:.1f} km²",
        fontsize=9.5,
        x=0.008,
        ha="left",
        va="top",
        y=0.99,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    out = out or str(config.MAPS / f"water_{sensor}_{year}.png")
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def _district_water(wet: dict, dry: dict, sensor: str, year: int) -> pd.DataFrame:
    with rasterio.open(composites.path(sensor, "wet", year)) as src:
        transform, shape = src.transform, (src.height, src.width)
    from .zonal import district_raster

    dmap, ids = district_raster(shape, transform)
    gdf = boundaries.load().set_index("district_id")
    pixel_km2 = abs(transform.a * transform.e) / 1e6
    rows = []
    for idx, did in enumerate(ids, start=1):
        sel = dmap == idx
        rows.append(
            {
                "district_id": did,
                "name": gdf.loc[did, "name"],
                "dry_km2": float((np.nan_to_num(dry["water"])[sel] == 1).sum() * pixel_km2),
                "wet_km2": float((np.nan_to_num(wet["water"])[sel] == 1).sum() * pixel_km2),
            }
        )
    return pd.DataFrame(rows)


def fig_landcover(year: int = 2026, sensor: str = "s2", out: str | None = None) -> str | None:
    """Classified land cover for the dry season, plus net built area by district.

    The change panel shows **net** built area, not a pixel-wise "newly built"
    mask. Between 2020 and 2026 about 44 km2 of pixels gain the class and 38
    km2 lose it, while the city total moves by ~6 km2: at 20 m with a two-month
    median composite most of that churn is classification noise, and a "new
    construction" map would present the noise as urban growth.
    """
    cur = _read(sensor, "dry", year)
    base = _read(sensor, "dry", config.YEARS[0])
    if cur is None:
        return None

    extent, gdf = _grid()
    inside = _district_mask(cur["lc"].shape)
    panels = 2 if base is not None else 1
    fig, axes = plt.subplots(1, panels, figsize=(7.4 * panels, 6.0))
    axes = np.atleast_1d(axes)

    axes[0].imshow(
        np.where(inside, cur["lc"], 0),
        cmap=ListedColormap(LC_COLORS),
        vmin=-0.5,
        vmax=4.5,
        extent=extent,
        interpolation="nearest",
    )
    _overlay(axes[0], gdf)
    _style(axes[0], f"Land cover \u2014 dry season {year}", extent)
    axes[0].legend(
        handles=[
            Patch(facecolor=c, label=lbl)
            for c, lbl in zip(LC_COLORS[1:], LC_LABELS[1:], strict=True)
        ],
        loc="lower left",
        fontsize=6.5,
        framealpha=0.92,
        ncol=2,
    )

    if base is not None:
        from rasterio.transform import from_origin

        from .zonal import district_raster

        px_km2 = config.RESOLUTION**2 / 1e6
        x0, _y0, _x1, y1 = boundaries.bbox_utm()
        tr = from_origin(x0, y1, config.RESOLUTION, config.RESOLUTION)
        dmap, ids = district_raster(cur["lc"].shape, tr)
        gdf_idx = gdf.set_index("district_id")

        names, b0, b1 = [], [], []
        for idx, did in enumerate(ids, start=1):
            m = dmap == idx
            names.append(gdf_idx.loc[did, "name"])
            b0.append(float(((base["lc"] == 3) & m).sum() * px_km2))
            b1.append(float(((cur["lc"] == 3) & m).sum() * px_km2))

        ax = axes[1]
        y = np.arange(len(names))
        ax.barh(y - 0.19, b0, height=0.36, color="#8c8478", label=str(config.YEARS[0]))
        ax.barh(y + 0.19, b1, height=0.36, color="#b3452f", label=str(year))
        ax.set_yticks(y)
        ax.set_yticklabels(names, fontsize=8)
        ax.invert_yaxis()
        ax.set_xlabel("Built-up / bare area (km\u00b2)", fontsize=8)
        ax.set_title("Impervious area by district", loc="left")
        ax.grid(axis="x", alpha=0.25, lw=0.6)
        ax.set_axisbelow(True)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
        ax.legend(fontsize=8, loc="lower right")
        ax.set_xlim(0, max(b0 + b1) * 1.2)

    # Scale bar only on map panels: `_ticks` works in metres and would blow a
    # km2 bar chart's x-axis out to millions.
    _ticks(axes[0], extent)

    fig.suptitle(
        "Da Nang land cover \u00b7 Sentinel-2 20 m \u00b7 built/bare = NDBI>0 and NDVI<0.2\n"
        "'built-up' includes bare soil and construction sites \u2014 see README caveat",
        fontsize=9.5,
        x=0.008,
        ha="left",
        va="top",
        y=0.99,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.90))
    out = out or str(config.MAPS / f"landcover_{year}.png")
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def fig_index_panels(season: str = "dry", year: int = 2026, out: str | None = None) -> str | None:
    """NDVI / NDBI / NDWI side by side — the raw evidence behind the classes."""
    d = _read("s2", season, year)
    if d is None:
        return None
    extent, gdf = _grid()
    fig, axes = plt.subplots(1, 4, figsize=(19, 5.0))
    specs = [
        ("ndvi", "NDVI \u2014 vegetation", "YlGn", -0.1, 0.9),
        ("ndbi", "NDBI \u2014 built-up / bare", "YlOrBr", -0.5, 0.3),
        ("ndwi", "NDWI \u2014 fails on turbid water", "Blues", -0.8, 0.4),
        ("mndwi", "mNDWI \u2014 the water rule", "Blues", -0.8, 0.4),
    ]
    for ax, (band, title, cmap, lo, hi) in zip(axes, specs, strict=True):
        grid = np.where(_district_mask(d[band].shape), d[band], np.nan)
        im = ax.imshow(grid, cmap=cmap, vmin=lo, vmax=hi, extent=extent, interpolation="nearest")
        _overlay(ax, gdf, labels=False)
        _style(ax, title, extent)
        fig.colorbar(im, ax=ax, fraction=0.035, pad=0.01)
    _ticks(axes[0], extent)
    fig.suptitle(
        f"Sentinel-2 spectral indices \u00b7 {season} season {year} \u00b7 20 m median composite\n"
        "NDWI (green/NIR) and mNDWI (green/SWIR) agree on Sentinel-2, but on Landsat in the wet "
        "season NDWI drops to 164 km\u00b2 where mNDWI gives 350 \u2014 mNDWI is what the mask uses",
        fontsize=9.5,
        x=0.008,
        ha="left",
        va="top",
        y=0.99,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    out = out or str(config.MAPS / f"indices_{season}_{year}.png")
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def interactive(year: int = 2026, out: str | None = None) -> str | None:
    """Folium map with index overlays and district tooltips."""
    import folium
    from folium import raster_layers

    d = _read("s2", "dry", year)
    if d is None:
        return None

    gdf = boundaries.load()
    centroid = gdf.to_crs(4326).union_all().centroid
    m = folium.Map(location=[centroid.y, centroid.x], zoom_start=11, tiles=None, control_scale=True)

    folium.TileLayer(
        tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/"
        "MapServer/tile/{z}/{y}/{x}",
        attr="Esri World Imagery",
        name="Satellite (Esri)",
        max_zoom=18,
    ).add_to(m)
    folium.TileLayer("OpenStreetMap", name="OpenStreetMap").add_to(m)

    stats = _district_summary(year)
    for name, band, cmap, lo, hi in (
        ("NDVI (vegetation)", "ndvi", "YlGn", -0.1, 0.9),
        ("NDBI (built-up)", "ndbi", "YlOrBr", -0.5, 0.3),
        ("NDWI (water)", "ndwi", "Blues", -0.8, 0.4),
    ):
        png = config.MAPS / "thumbs" / f"_{band}_{year}.png"
        png.parent.mkdir(exist_ok=True)
        _colorise(d[band], cmap, lo, hi, png)
        raster_layers.ImageOverlay(
            image=str(png),
            bounds=[
                [gdf.total_bounds[1], gdf.total_bounds[0]],
                [gdf.total_bounds[3], gdf.total_bounds[2]],
            ],
            opacity=0.65,
            name=name,
        ).add_to(m)

    folium.GeoJson(
        json.loads(gdf.to_json()),
        name="Districts",
        style_function=lambda _: {
            "fillColor": "#000000",
            "fillOpacity": 0,
            "color": "#ffffff",
            "weight": 1.6,
        },
        tooltip=folium.GeoJsonTooltip(
            fields=["name", "area_km2"], aliases=["District", "Area (km²)"], sticky=False
        ),
    ).add_to(m)

    for _, row in stats.iterrows():
        if not np.isfinite(row.get("lst_mean_c", np.nan)):
            continue
        geom = gdf[gdf.district_id == row.district_id].to_crs(4326).geometry.iloc[0]
        pt = geom.representative_point()
        folium.CircleMarker(
            location=[pt.y, pt.x],
            radius=4,
            color="#ffffff",
            weight=1,
            fill=True,
            fill_color="#b3452f",
            fill_opacity=0.9,
            tooltip=f"{row['name']}: LST {row['lst_mean_c']:.1f} °C",
        ).add_to(m)

    folium.LayerControl(collapsed=False).add_to(m)
    out = out or str(config.MAPS / "interactive.html")
    m.save(out)
    return out


def _colorise(arr: np.ndarray, cmap: str, lo: float, hi: float, path) -> None:
    from PIL import Image

    cm = plt.get_cmap(cmap)
    norm = np.clip((arr - lo) / (hi - lo), 0, 1)
    rgba = (cm(norm) * 255).astype("uint8")
    rgba[~np.isfinite(arr), 3] = 0
    Image.fromarray(rgba, mode="RGBA").save(path)


def _district_summary(year: int) -> pd.DataFrame:

    p = config.STATS / "district_stats.csv"
    if not p.exists():
        return pd.DataFrame(columns=["district_id", "name", "lst_mean_c"])
    df = pd.read_csv(p)
    df = df[(df.year == year) & (df.season == "dry") & (df.sensor == "ls")]
    gdf = boundaries.load()[["district_id", "name"]]
    return gdf.merge(df, on="district_id", how="left")


def build_all() -> list[str]:
    made = []
    for fn in (
        fig_lst_comparison,
        fig_water_seasonality,
        fig_landcover,
        fig_index_panels,
        interactive,
    ):
        try:
            p = fn()
            if p:
                made.append(p)
        except Exception as exc:
            log_.error(
                f"{fn.__name__} failed: {type(exc).__name__}: {exc}",
                extra={"stage": "maps"},
                exc_info=True,
            )
    return made


def main() -> int:
    for p in build_all():
        print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
