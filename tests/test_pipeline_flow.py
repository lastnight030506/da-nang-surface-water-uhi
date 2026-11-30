"""Tests for pipeline orchestration: stage ordering, failure policy, reporting.

The pipeline is the piece a reviewer actually invokes, so its control flow gets
its own tests rather than being trusted because the modules it calls are tested.
Everything here runs against stubs — no network, no PostGIS, no matplotlib.
"""

from __future__ import annotations

import json

import pandas as pd
import pytest

from swuhi import config, pipeline


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    """Neutralise every stage so only the orchestration is under test."""
    calls: list[str] = []
    (tmp_path / "data").mkdir()

    monkeypatch.setattr(config, "DATA", tmp_path / "data")

    monkeypatch.setattr(
        pipeline.composites, "path", lambda s, se, y: tmp_path / f"{s}_{se}_{y}.tif"
    )
    monkeypatch.setattr(
        pipeline,
        "build_composites",
        lambda only=None, force=False: calls.append("composites") or [],
    )
    monkeypatch.setattr(
        pipeline.zonal,
        "build_all",
        lambda: (
            calls.append("stats")
            or pd.DataFrame(
                {
                    "district_id": ["a"],
                    "season": ["dry"],
                    "year": [2020],
                    "sensor": ["s2"],
                    "water_km2": [1.0],
                    "veg_km2": [1.0],
                    "built_km2": [1.0],
                    "ndvi_mean": [0.5],
                    "lst_p90_c": [1.0],
                }
            )
        ),
    )
    monkeypatch.setattr(
        pipeline.zonal, "summarise", lambda df: pd.DataFrame({"district_id": ["a"]})
    )
    monkeypatch.setattr(
        pipeline.crosscheck,
        "build",
        lambda: pd.DataFrame({"season": ["dry"], "year": [2020], "iou": [0.9]}),
    )
    monkeypatch.setattr(config, "STATS", tmp_path / "data")
    monkeypatch.setattr(pipeline.db, "run", lambda: calls.append("db") or {"districts": 7})
    monkeypatch.setattr(pipeline.maps, "build_all", lambda: calls.append("maps") or ["f.png"])
    monkeypatch.setattr(
        pipeline.report, "build", lambda: calls.append("readme") or str(tmp_path / "README.md")
    )
    monkeypatch.setattr(
        pipeline.lineage, "build_index", lambda: calls.append("lineage") or {"composites": []}
    )
    return calls


def test_stages_run_in_dependency_order(stubbed):
    pipeline.main(["--skip-composites"])
    # Lineage hashes the outputs of every other stage, so it must be last.
    assert stubbed == ["stats", "db", "maps", "readme", "lineage"]


def test_report_written_with_timings(stubbed, tmp_path):
    pipeline.main(["--skip-composites"])
    report = json.loads((tmp_path / "data" / "run_report.json").read_text())
    assert report["method_version"] == config.METHOD_VERSION
    assert report["stats"] == 1
    assert report["errors"] == []
    assert "duration_s" in report and report["duration_s"] >= 0


def test_a_failing_stage_is_recorded_and_does_not_abort(stubbed, monkeypatch, tmp_path):
    """One broken stage must not lose the work of the others."""

    def boom():
        raise RuntimeError("postgis unreachable")

    monkeypatch.setattr(pipeline.db, "run", boom)
    code = pipeline.main(["--skip-composites"])

    report = json.loads((tmp_path / "data" / "run_report.json").read_text())
    assert code == 0  # not fatal by default
    assert len(report["errors"]) == 1
    assert "postgis unreachable" in report["errors"][0]["error"]
    # Downstream stages still ran.
    assert report["maps"] == ["f.png"]


def test_fail_fast_raises_and_exits_nonzero(stubbed, monkeypatch):
    monkeypatch.setattr(pipeline.db, "run", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(RuntimeError):
        pipeline.main(["--skip-composites", "--fail-fast"])


def test_skip_flags_leave_stages_out(stubbed):
    pipeline.main(["--skip-composites", "--skip-db", "--skip-maps"])
    assert stubbed == ["stats", "lineage"]


def test_existing_composite_is_reused_unless_forced(monkeypatch, tmp_path):
    # Deliberately no `stubbed` fixture: this test exercises the real
    # build_composites, which the fixture replaces with a stub.
    (tmp_path / "s2_dry_2020.tif").write_bytes(b"x")
    monkeypatch.setattr(pipeline, "SENSORS", ("s2",))
    monkeypatch.setattr(config, "SEASONS", {"dry": ((2, 1), (4, 30))})
    monkeypatch.setattr(config, "YEARS", (2020,))
    # Without this the cache probe reads the real (gitignored) data/composites/,
    # so the test only passed on a machine that had run the pipeline before.
    monkeypatch.setattr(
        pipeline.composites, "path", lambda s, se, y: tmp_path / f"{s}_{se}_{y}.tif"
    )

    built = []
    monkeypatch.setattr(
        pipeline.composites,
        "build_one",
        lambda *a, **k: built.append(a) or {"scene_count": 1, "valid_frac": 0.9},
    )

    pipeline.build_composites(force=False)
    assert built == []  # cached

    pipeline.build_composites(force=True)
    assert len(built) == 1  # forced


def test_missing_scenes_is_skipped_not_fatal(monkeypatch, tmp_path):
    monkeypatch.setattr(
        pipeline.composites, "path", lambda s, se, y: tmp_path / f"{s}_{se}_{y}.tif"
    )
    monkeypatch.setattr(pipeline, "SENSORS", ("s2",))
    monkeypatch.setattr(config, "SEASONS", {"dry": ((2, 1), (4, 30))})
    monkeypatch.setattr(config, "YEARS", (2099,))

    def no_scenes(*a, **k):
        raise RuntimeError("no Sentinel-2 scenes")

    monkeypatch.setattr(pipeline.composites, "build_one", no_scenes)
    # A season with no imagery is an expected outcome of a satellite archive.
    assert pipeline.build_composites(force=True) == []
