"""Offline tests for the DB payload builders.

The SQL itself is exercised in `test_schema_views.py` against a live PostGIS. What
is tested here can be checked without one: the row dicts that feed the upserts,
which is where a silent bug would do the most damage. A `sensor` key that is not
normalised, or a NaN that reaches Postgres as the string "nan", corrupts the
composite key rather than failing loudly.
"""

from __future__ import annotations

import json

import pandas as pd

from swuhi import config, db


class _FakeConn:
    """Captures the statement and params, without a database."""

    def __init__(self, sink):
        self.sink = sink

    def execute(self, statement, params=None):
        self.sink.append((str(statement), params))
        return None


class _FakeEngine:
    def __init__(self, sink=None):
        self.sink = sink if sink is not None else []

    def begin(self):
        engine = self

        class _Ctx:
            def __enter__(self):
                return _FakeConn(engine.sink)

            def __exit__(self, *exc):
                return False

        return _Ctx()


# ---------------------------------------------------------------------------
# load_composite_meta
# ---------------------------------------------------------------------------
def test_composite_meta_normalises_the_stac_sensor_id_before_insert(monkeypatch, tmp_path):
    """The sensor is part of the primary key, so it must be short at INSERT time.

    Normalising after the insert (as an UPDATE) would add 'sentinel-2-l2a' as a
    second key for a composite already stored as 's2'.
    """
    meta = {
        "season": "dry",
        "year": 2020,
        "sensor": "sentinel-2-l2a",
        "scene_count": 4,
        "window_start": "2020-01-01",
        "window_end": "2020-03-31",
        "valid_frac": 0.91,
    }
    (tmp_path / "s2_dry_2020.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(config, "COMPOSITES", tmp_path)

    engine = _FakeEngine()
    assert db.load_composite_meta(engine) == 1
    _statement, params = engine.sink[0]
    assert params[0]["sensor"] == "s2"


def test_composite_meta_normalises_landsat_too(monkeypatch, tmp_path):
    meta = {
        "season": "wet",
        "year": 2026,
        "sensor": "landsat-c2-l2",
        "scene_count": 2,
        "window_start": "2026-06-01",
        "window_end": "2026-09-30",
    }
    (tmp_path / "ls_wet_2026.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(config, "COMPOSITES", tmp_path)

    engine = _FakeEngine()
    db.load_composite_meta(engine)
    _statement, params = engine.sink[0]
    assert params[0]["sensor"] == "ls"
    # An absent valid_frac must stay None, never become the string "None".
    assert params[0]["valid_frac"] is None


def test_composite_meta_coerces_year_and_scene_count(monkeypatch, tmp_path):
    meta = {
        "season": "dry",
        "year": "2020",
        "sensor": "s2",
        "scene_count": "3",
        "window_start": "2020-01-01",
        "window_end": "2020-03-31",
    }
    (tmp_path / "s2_dry_2020.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(config, "COMPOSITES", tmp_path)

    engine = _FakeEngine()
    db.load_composite_meta(engine)
    _statement, params = engine.sink[0]
    assert params[0]["year"] == 2020
    assert isinstance(params[0]["year"], int)
    assert params[0]["scene_count"] == 3


def test_composite_meta_returns_zero_and_skips_sql_with_no_files(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "COMPOSITES", tmp_path)
    engine = _FakeEngine()
    assert db.load_composite_meta(engine) == 0
    assert engine.sink == []


def test_composite_meta_upserts_on_the_declared_key(monkeypatch, tmp_path):
    meta = {
        "season": "dry",
        "year": 2020,
        "sensor": "s2",
        "scene_count": 1,
        "window_start": "2020-01-01",
        "window_end": "2020-03-31",
    }
    (tmp_path / "s2_dry_2020.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(config, "COMPOSITES", tmp_path)

    engine = _FakeEngine()
    db.load_composite_meta(engine)
    statement, _params = engine.sink[0]
    assert "ON CONFLICT (season, year, sensor) DO UPDATE" in statement
    assert "TRUNCATE" not in statement.upper()


# ---------------------------------------------------------------------------
# load_stats
# ---------------------------------------------------------------------------
def _stats_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "district_id": "cam_le",
                "season": "dry",
                "year": 2020,
                "sensor": "s2",
                "ndvi_mean": 0.4,
                "ndbi_mean": 0.1,
                "ndwi_mean": -0.2,
                "lst_mean_c": float("nan"),
                "lst_p90_c": float("nan"),
                "water_km2": 2.0,
                "veg_km2": 5.0,
                "built_km2": 12.0,
                "valid_frac": 0.95,
            }
        ]
    )


def test_stats_replaces_nan_with_none():
    """NaN is not valid SQL; passing it through stores garbage or crashes."""
    engine = _FakeEngine()
    db.load_stats(engine, _stats_frame())
    _statement, records = engine.sink[0]
    assert records[0]["lst_mean_c"] is None
    assert records[0]["lst_p90_c"] is None
    # A real value must survive.
    assert records[0]["water_km2"] == 2.0


def test_stats_upserts_and_builds_the_set_clause_from_the_columns():
    engine = _FakeEngine()
    db.load_stats(engine, _stats_frame())
    statement, _records = engine.sink[0]
    assert "ON CONFLICT (district_id, season, year, sensor) DO UPDATE" in statement
    # Every non-key column must be updatable, or a re-run keeps the stale value.
    for column in ("ndvi_mean", "water_km2", "valid_frac"):
        assert f"{column} = EXCLUDED.{column}" in statement
    # Key columns must not appear in the SET clause.
    for key in ("district_id", "season", "year", "sensor"):
        assert f"{key} = EXCLUDED.{key}" not in statement


def test_stats_empty_frame_writes_nothing():
    engine = _FakeEngine()
    assert db.load_stats(engine, pd.DataFrame()) == 0
    assert engine.sink == []


def test_stats_never_truncates():
    engine = _FakeEngine()
    db.load_stats(engine, _stats_frame())
    statement, _records = engine.sink[0]
    assert "TRUNCATE" not in statement.upper()


def test_stats_returns_the_row_count():
    engine = _FakeEngine()
    frame = pd.concat([_stats_frame(), _stats_frame()], ignore_index=True)
    frame.loc[1, "sensor"] = "ls"
    assert db.load_stats(engine, frame) == 2


# ---------------------------------------------------------------------------
# load_districts
# ---------------------------------------------------------------------------
def test_districts_upserts_on_district_id(monkeypatch):
    engine = _FakeEngine()
    db.load_districts(engine)
    statement, records = engine.sink[0]
    assert "ON CONFLICT (district_id) DO UPDATE" in statement
    assert "TRUNCATE" not in statement.upper()
    assert len(records) > 0
    assert all("wkt" in record for record in records)


def test_run_reports_the_three_counts(monkeypatch, tmp_path):
    """`run()` is the entry point the pipeline calls; its shape is a contract."""
    monkeypatch.setattr(db, "engine", lambda: _FakeEngine())
    monkeypatch.setattr(db, "apply_schema", lambda engine: None)
    monkeypatch.setattr(db, "load_districts", lambda engine: 7)
    monkeypatch.setattr(db, "load_composite_meta", lambda engine: 2)
    monkeypatch.setattr(db, "load_stats", lambda engine, frame: 56)
    stats = tmp_path / "district_stats.csv"
    _stats_frame().to_csv(stats, index=False)
    monkeypatch.setattr(config, "STATS", tmp_path)

    assert db.run() == {"districts": 7, "composites": 2, "stat_rows": 56}


def test_run_tolerates_a_missing_stats_file(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "engine", lambda: _FakeEngine())
    monkeypatch.setattr(db, "apply_schema", lambda engine: None)
    monkeypatch.setattr(db, "load_districts", lambda engine: 7)
    monkeypatch.setattr(db, "load_composite_meta", lambda engine: 0)
    monkeypatch.setattr(db, "load_stats", lambda engine, frame: 0)
    monkeypatch.setattr(config, "STATS", tmp_path)

    assert db.run()["stat_rows"] == 0
