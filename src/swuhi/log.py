"""Structured logging. One place that decides where output goes.

The pipeline is long-running and network-bound, so a reviewer running it needs
timestamps and a stage name on every line, not bare prints. `LOG_LEVEL` and
`LOG_FORMAT=json` are honoured for use under a scheduler or in CI.
"""

from __future__ import annotations

import json
import logging
import os
import sys

_CONFIGURED = False


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("stage", "sensor", "season", "year", "seconds", "path"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def setup(level: str | None = None) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return

    level = level or os.environ.get("LOG_LEVEL", "INFO")
    handler = logging.StreamHandler(sys.stderr)
    if os.environ.get("LOG_FORMAT", "text") == "json":
        handler.setFormatter(_JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)-7s %(name)-22s %(message)s", datefmt="%H:%M:%S"
            )
        )

    root = logging.getLogger("swuhi")
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())
    root.propagate = False

    # Third-party libraries are noisy at INFO and drown out pipeline progress.
    for noisy in ("dask", "distributed", "rasterio", "fiona", "botocore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _CONFIGURED = True


def get(name: str) -> logging.Logger:
    setup()
    return logging.getLogger(f"swuhi.{name}")
