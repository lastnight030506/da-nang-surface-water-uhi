"""PostGIS schema tests.

Two things are worth testing here and one is not. The DDL has to apply cleanly,
the analytical views have to return the right *numbers*, and the constraints have
to reject data that would silently corrupt a later measurement — a self-
intersecting polygon, an index outside [-1, 1], a class area that is negative.

These need a live PostGIS. `SWUHI_TEST_DB_URL` points at one; when it is absent
the module skips rather than failing, so `make test` stays runnable without
Docker while CI (which starts the service) exercises the real thing.
"""

from __future__ import annotations

import os

import pandas as pd
import pytest
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.skipif(
    not os.environ.get("SWUHI_TEST_DB_URL"),
    reason="set SWUHI_TEST_DB_URL to run the PostGIS schema tests",
)

URL = os.environ.get("SWUHI_TEST_DB_URL", "")


@pytest.fixture(scope="module")
def eng():
    engine = create_engine(URL, future=True)
    from swuhi import db

    db.apply_schema(engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def loaded(eng):
    """A district plus stats for both years, so the views have data to compare."""
    from swuhi import db

    db.load_districts(eng)
    # db.load_stats selects a fixed column list, so every column has to be
    # present even when the value is irrelevant to the view under test.
    def row(district, year, sensor, *, ndvi, water, veg, built, lst_mean, lst_p90, vf):
        return {
            "district_id": district,
            "season": "dry",
            "year": year,
            "sensor": sensor,
            "ndvi_mean": ndvi,
            "ndbi_mean": 0.1,
            "ndwi_mean": -0.2,
            "lst_mean_c": lst_mean,
            "lst_p90_c": lst_p90,
            "water_km2": water,
            "veg_km2": veg,
            "built_km2": built,
            "valid_frac": vf,
        }

    stats = pd.DataFrame(
        [
            row("cam_le", 2020, "s2", ndvi=0.42, water=2.0, veg=5.0, built=12.0,
                lst_mean=38.0, lst_p90=42.0, vf=0.95),
            row("cam_le", 2026, "s2", ndvi=0.38, water=1.5, veg=4.0, built=15.0,
                lst_mean=40.0, lst_p90=44.0, vf=0.95),
            row("cam_le", 2020, "ls", ndvi=0.40, water=1.8, veg=4.8, built=12.2,
                lst_mean=38.4, lst_p90=42.4, vf=0.9),
            row("cam_le", 2026, "ls", ndvi=0.36, water=1.6, veg=4.1, built=15.1,
                lst_mean=40.9, lst_p90=44.8, vf=0.9),
        ]
    )
    db.load_stats(eng, stats)
    return eng


def test_schema_applies_and_is_idempotent(eng):
    from swuhi import db

    db.apply_schema(eng)  # a second application must not raise
    with eng.begin() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'swuhi'"
                )
            )
        }
    assert {"districts", "composite_meta", "district_stats"} <= tables


def test_lst_delta_view_subtracts_2026_from_2020(loaded):
    """The headline number: +2.4 °C on lst_p90, dry season, Landsat."""
    with loaded.begin() as conn:
        row = conn.execute(
            text(
                "SELECT lst_p90_c_2020, lst_p90_c_2026, lst_p90_delta_c "
                "FROM swuhi.v_lst_delta_dry "
                "WHERE district_id = 'cam_le' AND sensor = 'ls'"
            )
        ).fetchone()
    assert row is not None
    assert float(row[0]) == pytest.approx(42.4)
    assert float(row[1]) == pytest.approx(44.8)
    assert float(row[2]) == pytest.approx(2.4)


def test_lst_delta_view_does_not_invent_a_delta_without_both_years(loaded):
    """A missing 2026 row must surface as null, not as a zero change."""
    with loaded.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM swuhi.district_stats "
                "WHERE district_id = 'cam_le' AND year = 2026 AND sensor = 'ls'"
            )
        )
        row = conn.execute(
            text(
                "SELECT lst_p90_delta_c, has_both_years FROM swuhi.v_lst_delta_dry "
                "WHERE district_id = 'cam_le' AND sensor = 'ls'"
            )
        ).fetchone()
        conn.execute(
            text(
                "INSERT INTO swuhi.district_stats "
                "(district_id, season, year, sensor, water_km2, lst_p90_c, valid_frac) "
                "VALUES ('cam_le','dry',2026,'ls',1.6,44.8,0.9)"
            )
        )
    assert row[0] is None
    assert row[1] is False


def test_cross_sensor_ratio_uses_s2_as_the_denominator(loaded):
    with loaded.begin() as conn:
        row = conn.execute(
            text(
                "SELECT s2_water_km2, ls_water_km2, ls_over_s2_ratio "
                "FROM swuhi.v_cross_sensor_agreement "
                "WHERE season = 'dry' AND year = 2020"
            )
        ).fetchone()
    assert float(row[0]) == pytest.approx(2.0)
    assert float(row[1]) == pytest.approx(1.8)
    assert float(row[2]) == pytest.approx(0.9)


def test_cross_sensor_ratio_is_null_rather_than_a_division_by_zero(loaded):
    with loaded.begin() as conn:
        conn.execute(
            text(
                "UPDATE swuhi.district_stats SET water_km2 = 0 "
                "WHERE district_id = 'cam_le' AND year = 2020 AND sensor = 's2'"
            )
        )
        ratio = conn.execute(
            text(
                "SELECT ls_over_s2_ratio FROM swuhi.v_cross_sensor_agreement "
                "WHERE season = 'dry' AND year = 2020"
            )
        ).fetchone()[0]
        conn.execute(
            text(
                "UPDATE swuhi.district_stats SET water_km2 = 2.0 "
                "WHERE district_id = 'cam_le' AND year = 2020 AND sensor = 's2'"
            )
        )
    assert ratio is None


@pytest.mark.parametrize(
    ("label", "sql"),
    [
        (
            "self-intersecting geometry",
            "INSERT INTO swuhi.districts VALUES ('bad', 'Bad', 'x', 1.0, "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,1 1,1 0,0 1,0 0))', 4326)))",
        ),
        (
            "empty geometry",
            "INSERT INTO swuhi.districts VALUES ('empty', 'E', 'x', 1.0, "
            "ST_Multi(ST_GeomFromText('POLYGON EMPTY', 4326)))",
        ),
        (
            "NDVI above 1",
            "INSERT INTO swuhi.district_stats "
            "(district_id, season, year, sensor, ndvi_mean) "
            "VALUES ('cam_le', 'dry', 2020, 's2', 1.7)",
        ),
        (
            "unrecognised season",
            "INSERT INTO swuhi.district_stats (district_id, season, year, sensor) "
            "VALUES ('cam_le', 'monsoon', 2020, 's2')",
        ),
        (
            "negative class area",
            "INSERT INTO swuhi.district_stats "
            "(district_id, season, year, sensor, water_km2) "
            "VALUES ('cam_le', 'dry', 2020, 's2', -5)",
        ),
        (
            "valid_frac above 1",
            "INSERT INTO swuhi.district_stats "
            "(district_id, season, year, sensor, valid_frac) "
            "VALUES ('cam_le', 'dry', 2020, 's2', 1.5)",
        ),
        (
            "stats row with no district",
            "INSERT INTO swuhi.district_stats (district_id, season, year, sensor) "
            "VALUES ('nowhere', 'dry', 2020, 's2')",
        ),
        (
            "unknown sensor",
            "INSERT INTO swuhi.composite_meta VALUES "
            "('dry', 2020, 'sentinel-9', 3, '2020-01-01', '2020-03-01', 0.9, now())",
        ),
        (
            "reversed composite window",
            "INSERT INTO swuhi.composite_meta VALUES "
            "('dry', 2021, 's2', 3, '2021-03-01', '2021-01-01', 0.9, now())",
        ),
    ],
)
def test_constraint_rejects_bad_row(loaded, label, sql):
    """A rejected load beats a plausible number computed from a bad row."""
    from sqlalchemy.exc import SQLAlchemyError

    with pytest.raises(SQLAlchemyError), loaded.begin() as conn:
        conn.execute(text(sql))
