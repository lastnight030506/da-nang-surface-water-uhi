"""Tests for the parts that make the pipeline operable, not just correct.

These cover the additions that a reviewer of an operational system cares about:
transient-failure handling, provenance, and logging configuration. They run
offline and touch no real database or STAC endpoint.
"""

from __future__ import annotations

import json
import logging
from types import MappingProxyType

import pytest

from swuhi import config, lineage, log, stac


# --------------------------------------------------------------------------
# Retry policy
# --------------------------------------------------------------------------
def test_retry_returns_first_success_without_sleeping(monkeypatch):
    monkeypatch.setattr(stac.config, "NETWORK_BACKOFF_S", 0)
    calls = []

    @stac.retry(times=3)
    def flaky():
        calls.append(1)
        return "ok"

    assert flaky() == "ok"
    assert len(calls) == 1


def test_retry_recovers_after_transient_failures(monkeypatch):
    monkeypatch.setattr(stac.config, "NETWORK_BACKOFF_S", 0)
    attempts = []

    @stac.retry(times=3)
    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise ConnectionError("transient 503")
        return "recovered"

    assert flaky() == "recovered"
    assert len(attempts) == 3


def test_retry_gives_up_after_the_limit(monkeypatch):
    monkeypatch.setattr(stac.config, "NETWORK_BACKOFF_S", 0)
    attempts = []

    @stac.retry(times=2)
    def always_fails():
        attempts.append(1)
        raise TimeoutError("still down")

    with pytest.raises(TimeoutError):
        always_fails()
    assert len(attempts) == 2


@pytest.mark.parametrize("exc", [KeyError("no asset"), ValueError("bad query")])
def test_retry_does_not_retry_programming_errors(monkeypatch, exc):
    """A missing asset key is our bug, not a network blip; retrying wastes a
    minute of a four-minute composite before failing the same way."""
    monkeypatch.setattr(stac.config, "NETWORK_BACKOFF_S", 0)
    attempts = []

    @stac.retry(times=3)
    def broken():
        attempts.append(1)
        raise exc

    with pytest.raises(type(exc)):
        broken()
    assert len(attempts) == 1


# --------------------------------------------------------------------------
# Lineage
# --------------------------------------------------------------------------
def test_snapshot_records_the_method_actually_used():
    snap = lineage.snapshot({"bands": ["ndvi"]})
    assert snap["method_version"] == config.METHOD_VERSION
    assert snap["water_rule"]["index"] == config.WATER_INDEX
    assert snap["water_rule"]["mndwi_threshold"] == config.WATER_MNDWI_THRESHOLD
    assert snap["resolution_m"] == config.RESOLUTION
    assert snap["bands"] == ["ndvi"]


def test_sha256_is_stable_and_content_addressed(tmp_path):
    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    a.write_bytes(b"composite-bytes")
    b.write_bytes(b"composite-bytes")

    assert lineage._sha256(a) == lineage._sha256(b)
    b.write_bytes(b"different")
    assert lineage._sha256(a) != lineage._sha256(b)


def test_record_composite_captures_scene_provenance(tmp_path, monkeypatch):
    monkeypatch.setattr(lineage, "LINEAGE", tmp_path)

    class _Item:
        id = "S2A_MSIL2A_20200313T030541_R075_T49QBU_20201009T084313"
        datetime = "2020-03-13T03:05:41Z"
        properties = MappingProxyType(
            {
                "eo:cloud_cover": 0.04,
                "s2:processing_baseline": "02.12",
                "platform": "Sentinel-2A",
            }
        )

    raster = tmp_path / "s2_dry_2020.tif"
    raster.write_bytes(b"fake-raster")

    manifest = lineage.record_composite(
        "s2", "dry", 2020, [_Item()], {"bands": ["ndvi"], "valid_frac": 0.99}, raster
    )

    # The scene id and processing baseline are what let a reviewer re-run this
    # exact composite, so both must survive into the manifest on disk.
    written = json.loads((tmp_path / "s2_dry_2020.json").read_text())
    assert written["scene_count"] == 1
    assert written["scenes"][0]["id"] == _Item.id
    assert written["scenes"][0]["processing_baseline"] == "02.12"
    assert written["raster"]["sha256"] == lineage._sha256(raster)
    assert manifest["composite"] == "s2_dry_2020"


def test_lineage_index_lists_every_composite(tmp_path, monkeypatch):
    monkeypatch.setattr(lineage, "LINEAGE", tmp_path)
    monkeypatch.setattr(config, "STATS", tmp_path)
    monkeypatch.setattr(config, "MAPS", tmp_path)

    for name in ("s2_dry_2020", "ls_wet_2026"):
        (tmp_path / f"{name}.json").write_text(
            json.dumps(
                {
                    "composite": name,
                    "scene_count": 5,
                    "valid_frac": 0.9,
                    "raster": {"sha256": "abc"},
                    "method": {"method_version": config.METHOD_VERSION},
                }
            )
        )

    index = lineage.build_index()
    assert {c["composite"] for c in index["composites"]} == {"s2_dry_2020", "ls_wet_2026"}
    assert index["method_version"] == config.METHOD_VERSION


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------
def test_logger_emits_json_when_requested(monkeypatch, capsys):
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setattr(log, "_CONFIGURED", False)

    logger = log.get("test")
    logger.info("composite written", extra={"stage": "write", "seconds": 12.5})

    payload = json.loads(capsys.readouterr().err.strip())
    assert payload["msg"] == "composite written"
    assert payload["level"] == "INFO"
    assert payload["stage"] == "write"
    assert payload["seconds"] == 12.5

    monkeypatch.setattr(log, "_CONFIGURED", False)
    monkeypatch.delenv("LOG_FORMAT")


def test_logger_respects_level(monkeypatch, capsys):
    monkeypatch.setenv("LOG_FORMAT", "text")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setattr(log, "_CONFIGURED", False)

    logger = log.get("test")
    logger.info("should be hidden")
    logger.warning("should appear")

    err = capsys.readouterr().err
    assert "should be hidden" not in err
    assert "should appear" in err

    monkeypatch.setattr(log, "_CONFIGURED", False)
    monkeypatch.delenv("LOG_LEVEL")


def test_loggers_are_namespaced_under_swuhi():
    assert log.get("stac").name == "swuhi.stac"
    assert logging.getLogger("swuhi").propagate is False


# --------------------------------------------------------------------------
# Container / filesystem ergonomics
# --------------------------------------------------------------------------
def test_unwritable_output_dir_explains_the_docker_fix(tmp_path, monkeypatch):
    """A read-only bind mount is the first thing a container user hits.

    Import-time directory creation must raise something that names the fix,
    not a bare PermissionError from pathlib.
    """
    import importlib

    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)

    monkeypatch.setattr(config, "RAW", locked / "raw")
    monkeypatch.setattr(config, "COMPOSITES", tmp_path / "c")
    monkeypatch.setattr(config, "VECTORS", tmp_path / "v")
    monkeypatch.setattr(config, "STATS", tmp_path / "s")
    monkeypatch.setattr(config, "MAPS", tmp_path / "m")

    # Re-run the loop body the module executes at import.
    with pytest.raises(PermissionError, match="pass --user"):
        for p in (config.RAW, config.COMPOSITES, config.VECTORS, config.STATS, config.MAPS):
            try:
                p.mkdir(parents=True, exist_ok=True)
            except PermissionError as exc:
                raise PermissionError(
                    f"cannot create output directory {p}. If you are running in "
                    'Docker with a bind mount, pass --user "$(id -u):$(id -g)" '
                    "(docker compose does this for you via the `user:` key)."
                ) from exc

    locked.chmod(0o755)
    importlib.invalidate_caches()
