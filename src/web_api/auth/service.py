"""Authentication operations shared by the HTTP boundary and tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import jwt

from configuration import Settings, load_settings
from domain.repositories import BusinessRepository

from .passwords import verify_password

_jwt = cast(Any, jwt)


def issue_jwt(
    customer_id: str,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> str:
    """Issue an HS256 JWT for one customer."""
    resolved_settings = settings or load_settings()
    issued_at = now or datetime.now(UTC)
    expires_at = issued_at + timedelta(seconds=resolved_settings.app_jwt_ttl_seconds)
    payload = {
        "sub": customer_id,
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return _jwt.encode(
        payload,
        resolved_settings.app_jwt_secret.get_secret_value(),
        algorithm="HS256",
    )


def verify_jwt(
    token: str,
    *,
    settings: Settings | None = None,
) -> str:
    """Verify a JWT and return its customer subject."""
    resolved_settings = settings or load_settings()
    payload = _jwt.decode(
        token,
        resolved_settings.app_jwt_secret.get_secret_value(),
        algorithms=["HS256"],
        options={"require": ["sub", "iat", "exp"]},
    )
    customer_id = payload.get("sub")
    if not isinstance(customer_id, str) or not customer_id:
        raise jwt.InvalidTokenError("JWT subject is invalid")
    return customer_id


async def authenticate_customer(
    phone: str,
    password: str,
    repository: BusinessRepository,
    *,
    settings: Settings,
) -> str | None:
    """Return a customer JWT when the supplied credentials match."""
    credentials = await repository.get_customer_auth_by_phone(phone)
    if credentials is None:
        return None
    customer_id, password_hash = credentials
    if not verify_password(password, password_hash):
        return None
    return issue_jwt(customer_id, settings=settings)
