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
    with eng.begin() as conn:
        conn.execute(text("TRUNCATE swuhi.districts CASCADE"))
        for _, row in gdf.iterrows():
            conn.execute(
                text("""
                    INSERT INTO swuhi.districts
                        (district_id, name, parent, area_km2, geom)
                    VALUES (
                        :district_id, :name, :parent, :area_km2,
                        ST_Multi(ST_GeomFromText(:wkt, 4326))
                    )
                """),
                {
                    "district_id": row["district_id"],
                    "name": row["name"],
                    "parent": row["parent"],
                    "area_km2": float(row["area_km2"]),
                    "wkt": row.geometry.wkt,
                },
            )
    return len(gdf)


def load_composite_meta(eng) -> int:
    import json

    rows = []
    for p in sorted(config.COMPOSITES.glob("*.json")):
        meta = json.loads(p.read_text())
        rows.append(
            {
                "season": meta["season"],
                "year": int(meta["year"]),
                "sensor": meta["sensor"],
                "scene_count": int(meta["scene_count"]),
                "window_start": meta["window_start"],
                "window_end": meta["window_end"],
                "valid_frac": meta.get("valid_frac"),
            }
        )
    if not rows:
        return 0
    with eng.begin() as conn:
        conn.execute(text("TRUNCATE swuhi.composite_meta"))
        conn.execute(
            text("""
                INSERT INTO swuhi.composite_meta
                    (season, year, sensor, scene_count, window_start, window_end, valid_frac)
                VALUES (:season, :year, :sensor, :scene_count, :window_start, :window_end, :valid_frac)
            """),
            rows,
        )
        # `sensor` is stored as the STAC collection id; keep the short form for joins.
        conn.execute(
            text("""
            UPDATE swuhi.composite_meta SET sensor = CASE
                WHEN sensor = 'sentinel-2-l2a' THEN 's2'
                WHEN sensor = 'landsat-c2-l2' THEN 'ls'
                ELSE sensor END
        """)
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
    with eng.begin() as conn:
        conn.execute(text("TRUNCATE swuhi.district_stats"))
        conn.execute(
            text("""
                INSERT INTO swuhi.district_stats
                    (district_id, season, year, sensor, ndvi_mean, ndbi_mean, ndwi_mean,
                     lst_mean_c, lst_p90_c, water_km2, veg_km2, built_km2, valid_frac)
                VALUES (:district_id, :season, :year, :sensor, :ndvi_mean, :ndbi_mean,
                        :ndwi_mean, :lst_mean_c, :lst_p90_c, :water_km2, :veg_km2,
                        :built_km2, :valid_frac)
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
