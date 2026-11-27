.DEFAULT_GOAL := help
PY := python

.PHONY: help install lint format types test cov check up down pipeline clean

help:  ## show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install:  ## create the venv and install the package with dev extras
	uv venv --python 3.12 .venv
	uv pip install --python .venv/bin/python -r requirements.txt
	uv pip install --python .venv/bin/python -e ".[dev]"

lint:  ## ruff
	.venv/bin/ruff check src tests

format:  ## ruff --fix + format
	.venv/bin/ruff check --fix src tests
	.venv/bin/ruff format src tests

types:  ## mypy
	.venv/bin/mypy src

test:  ## unit tests (no network, no database)
	.venv/bin/pytest

cov:  ## tests with coverage
	.venv/bin/pytest --cov=swuhi --cov-report=term-missing

check: lint types test  ## what CI runs

up:  ## start PostGIS
	docker compose up -d postgis

down:  ## stop PostGIS
	docker compose down

pipeline:  ## full pipeline (composites -> stats -> PostGIS -> maps -> README)
	.venv/bin/swuhi

clean:  ## remove generated artefacts (keeps committed statistics)
	rm -rf data/raw data/composites data/vectors data/lineage maps/thumbs
	rm -f maps/interactive.html
