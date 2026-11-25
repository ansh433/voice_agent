"""Typed FastAPI dependencies for the browser token surface."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, NoReturn

import jwt
from fastapi import Depends, Header, HTTPException, status

from configuration import (
    LiveKitConnectionSettings,
    Settings,
    load_livekit_connection_settings,
    load_settings,
)
from domain.repositories import BusinessRepository
from storage import Database, PostgresBusinessRepository

from .auth.service import verify_jwt
from .token.service import BrowserTokenService


async def get_livekit_connection_settings() -> LiveKitConnectionSettings:
    """Load the settings required by the token API."""

    return load_livekit_connection_settings()


LiveKitSettingsDependency = Annotated[
    LiveKitConnectionSettings,
    Depends(get_livekit_connection_settings),
]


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


async def current_customer_id(
    settings: AppSettingsDependency,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> str:
    """Verify the caller JWT and return its customer subject."""
    if authorization is None:
        _raise_unauthorized("invalid authorization")

    scheme, separator, token = authorization.partition(" ")
    if separator != " " or scheme.casefold() != "bearer" or not token:
        _raise_unauthorized("invalid authorization")
    try:
        return verify_jwt(token, settings=settings)
    except jwt.InvalidTokenError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid authorization",
            headers={"WWW-Authenticate": "Bearer"},
        ) from error


CustomerIdDependency = Annotated[str, Depends(current_customer_id)]


def _raise_unauthorized(detail: str) -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_browser_token_service(
    settings: LiveKitSettingsDependency,
) -> BrowserTokenService:
    """Construct the token service from validated settings."""

    return BrowserTokenService(settings)


BrowserTokenServiceDependency = Annotated[
    BrowserTokenService,
    Depends(get_browser_token_service),
]


