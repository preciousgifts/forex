.PHONY: up down infra logs migrate test lint typecheck check compose-config

infra:
	docker compose up -d postgres redis

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f

migrate:
	uv run alembic -c packages/forex_core/db/alembic.ini upgrade head

test:
	uv run pytest -v

lint:
	uv run ruff check packages services tests
	uv run ruff format --check packages services tests

typecheck:
	uv run mypy packages services

check: lint typecheck test

compose-config:
	docker compose config --quiet
