"""Unit coverage for customer password login and JWTs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from configuration import LiveKitConnectionSettings, Settings
from web_api import create_app
from web_api.auth.passwords import hash_password, verify_password
from web_api.auth.service import issue_jwt, verify_jwt

pytestmark = pytest.mark.unit


class FakeAuthRepository:
    def __init__(self, phone: str, customer_id: str, password: str) -> None:
        self.phone = phone
        self.customer_id = customer_id
        self.password_hash = hash_password(password)

    async def get_customer_auth_by_phone(self, phone: str) -> tuple[str, str] | None:
        if phone != self.phone:
            return None
        return self.customer_id, self.password_hash


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        app_jwt_secret="app-jwt-secret-for-unit-tests-32-bytes",
        app_jwt_ttl_seconds=3600,
    )


def _livekit_settings() -> LiveKitConnectionSettings:
    return LiveKitConnectionSettings(
        livekit_url="wss://livekit.example.test",
        livekit_api_key="livekit-api-key",
        livekit_api_secret="livekit-api-secret-for-unit-tests",
        livekit_agent_name="motor-mitra-agent",
        browser_auth_token="browser-auth-token-at-least-24-characters",
    )


def test_password_hash_round_trip_and_wrong_password() -> None:
    stored = hash_password("demo-password")

    assert verify_password("demo-password", stored)
    assert not verify_password("wrong-password", stored)


async def test_login_success_and_failures_use_one_unauthorized_shape() -> None:
    repository = FakeAuthRepository("+910000000001", "cus_001", "demo-password")
    app = create_app(
        settings=_livekit_settings(),
        application_settings=_settings(),
        auth_repository=repository,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        success = await client.post(
            "/auth/login",
            json={"phone": "+910000000001", "password": "demo-password"},
        )
        wrong_password = await client.post(
            "/auth/login",
            json={"phone": "+910000000001", "password": "wrong-password"},
        )
        wrong_phone = await client.post(
            "/auth/login",
            json={"phone": "+910000000099", "password": "demo-password"},
        )

    assert success.status_code == 200
    assert set(success.json()) == {"access_token"}
    assert wrong_password.status_code == wrong_phone.status_code == 401
    assert wrong_password.json() == wrong_phone.json() == {"detail": "invalid credentials"}


def test_expired_and_tampered_jwts_are_rejected() -> None:
    settings = _settings()
    expired = issue_jwt(
        "cus_001",
        settings=settings,
        now=datetime.now(UTC) - timedelta(hours=2),
    )
    valid = issue_jwt("cus_001", settings=settings)
    header, payload, _ = valid.split(".")
    tampered = f"{header}.{payload}.invalid-signature"

    with pytest.raises(jwt.ExpiredSignatureError):
        verify_jwt(expired, settings=settings)
    with pytest.raises(jwt.InvalidTokenError):
        verify_jwt(tampered, settings=settings)
