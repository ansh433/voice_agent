"""LiveKit token creation isolated from the HTTP route."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from uuid import uuid4

from livekit import api

from configuration import LiveKitConnectionSettings

from .schemas import BrowserTokenRequest, BrowserTokenResponse

TOKEN_TTL = timedelta(minutes=10)


def _new_identifier() -> str:
    return uuid4().hex[:12]


class BrowserTokenService:
    """Issue short-lived, room-scoped tokens for authenticated browsers."""

    def __init__(
        self,
        settings: LiveKitConnectionSettings,
        *,
        identifier_factory: Callable[[], str] = _new_identifier,
    ) -> None:
        self._settings = settings
        self._identifier_factory = identifier_factory

    def create_browser_token(
        self,
        request: BrowserTokenRequest,
        customer_id: str,
    ) -> BrowserTokenResponse:
        room_name = f"call-{self._identifier_factory()}"
        participant_identity = f"cust-{customer_id}"
        room_configuration = api.RoomConfiguration(
            agents=[
                api.RoomAgentDispatch(
                    agent_name=self._settings.livekit_agent_name,
                    metadata=json.dumps({"customer_id": customer_id}),
                )
            ]
        )
        grants = api.VideoGrants(
            room_join=True,
            room=room_name,
            can_publish=True,
            can_subscribe=True,
            can_publish_data=True,
        )
        participant_token = (
            api.AccessToken(
                self._settings.livekit_api_key.get_secret_value(),
                self._settings.livekit_api_secret.get_secret_value(),
            )
            .with_identity(participant_identity)
            .with_name(request.participant_name)
            .with_ttl(TOKEN_TTL)
            .with_grants(grants)
            .with_room_config(room_configuration)
            .to_jwt()
        )
        return BrowserTokenResponse(
            server_url=str(self._settings.livekit_url),
            participant_token=participant_token,
        )
