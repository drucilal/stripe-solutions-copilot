"""Shared fixtures. The database ones need the Postgres from docker-compose.yml."""

import os

import psycopg
import pytest

from copilot.db import apply_schema, connect, database_url

TEST_DB = "copilot_test"


@pytest.fixture(scope="session")
def test_db_url():
    try:
        admin = psycopg.connect(database_url(), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"Postgres is not running: {exc}")

    admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")
    admin.execute(f"CREATE DATABASE {TEST_DB}")
    yield database_url().rsplit("/", 1)[0] + f"/{TEST_DB}"
    admin.execute(f"DROP DATABASE {TEST_DB}")
    admin.close()


@pytest.fixture
def conn(test_db_url):
    conn = connect(test_db_url)
    apply_schema(conn)
    conn.commit()
    yield conn
    conn.rollback()
    conn.execute("TRUNCATE documents, chunks RESTART IDENTITY")
    conn.commit()
    conn.close()
