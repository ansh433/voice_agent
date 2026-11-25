"""Mutable per-caller state shared by the voice session and its tools."""

from __future__ import annotations

from dataclasses import dataclass

from domain import PreferredLanguage, ServiceType, Vehicle


@dataclass(slots=True)
class PendingAction:
    """Appointment change waiting for an explicit caller confirmation."""

    kind: str
    params: dict[str, object]
    summary: str
    created_turn: int
    idempotency_key: str


@dataclass(slots=True)
class SessionData:
    """Caller identity and conversation state for one agent session."""

    customer_id: str
    first_name: str
    preferred_language: PreferredLanguage
    vehicles: tuple[Vehicle, ...]
    services: tuple[ServiceType, ...]
    pending: PendingAction | None = None
    turn: int = 0
    last_user_text: str = ""
