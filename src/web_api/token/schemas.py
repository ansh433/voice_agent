"""Request and response schemas for browser LiveKit tokens."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

ParticipantName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
]


class BrowserTokenRequest(BaseModel):
    """Safe client-controlled fields for one browser participant."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    participant_name: ParticipantName


class BrowserTokenResponse(BaseModel):
    """Standard LiveKit endpoint token response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    server_url: str
    participant_token: str
