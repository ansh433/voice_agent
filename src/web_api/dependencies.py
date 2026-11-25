"""Typed FastAPI dependencies for the browser token surface."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends

from configuration import Settings, load_settings
from domain.repositories import BusinessRepository
from storage import Database, PostgresBusinessRepository


async def get_app_settings() -> Settings:
    """Load application settings for authenticated routes."""
    return load_settings()


AppSettingsDependency = Annotated[Settings, Depends(get_app_settings)]


async def get_customer_auth_repository() -> AsyncIterator[BusinessRepository]:
    """Open the database boundary needed by the login route."""
    settings = load_settings()
    database = Database(
        str(settings.database_url),
        min_pool_size=settings.database_pool_min_size,
        max_pool_size=settings.database_pool_max_size,
        acquire_timeout_seconds=settings.database_acquire_timeout_seconds,
        query_timeout_seconds=settings.database_command_timeout_seconds,
    )
    await database.start()
    try:
        yield PostgresBusinessRepository(database)
    finally:
        await database.close()


CustomerAuthRepositoryDependency = Annotated[
    BusinessRepository,
    Depends(get_customer_auth_repository),
]

