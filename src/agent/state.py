"""Mutable per-caller state shared by the voice session and its tools."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from domain import (
    Branch,
    CancelAppointmentCommand,
    CreateAppointmentCommand,
    PreferredLanguage,
    RescheduleAppointmentCommand,
    ServiceType,
)

type WriteCommand = (
    CreateAppointmentCommand | RescheduleAppointmentCommand | CancelAppointmentCommand
)


@dataclass(frozen=True, slots=True)
class Offer:
    """A booking change the agent has offered and the caller may confirm."""

    action: str  # book, reschedule or cancel
    service_name: str
    date: str  # YYYY-MM-DD
    time: str  # HH:MM
    command: WriteCommand
    made_at_turn: int


@dataclass(slots=True)
class SessionData:
    """Caller identity and conversation state for one agent session."""

    customer_id: str
    first_name: str
    preferred_language: PreferredLanguage
    services: tuple[ServiceType, ...] = ()
    branch: Branch | None = None
    turn: int = 0
    last_user_text: str = ""

    def caller_spoke(self, text: str) -> None:
        """Count a finished caller turn; a confirmation must come after the offer's turn."""
        self.turn += 1
        self.last_user_text = text


# Saves an offer the caller agreed to, given the caller's words, and returns the result.
type SaveOffer = Callable[[Offer, str], Awaitable[dict[str, object]]]
