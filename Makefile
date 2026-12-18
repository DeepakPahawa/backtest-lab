.PHONY: help install lint format typecheck test cov golden golden-update bench check ci \
        up down logs sample docker-build clean api-types web-install web-dev web-check check-all

help:  ## list targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

install:  ## install dependencies (incl. dashboard + dev tools)
	uv sync --extra dashboard

lint:  ## ruff lint + format check
	uv run ruff check .
	uv run ruff format --check .

format:  ## apply ruff fixes and formatting
	uv run ruff check --fix .
	uv run ruff format .

typecheck:  ## mypy
	uv run mypy backtestlab

test:  ## unit + integration tests
	uv run pytest

cov:  ## tests with coverage, then enforce >=85% on core/engine/indicators/patterns
	uv run pytest --cov --cov-report=term-missing:skip-covered --cov-report=xml
	uv run python scripts/check_coverage.py

golden:  ## golden-file regression tests only
	uv run pytest backtestlab/tests/golden

golden-update:  ## regenerate golden files (review the git diff before committing!)
	UPDATE_GOLDEN=1 uv run pytest backtestlab/tests/golden

bench:  ## 500 stocks x 1D x 10y backtest on synthetic data (parallel); see docs/performance.md
	uv run python scripts/bench_universe.py --symbols 500 --years 10 --workers 8

check: lint typecheck test  ## what CI runs, minus coverage

check-all: check web-check  ## backend + frontend gates

ci: lint typecheck cov  ## exactly what CI runs

up:  ## build and start API, dashboard, scheduler and Postgres
	docker compose up --build -d
	@echo "dashboard http://localhost:8501   api docs http://localhost:8000/docs"

down:  ## stop everything (data volumes are kept)
	docker compose down

logs:  ## follow container logs
	docker compose logs -f --tail=100

sample:  ## load synthetic demo data into the local store
	uv run backtestlab sample load

api-types:  ## export OpenAPI to frontend/openapi.json and regenerate the TS client types
	uv run python scripts/export_openapi.py
	npm --prefix frontend run api:types

web-install:  ## install the React app's dependencies (frontend/)
	npm --prefix frontend ci

web-dev:  ## React dev server on :5173 (needs the API on :8000)
	npm --prefix frontend run dev

web-check:  ## frontend: tsc, oxlint, prettier, vitest
	npm --prefix frontend run check

docker-build:
	docker compose build

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage coverage.xml htmlcov
