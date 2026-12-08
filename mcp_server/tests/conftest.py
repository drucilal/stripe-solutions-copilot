"""Shared fixtures. The database ones need the Postgres from docker-compose.yml."""

import os

import psycopg
import pytest

TEST_DB = "gateway_test"
DEFAULT_URL = "postgresql://copilot:copilot@localhost:5432/copilot"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def test_db_url():
    url = os.environ.get("DATABASE_URL", DEFAULT_URL)
    try:
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"Postgres is not running: {exc}")
    admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")
    admin.execute(f"CREATE DATABASE {TEST_DB}")
    yield url.rsplit("/", 1)[0] + f"/{TEST_DB}"
    admin.execute(f"DROP DATABASE {TEST_DB}")
    admin.close()
