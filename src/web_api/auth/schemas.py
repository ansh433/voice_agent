"""Customer authentication request and response models."""

from pydantic import BaseModel, ConfigDict


class LoginRequest(BaseModel):
    """Credentials submitted to customer login."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    phone: str
    password: str


class LoginResponse(BaseModel):
    """Access token returned after a successful login."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    access_token: str
