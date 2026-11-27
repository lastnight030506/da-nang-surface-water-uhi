# Reproducible environment for the analysis itself.
#
#   docker build -t swuhi .
#   docker run --rm -v "$PWD/data:/app/data" -v "$PWD/maps:/app/maps" \
#       --user "$(id -u):$(id -g)" swuhi --only s2_dry_2020
#
# `--user "$(id -u):$(id -g)"` matters when data/ or maps/ are bind-mounted from
# the host: the image user is uid 1000, which cannot write into a directory
# owned by a different uid. docker compose handles this via the compose file.
#
# GDAL comes from the wheels shipped with rasterio/fiona, so no system GDAL is
# needed and the image stays small enough to build in CI.

FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# libexpat/libgomp cover rasterio and numpy's shared libs; proj-data keeps
# pyproj from trying to download grids at runtime.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libexpat1 libgomp1 proj-data ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY pyproject.toml README.md ./
COPY src ./src
COPY sql ./sql
RUN pip install --no-deps -e .

# Non-root by default: the container only needs to write data/ and maps/.
RUN useradd --create-home --uid 1000 swuhi \
 && mkdir -p data maps \
 && chown -R swuhi:swuhi /app
USER swuhi

ENV LOG_FORMAT=text \
    MPLBACKEND=Agg

ENTRYPOINT ["swuhi"]
CMD ["--help"]
