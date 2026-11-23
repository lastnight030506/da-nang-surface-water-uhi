"""Pipeline entry point: composites -> stats -> cross-check -> PostGIS -> maps -> README.

    python -m swuhi.pipeline [--skip-composites] [--only s2_dry_2020,...]

Stages are independent and resumable: a composite already on disk is reused
unless `--force` is given, so an interrupted run costs only the stage it was in.
"""

from __future__ import annotations

import argparse
import json
import time

from . import composites, config, crosscheck, db, maps, report, zonal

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
                if composites.path(sensor, season, year).exists() and not force:
                    print(f"[composites] {key}: cached")
                    continue
                t0 = time.time()
                try:
                    meta = composites.build_one(sensor, season, year, days=5)
                except RuntimeError as exc:
                    print(f"[composites] {key}: SKIP ({exc})")
                    continue
                meta["seconds"] = round(time.time() - t0, 1)
                built.append(meta)
                print(f"[composites] {key}: {meta['scene_count']} scenes, "
                      f"valid {meta['valid_frac']:.3f}, {meta['seconds']:.0f}s")
    return built


def main(argv: list[str] | None = None) -> dict:
    ap = argparse.ArgumentParser(description="Da Nang surface water + UHI pipeline")
    ap.add_argument("--only", default=None,
                    help="comma-separated keys, e.g. s2_dry_2020,ls_wet_2026")
    ap.add_argument("--force", action="store_true", help="rebuild existing composites")
    ap.add_argument("--skip-composites", action="store_true")
    ap.add_argument("--skip-db", action="store_true")
    ap.add_argument("--skip-maps", action="store_true")
    args = ap.parse_args(argv)

    only = {k.strip() for k in args.only.split(",")} if args.only else None
    result: dict = {"composites": [], "stats": 0, "db": None, "maps": []}

    if not args.skip_composites:
        result["composites"] = build_composites(only, args.force)

    print("[stats] zonal statistics…")
    stats = zonal.build_all()
    result["stats"] = len(stats)
    if not stats.empty:
        zonal.summarise(stats).to_csv(config.STATS / "change_2020_2026.csv", index=False)
        xcheck = crosscheck.build()
        if not xcheck.empty:
            print(f"[crosscheck] {len(xcheck)} season/year pairs compared")

    if not args.skip_db:
        try:
            result["db"] = db.run()
            print(f"[db] {result['db']}")
        except Exception as exc:
            result["db"] = {"error": str(exc)}
            print(f"[db] FAILED: {exc}")

    if not args.skip_maps:
        result["maps"] = maps.build_all()
        print(f"[maps] {len(result['maps'])} figures")
        result["readme"] = report.build(result["maps"])
        print(f"[readme] {result['readme']} updated")

    (config.ROOT / "data" / "run_report.json").write_text(
        json.dumps(result, indent=2, default=str)
    )
    return result


if __name__ == "__main__":
    main()
