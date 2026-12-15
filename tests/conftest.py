import asyncio
import os
import secrets
import subprocess
import sys
import time
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import psycopg
import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture(scope="session", autouse=True)
def test_settings():
    # App settings and the Dramatiq broker are constructed at import time.
    with pytest.MonkeyPatch.context() as env:
        env.setenv("DATABASE_URL", "postgresql+psycopg://localhost:1/test")
        env.setenv("RABBITMQ_URL", "amqp://guest:guest@localhost:1/")
        env.setenv("JWT_SECRET", secrets.token_hex(32))
        env.setenv("JWT_TTL_SECONDS", "1800")
        env.setenv("JWT_COOKIE_SECURE", "true")
        env.setenv("MINIO_ROOT_USER", "test-user")
        env.setenv("MINIO_ROOT_PASSWORD", secrets.token_hex(32))
        env.setenv("S3_ENDPOINT", "http://127.0.0.1:1")
        env.setenv("S3_PUBLIC_ENDPOINT", "https://images.example.org")
        env.setenv("S3_BUCKET", "test-images")
        yield


@pytest.fixture
def anyio_backend():
    options = (
        {"loop_factory": asyncio.SelectorEventLoop} if sys.platform == "win32" else {}
    )
    return "asyncio", options


@pytest.fixture(scope="session")
def postgres_url():
    password = secrets.token_hex(24)
    container = subprocess.check_output(
        [
            "docker",
            "run",
            "--detach",
            "--rm",
            "--publish",
            "127.0.0.1::5432",
            "--env",
            f"POSTGRES_PASSWORD={password}",
            "pgvector/pgvector:pg17",
        ],
        text=True,
    ).strip()
    try:
        address = subprocess.check_output(
            ["docker", "port", container, "5432/tcp"], text=True
        ).strip()
        dsn = f"postgresql://postgres:{password}@{address}/postgres"
        deadline = time.monotonic() + 60
        while True:
            try:
                with psycopg.connect(dsn, connect_timeout=2):
                    break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    pytest.fail("Test PostgreSQL did not become ready in 60 seconds")
                time.sleep(0.5)
        url = dsn.replace("postgresql://", "postgresql+psycopg://", 1)
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env={**os.environ, "DATABASE_URL": url},
            check=True,
        )
        yield url
    finally:
        subprocess.run(["docker", "stop", container], check=True)


@pytest.fixture
async def sessions(postgres_url, anyio_backend):
    engine = create_async_engine(postgres_url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                yield async_sessionmaker(
                    connection,
                    expire_on_commit=False,
                    join_transaction_mode="create_savepoint",
                )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.fixture
async def client(anyio_backend):
    from blog_marketplace.app import app

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://testserver",
        ) as client,
    ):
        yield client


@pytest.fixture
async def db_client(client, sessions):
    from blog_marketplace.app import app
    from blog_marketplace.database import get_session

    async def get_test_session():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = get_test_session
    try:
        yield client
    finally:
        del app.dependency_overrides[get_session]


@pytest.fixture
async def authenticated_client(db_client, registration):
    profile = await db_client.post("/register", json=registration)
    assert profile.status_code == 201
    credentials = {key: registration[key] for key in ("email", "password")}
    login = await db_client.post("/login", json=credentials)
    assert login.status_code == 200
    return db_client


@pytest.fixture
def s3(client, monkeypatch):
    from blog_marketplace.app import app

    # Keep the real lifespan, storage dependency and public URL signer.
    internal = SimpleNamespace(upload_fileobj=AsyncMock(), delete_object=AsyncMock())
    monkeypatch.setattr(app.state.storage, "internal", internal)
    return internal


@pytest.fixture
def files():
    with Image.new("RGB", (4, 4)) as image, BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return {"image": ("photo.png", buffer.getvalue(), "image/png")}


@pytest.fixture
def registration():
    return {
        "name": "  Alex  ",
        "email": "alex@example.org",
        "phone": "8 (999) 123-45-67",
        "password": "test-password",
        "password_confirmation": "test-password",
    }
