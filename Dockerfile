FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/

RUN uv sync --locked --no-dev

COPY alembic.ini ./
COPY alembic/ ./alembic/
