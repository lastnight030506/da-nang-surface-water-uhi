"""Load boundaries and zonal statistics into PostGIS.

Uses SQLAlchemy Core with GeoAlchemy-free geometry handling: geometries are
sent as EWKT and cast by PostGIS. One dependency fewer, and the SQL stays
readable next to `sql/schema.sql`.
"""

from __future__ import annotations

import pandas as pd
from sqlalchemy import create_engine, text

from . import boundaries, config


def engine(url: str | None = None):
    return create_engine(url or config.DB_URL, future=True)


def apply_schema(eng) -> None:
    ddl = (config.ROOT / "sql" / "schema.sql").read_text()
    # Strip `--` comments before splitting on ';': the DDL comments contain
    # semicolons and naive splitting truncates the statement mid-string.
    stripped = "\n".join(ln.split("--", 1)[0] for ln in ddl.splitlines())
    with eng.begin() as conn:
        for statement in filter(None, (s.strip() for s in stripped.split(";"))):
            conn.execute(text(statement))


def load_districts(eng) -> int:
    gdf = boundaries.load()
    # Set-based upsert instead of TRUNCATE + one INSERT per row.
    #
    # `iterrows()` measured one round trip per district and TRUNCATE made a
    # re-run dependent on the whole load succeeding: a failure part way through
    # left the table empty. `district_id` is the primary key, so ON CONFLICT
    # makes a re-run idempotent and a partial failure leaves the previous rows
    # intact. Boundaries are re-derived from the shapefile, so a changed
    # geometry must overwrite the old one rather than be skipped.
    records = [
        {
            "district_id": row["district_id"],
            "name": row["name"],
            "parent": row["parent"],
            "area_km2": float(row["area_km2"]),
            "wkt": row.geometry.wkt,
        }
        for _, row in gdf.iterrows()
    ]
    if not records:
        return 0
    with eng.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO swuhi.districts
                    (district_id, name, parent, area_km2, geom)
                VALUES (
                    :district_id, :name, :parent, :area_km2,
                    ST_Multi(ST_GeomFromText(:wkt, 4326))
                )
                ON CONFLICT (district_id) DO UPDATE SET
                    name     = EXCLUDED.name,
                    parent   = EXCLUDED.parent,
                    area_km2 = EXCLUDED.area_km2,
                    geom     = EXCLUDED.geom
            """),
            records,
        )
    return len(records)


def load_composite_meta(eng) -> int:
    import json

    # `sensor` is stored short ('s2'/'ls') because it is part of the primary key
    # and joins the stats table. The lineage JSON carries the full STAC
    # collection id, so it is normalised here, before the INSERT: normalising
    # afterwards (as an UPDATE) would insert 'sentinel-2-l2a' as a *second* key
    # for a composite already stored as 's2' instead of conflicting with it.
    short = {"sentinel-2-l2a": "s2", "landsat-c2-l2": "ls"}
    rows = []
    for p in sorted(config.COMPOSITES.glob("*.json")):
        meta = json.loads(p.read_text())
        rows.append(
            {
                "season": meta["season"],
                "year": int(meta["year"]),
                "sensor": short.get(meta["sensor"], meta["sensor"]),
                "scene_count": int(meta["scene_count"]),
                "window_start": meta["window_start"],
                "window_end": meta["window_end"],
                "valid_frac": meta.get("valid_frac"),
            }
        )
    if not rows:
        return 0
    with eng.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO swuhi.composite_meta
                    (season, year, sensor, scene_count, window_start, window_end, valid_frac)
                VALUES (:season, :year, :sensor, :scene_count, :window_start, :window_end, :valid_frac)
                ON CONFLICT (season, year, sensor) DO UPDATE SET
                    scene_count  = EXCLUDED.scene_count,
                    window_start = EXCLUDED.window_start,
                    window_end   = EXCLUDED.window_end,
                    valid_frac   = EXCLUDED.valid_frac,
                    produced_at  = now()
            """),
            rows,
        )
    return len(rows)


def load_stats(eng, df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    cols = [
        "district_id",
        "season",
        "year",
        "sensor",
        "ndvi_mean",
        "ndbi_mean",
        "ndwi_mean",
        "lst_mean_c",
        "lst_p90_c",
        "water_km2",
        "veg_km2",
        "built_km2",
        "valid_frac",
    ]
    records = df[cols].replace({float("nan"): None}).to_dict("records")
    # Upsert on the declared primary key (district_id, season, year, sensor) so a
    # re-run refreshes the row instead of emptying the table first. The SET clause
    # is built from `cols` rather than repeated by hand, so it cannot drift from
    # the INSERT above it.
    key = ["district_id", "season", "year", "sensor"]
    updates = ",\n                    ".join(f"{c} = EXCLUDED.{c}" for c in cols if c not in key)
    with eng.begin() as conn:
        conn.execute(
            text(f"""
                INSERT INTO swuhi.district_stats
                    (district_id, season, year, sensor, ndvi_mean, ndbi_mean, ndwi_mean,
                     lst_mean_c, lst_p90_c, water_km2, veg_km2, built_km2, valid_frac)
                VALUES (:district_id, :season, :year, :sensor, :ndvi_mean, :ndbi_mean,
                        :ndwi_mean, :lst_mean_c, :lst_p90_c, :water_km2, :veg_km2,
                        :built_km2, :valid_frac)
                ON CONFLICT (district_id, season, year, sensor) DO UPDATE SET
                    {updates}
            """),
            records,
        )
    return len(records)


def verify(eng) -> pd.DataFrame:
    with eng.begin() as conn:
        return pd.read_sql(
            text("""
            SELECT d.name,
                   s.season,
                   s.year,
                   s.sensor,
                   round(s.water_km2::numeric, 2) AS water_km2,
                   round(s.veg_km2::numeric, 2)   AS veg_km2,
                   round(s.built_km2::numeric, 2) AS built_km2,
                   round(s.lst_p90_c::numeric, 1) AS lst_p90_c,
                   round(d.area_km2::numeric, 1)  AS district_km2,
                   ST_Area(d.geom::geography) / 1e6 AS area_from_geom_km2
            FROM swuhi.district_stats s
            JOIN swuhi.districts d USING (district_id)
            WHERE s.year = 2026
            ORDER BY s.sensor, s.season, d.name
        """),
            conn,
        )


def run() -> dict:
    eng = engine()
    apply_schema(eng)
    n_dist = load_districts(eng)
    n_meta = load_composite_meta(eng)
    stats = config.STATS / "district_stats.csv"
    n_stats = load_stats(eng, pd.read_csv(stats) if stats.exists() else pd.DataFrame())
    return {"districts": n_dist, "composites": n_meta, "stat_rows": n_stats}


if __name__ == "__main__":
    print(run())
