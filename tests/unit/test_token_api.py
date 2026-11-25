from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from configuration import LiveKitConnectionSettings, Settings
from web_api import create_app
from web_api.auth.service import issue_jwt

pytestmark = pytest.mark.unit
LIVEKIT_SECRET = "livekit-api-secret-for-unit-tests"


@pytest.fixture
def settings() -> LiveKitConnectionSettings:
    return LiveKitConnectionSettings(
        livekit_url="wss://livekit.example.test",
        livekit_api_key="livekit-api-key",
        livekit_api_secret=LIVEKIT_SECRET,
        livekit_agent_name="motor-mitra-agent",
    )


@pytest.fixture
def application_settings() -> Settings:
    return Settings(
        _env_file=None,
        app_jwt_secret="app-jwt-secret-for-token-api-unit-tests",
    )


@pytest.fixture
def identifier_values() -> Iterator[str]:
    return iter(("room-id",))


@pytest_asyncio.fixture
async def client(
    settings: LiveKitConnectionSettings,
    application_settings: Settings,
    identifier_values: Iterator[str],
) -> AsyncIterator[AsyncClient]:
    app = create_app(
        settings=settings,
        application_settings=application_settings,
        allowed_origins=("http://localhost:5173",),
        identifier_factory=identifier_values.__next__,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as http_client:
        yield http_client


@pytest.mark.parametrize(
    "authorization",
    [None, "Basic credentials", "Bearer", "Bearer wrong-token"],
)
async def test_token_endpoint_rejects_unauthorized_requests(
    client: AsyncClient,
    authorization: str | None,
) -> None:
    headers = {"Authorization": authorization} if authorization is not None else {}

    response = await client.post(
        "/api/token",
        headers=headers,
        json={"participant_name": "Asha"},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "invalid authorization"}


@pytest.mark.parametrize(
    "payload",
    [
        {"participant_name": ""},
        {"participant_name": "x" * 129},
        {"participant_name": "Asha", "participant_identity": "chosen-by-client"},
        {"participant_name": "Asha", "room_config": {"name": "unsafe-room"}},
    ],
)
async def test_token_endpoint_rejects_malformed_or_unsafe_fields(
    client: AsyncClient,
    payload: dict[str, object],
) -> None:
    response = await client.post(
        "/api/token",
        headers=_authorized_headers(),
        json=payload,
    )

    assert response.status_code == 422


async def test_token_endpoint_returns_signed_room_scoped_jwt(client: AsyncClient) -> None:
    response = await client.post(
        "/api/token",
        headers=_authorized_headers(),
        json={"participant_name": " Asha Mehta "},
    )

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"server_url", "participant_token"}
    assert body["server_url"] == "wss://livekit.example.test/"

    token = body["participant_token"]
    _assert_valid_signature(token, LIVEKIT_SECRET)
    claims = _decode_payload(token)
    assert claims["iss"] == "livekit-api-key"
    assert claims["sub"] == "cust-cus_001"
    assert claims["name"] == "Asha Mehta"
    assert claims["exp"] - claims["nbf"] == 10 * 60
    assert claims["video"] == {
        "roomJoin": True,
        "room": "call-room-id",
        "canPublish": True,
        "canSubscribe": True,
        "canPublishData": True,
    }
    assert claims["roomConfig"] == {
        "agents": [
            {
                "agentName": "motor-mitra-agent",
                "metadata": '{"customer_id": "cus_001"}',
            }
        ],
    }


async def test_health_endpoint_is_public(client: AsyncClient) -> None:
    response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_cors_allows_only_configured_development_origin(
    client: AsyncClient,
) -> None:
    allowed = await client.options(
        "/api/token",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization,Content-Type",
        },
    )
    disallowed = await client.options(
        "/api/token",
        headers={
            "Origin": "https://untrusted.example",
            "Access-Control-Request-Method": "POST",
        },
    )

    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "access-control-allow-origin" not in disallowed.headers


def test_app_rejects_wildcard_cors(settings: LiveKitConnectionSettings) -> None:
    with pytest.raises(ValueError, match="wildcard"):
        create_app(settings=settings, allowed_origins=("*",))


def _authorized_headers() -> dict[str, str]:
    settings = Settings(
        _env_file=None,
        app_jwt_secret="app-jwt-secret-for-token-api-unit-tests",
    )
    return {"Authorization": f"Bearer {issue_jwt('cus_001', settings=settings)}"}


def _decode_payload(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    return json.loads(decoded)


def _assert_valid_signature(token: str, secret: str) -> None:
    header, payload, encoded_signature = token.split(".")
    expected_signature = hmac.new(
        secret.encode(),
        f"{header}.{payload}".encode(),
        hashlib.sha256,
    ).digest()
    actual_signature = base64.urlsafe_b64decode(
        encoded_signature + "=" * (-len(encoded_signature) % 4)
    )
    assert hmac.compare_digest(actual_signature, expected_signature)
