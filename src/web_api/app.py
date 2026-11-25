"""FastAPI application factory for the authenticated browser boundary."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from configuration import LiveKitConnectionSettings, Settings, load_livekit_connection_settings
from domain.repositories import BusinessRepository

from .auth.router import router as auth_router
from .dependencies import (
    get_app_settings,
    get_browser_token_service,
    get_customer_auth_repository,
    get_livekit_connection_settings,
)
from .health.router import router as health_router
from .token.router import router as token_router
from .token.service import BrowserTokenService


def create_app(
    *,
    settings: LiveKitConnectionSettings | None = None,
    allowed_origins: Sequence[str] | None = None,
    identifier_factory: Callable[[], str] | None = None,
    application_settings: Settings | None = None,
    auth_repository: BusinessRepository | None = None,
) -> FastAPI:
    """Create the token API with explicit settings and development CORS policy."""

    resolved_settings = settings or load_livekit_connection_settings()
    origins = tuple(allowed_origins or (resolved_settings.web_allowed_origin,))
    if "*" in origins:
        raise ValueError("wildcard CORS origins are not allowed")

    app = FastAPI(title="MotorMitra Browser Token API")
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
        )

    token_service = BrowserTokenService(
        resolved_settings,
        **({"identifier_factory": identifier_factory} if identifier_factory is not None else {}),
    )

    async def provide_settings() -> LiveKitConnectionSettings:
        return resolved_settings

    async def provide_token_service() -> BrowserTokenService:
        return token_service

    async def provide_application_settings() -> Settings:
        assert application_settings is not None
        return application_settings

    async def provide_auth_repository() -> BusinessRepository:
        assert auth_repository is not None
        return auth_repository

    app.dependency_overrides[get_livekit_connection_settings] = provide_settings
    app.dependency_overrides[get_browser_token_service] = provide_token_service
    if application_settings is not None:
        app.dependency_overrides[get_app_settings] = provide_application_settings
    if auth_repository is not None:
        app.dependency_overrides[get_customer_auth_repository] = provide_auth_repository
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(token_router)
    return app
