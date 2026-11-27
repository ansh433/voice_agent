"""Real-PostgreSQL fixtures for deterministic storage integration tests."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from pathlib import Path
from urllib.parse import unquote, urlparse

import asyncpg
import pytest
import pytest_asyncio

from storage.db import Database
from storage.repositories import PostgresBusinessRepository

PROJECT_ROOT = Path(__file__).parents[2]
MIGRATION_PATHS = sorted((PROJECT_ROOT / "db/migrations").glob("*.up.sql"))
SEED_PATH = PROJECT_ROOT / "db/seed.sql"


@pytest.fixture
def test_database_url() -> str:
    """Return a validated destructive-test target or skip PostgreSQL tests."""
    database_url = os.environ.get("TEST_DATABASE_URL")
    if database_url is None:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")

    database_name = unquote(urlparse(database_url).path).removeprefix("/")
    if not database_name.endswith("_test"):
        pytest.fail("TEST_DATABASE_URL database name must end with '_test'")
    return database_url


@pytest_asyncio.fixture
async def database(test_database_url: str) -> AsyncGenerator[Database]:
    """Rebuild and seed the test schema before each integration test."""
    connection = await asyncpg.connect(test_database_url)
    try:
        await connection.execute("DROP SCHEMA public CASCADE")
        await connection.execute("CREATE SCHEMA public")
        for migration_path in MIGRATION_PATHS:
            await connection.execute(migration_path.read_text(encoding="utf-8"))
        await connection.execute(SEED_PATH.read_text(encoding="utf-8"))
    finally:
        await connection.close()

    database = Database(test_database_url)
    await database.start()
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture
def repository(database: Database) -> PostgresBusinessRepository:
    return PostgresBusinessRepository(database)
