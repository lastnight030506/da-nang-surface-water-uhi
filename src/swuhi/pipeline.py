"""Pipeline entry point: composites -> stats -> cross-check -> PostGIS -> maps -> README.

    swuhi                          # or: python -m swuhi.pipeline
    swuhi --only s2_dry_2020       # one composite
    swuhi --skip-composites        # re-derive tables and figures from rasters on disk

Stages are independent and resumable: a composite already on disk is reused
unless `--force` is given, so an interrupted run costs only the stage it was in.
Every stage logs structured progress to stderr and appends to `run_report.json`.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from . import composites, config, crosscheck, db, lineage, log, maps, report, zonal

log_ = log.get("pipeline")

SENSORS = ("s2", "ls")


def composite_key(sensor: str, season: str, year: int) -> str:
    return f"{sensor}_{season}_{year}"


def build_composites(only: set[str] | None = None, force: bool = False) -> list[dict]:
    built = []
    for sensor in SENSORS:
        for season in config.SEASONS:
            for year in config.YEARS:
                key = composite_key(sensor, season, year)
                if only and key not in only:
                    continue

                out = composites.path(sensor, season, year)
                if out.exists() and not force:
                    log_.info(
                        "cached, skipping",
                        extra={
                            "stage": "composites",
                            "sensor": sensor,
                            "season": season,
                            "year": year,
                        },
                    )
                    continue

                t0 = time.time()
                try:
                    meta = composites.build_one(sensor, season, year)
                except RuntimeError as exc:
                    # No scenes for this window is an expected outcome, not a crash.
                    log_.warning(
                        f"skipped: {exc}",
                        extra={
                            "stage": "composites",
                            "sensor": sensor,
                            "season": season,
                            "year": year,
                        },
                    )
                    continue

                meta["seconds"] = round(time.time() - t0, 1)
                built.append(meta)
                log_.info(
                    f"{meta['scene_count']} scenes, valid {meta['valid_frac']:.3f}, "
                    f"{meta['seconds']:.0f}s",
                    extra={
                        "stage": "composites",
                        "sensor": sensor,
                        "season": season,
                        "year": year,
                        "seconds": meta["seconds"],
                    },
                )
    return built


def run_stats() -> int:
    stats = zonal.build_all()
    if stats.empty:
        log_.warning("no composites found; statistics table is empty", extra={"stage": "stats"})
        return 0

    zonal.summarise(stats).to_csv(config.STATS / "change_2020_2026.csv", index=False)
    log_.info(f"{len(stats)} district rows", extra={"stage": "stats"})

    xcheck = crosscheck.build()
    if not xcheck.empty:
        worst = xcheck.loc[xcheck.iou.idxmin()]
        log_.info(
            f"{len(xcheck)} season/year pairs; worst cross-sensor IoU "
            f"{worst.iou:.2f} ({worst.season} {int(worst.year)})",
            extra={"stage": "crosscheck"},
        )

    # Parquet mirrors go beside the CSV/GeoJSON outputs, never replacing them:
    # `docs/PIPELINE_CONTRACT.md` promises those filenames to existing consumers.
    written = write_parquet_mirrors()
    if written:
        log_.info(
            f"{len(written)} parquet file(s)",
            extra={"stage": "parquet", "files": len(written)},
        )
    return len(stats)


def write_parquet_mirrors() -> list[Path]:
    """Write the Parquet/GeoParquet view of the outputs already on disk.

    Kept separate from `run_stats` so a Parquet failure cannot be confused with
    a statistics failure: the tables exist either way, and the caller reports it
    as its own stage error.
    """
    from . import boundaries, parquet

    written = [parquet.export_vectors(boundaries.load(), config.VECTORS)]
    for name in ("district_stats", "change_2020_2026", "cross_sensor"):
        path = config.STATS / f"{name}.csv"
        if path.exists():
            frame = pd.read_csv(path)
            if not frame.empty:
                written.append(parquet.export_table(frame, config.STATS, name))
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="swuhi",
        description="Da Nang surface-water and urban-heat monitoring pipeline.",
    )
    ap.add_argument(
        "--only", default=None, help="comma-separated composite keys, e.g. s2_dry_2020,ls_wet_2026"
    )
    ap.add_argument("--force", action="store_true", help="rebuild existing composites")
    ap.add_argument("--skip-composites", action="store_true", help="reuse rasters on disk")
    ap.add_argument("--skip-db", action="store_true")
    ap.add_argument("--skip-maps", action="store_true")
    ap.add_argument(
        "--fail-fast",
        action="store_true",
        help="abort on the first stage error instead of reporting it",
    )
    args = ap.parse_args(argv)

    log.setup()
    started = datetime.now(UTC)
    only = {k.strip() for k in args.only.split(",")} if args.only else None

    result: dict = {
        "started_utc": started.isoformat(timespec="seconds"),
        "method_version": config.METHOD_VERSION,
        "composites": [],
        "stats": 0,
        "db": None,
        "maps": [],
        "errors": [],
    }

    def stage(name, fn):
        """Run a stage, recording rather than swallowing failures."""
        try:
            return fn()
        except Exception as exc:
            log_.error(
                f"{name} failed: {type(exc).__name__}: {exc}", extra={"stage": name}, exc_info=True
            )
            result["errors"].append({"stage": name, "error": f"{type(exc).__name__}: {exc}"})
            if args.fail_fast:
                raise
            return None

    if not args.skip_composites:
        stage("composites", lambda: result.update(composites=build_composites(only, args.force)))

    stage("stats", lambda: result.update(stats=run_stats()))

    if not args.skip_db:

        def _db():
            result["db"] = db.run()
            log_.info(str(result["db"]), extra={"stage": "db"})

        stage("db", _db)

    if not args.skip_maps:

        def _maps():
            result["maps"] = maps.build_all()
            log_.info(f"{len(result['maps'])} figures", extra={"stage": "maps"})
            result["readme"] = report.build()
            log_.info("README updated", extra={"stage": "readme", "path": result["readme"]})

        stage("maps", _maps)

    # Lineage index last: it hashes everything produced above.
    stage(
        "lineage",
        lambda: log_.info(
            f"{len(lineage.build_index()['composites'])} composites indexed",
            extra={"stage": "lineage"},
        ),
    )

    finished = datetime.now(UTC)
    result["finished_utc"] = finished.isoformat(timespec="seconds")
    result["duration_s"] = round((finished - started).total_seconds(), 1)

    out = config.DATA / "run_report.json"
    try:
        out.write_text(json.dumps(result, indent=2, default=str))
    except PermissionError:
        # Happens when data/ is a bind mount owned by another uid (e.g. a
        # container running as uid 1000 against a host directory). Say what to
        # do instead of surfacing a bare traceback after a 30-minute run.
        log_.error(
            f"cannot write {out}: directory is not writable. If running in "
            "Docker with a bind mount, pass --user \"$(id -u):$(id -g)\".",
            extra={"stage": "pipeline", "path": str(out)},
        )
    log_.info(
        f"done in {result['duration_s']:.0f}s"
        + (f", {len(result['errors'])} stage error(s)" if result["errors"] else ""),
        extra={"stage": "pipeline", "path": str(out)},
    )
    return 1 if result["errors"] and args.fail_fast else 0


if __name__ == "__main__":
    sys.exit(main())
