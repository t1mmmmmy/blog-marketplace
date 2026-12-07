.DEFAULT_GOAL := help
.PHONY: help init up down ps logs migrate revision hooks lint format test

COMPOSE := docker compose

help:
	@echo make init      - Create .env from .env.example if missing
	@echo make up        - Build, migrate and start the project
	@echo make down      - Stop the project and keep its volumes
	@echo make ps        - List service status and ports
	@echo make logs      - Follow logs, optionally SERVICE=publisher
	@echo make migrate   - Apply pending migrations
	@echo make revision  - Generate a migration with MSG="short description"
	@echo make hooks     - Install the pre-commit Git hook
	@echo make lint      - Check Python code and formatting
	@echo make test      - Run tests with temporary PostgreSQL and report coverage
	@echo make format    - Apply safe Ruff fixes and format Python code

init:
ifeq ($(wildcard .env),)
ifeq ($(OS),Windows_NT)
	cmd /c copy /-Y .env.example .env
else
	cp -n .env.example .env
endif
else
	@echo .env already exists
endif

migrate: init
	$(COMPOSE) up -d --wait db
	$(COMPOSE) build api
	$(COMPOSE) run --rm --no-deps -T api uv run --no-sync alembic upgrade head

up: migrate
	$(COMPOSE) up -d --build --wait

down:
	$(COMPOSE) down

ps:
	$(COMPOSE) ps -a

logs:
	$(COMPOSE) logs --tail 100 -f $(SERVICE)

revision: init
	$(if $(strip $(MSG)),,$(error Set MSG to a migration description))
	$(COMPOSE) up -d --wait db
	uv run --locked --env-file .env alembic revision --autogenerate -m "$(MSG)"

hooks:
	uv run --locked pre-commit install

lint:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

test:
	uv run --locked pytest -q --cov=blog_marketplace --cov-report=term-missing

format:
	uv run --locked ruff check --fix .
	uv run --locked ruff format .
