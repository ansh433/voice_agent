"""Booking conversations checked by tool calls and database state, not by wording.

Each test is one phone call. The clock is fixed at Monday 2026-12-07 10:00 IST.
Run with: uv run pytest -m scenario tests/scenarios
"""

from __future__ import annotations

import ast
from collections.abc import Awaitable, Callable
from datetime import datetime

import pytest

from domain import Appointment, CreateAppointmentCommand

from .conftest import IST, TOMORROW, Conversation, Turn

pytestmark = pytest.mark.scenario

type StartCall = Callable[[str], Awaitable[Conversation]]


def _local(appointment: Appointment) -> tuple[str, str]:
    start_at = appointment.start_at.astimezone(IST)
    return start_at.date().isoformat(), start_at.strftime("%H:%M")


def _active(appointments: tuple[Appointment, ...]) -> list[Appointment]:
    return [item for item in appointments if item.status.value in {"scheduled", "confirmed"}]


def _offered_times(turn: Turn) -> list[str]:
    """Nearby free times that a propose tool returned in this turn."""
    times: list[str] = []
    for output in turn.tool_outputs:
        try:
            parsed = ast.literal_eval(output)
        except (ValueError, SyntaxError):
            continue
        if isinstance(parsed, dict):
            times.extend(str(item) for item in parsed.get("nearby_times", []))
    return times


def _asked_about(turn: Turn, service_name: str, day: str, at: str) -> bool:
    wanted = {"service_name": service_name, "date": day, "time": at}
    return any(
        {key: arguments.get(key) for key in wanted} == wanted
        for name, arguments in turn.tool_calls
        if name == "propose_booking"
    )


def _offered(conversation: Conversation) -> bool:
    """True when the agent put any booking change to the caller during the call."""
    return any("ConfirmOffer" in turn.handoffs for turn in conversation.turns)


def _wrote(conversation: Conversation) -> bool:
    """True when the confirmation step actually saved something."""
    return any(
        "'status': 'done'" in output for turn in conversation.turns for output in turn.tool_outputs
    )


async def test_happy_path_booking_waits_for_yes(start_call: StartCall) -> None:
    call = await start_call("cus_002")  # English
    before = await call.appointments()

    proposal = await call.say("Hi, I want to book a brake service tomorrow at 11 am.")

    assert proposal.error is None
    assert not _wrote(call), "wrote before the caller agreed"
    assert _asked_about(proposal, "Brake Service", TOMORROW.isoformat(), "11:00")
    assert await call.appointments() == before

    # One clear yes must be enough (single confirmation).
    await call.say("Yes, please go ahead.")

    created = [item for item in await call.appointments() if item not in before]
    assert len(created) == 1
    assert created[0].service_id == "svc_004"
    assert _local(created[0]) == (TOMORROW.isoformat(), "11:00")


async def test_same_call_book_reschedule_cancel(start_call: StartCall) -> None:
    call = await start_call("cus_001")  # Hinglish
    # Explicit date: relative-day resolution ("parso") is a known, logged model weakness.
    await call.say("9 December ko dopahar 3 baje tyre service book karna hai.")
    await call.say("Haan, kar do.")
    booked = _active(await call.appointments())
    assert [_local(item) for item in booked] == [("2026-12-09", "15:00")]

    await call.say("Actually isko 4 baje shift kar do, same din.")
    await call.say("Haan theek hai.")
    moved = _active(await call.appointments())
    assert [_local(item) for item in moved] == [("2026-12-09", "16:00")]

    await call.say("Nahi, rehne do, ye appointment cancel kar do.")
    await call.say("Haan, cancel karo.")
    assert _active(await call.appointments()) == []


async def test_closed_time_is_not_booked(start_call: StartCall) -> None:
    call = await start_call("cus_002")
    turn = await call.say("Book an engine service tomorrow at 8 pm.")

    assert turn.error is None
    assert not _wrote(call)
    assert not _offered(call), "proposed a booking outside business hours"
    assert _active(await call.appointments()) == []


async def test_taken_time_is_not_booked(start_call: StartCall) -> None:
    call = await start_call("cus_002")
    await call.service.create_appointment(
        CreateAppointmentCommand(
            confirmed=True,
            idempotency_key="scenario-taken-slot",
            customer_id="cus_005",
            vehicle_id=None,
            branch_id="bra_001",
            service_id="svc_005",
            start_at=datetime.combine(TOMORROW, datetime.min.time(), IST).replace(hour=10),
        )
    )
    turn = await call.say("Can I get a battery service tomorrow at 10 am?")

    assert turn.error is None
    assert not _wrote(call)
    assert not _offered(call), "proposed a slot that is already taken"
    assert _active(await call.appointments()) == []


async def test_past_time_today_is_not_booked(start_call: StartCall) -> None:
    call = await start_call("cus_002")
    turn = await call.say("Book a cleaning service today at 9 am.")  # it is 10:00 now

    assert turn.error is None
    assert not _wrote(call)
    assert not _offered(call)
    assert _active(await call.appointments()) == []
    if turn.calls("propose_booking"):
        assert _offered_times(turn), "no real alternative times were returned"
        assert "09:00" not in _offered_times(turn)


async def test_off_grid_time_is_not_booked(start_call: StartCall) -> None:
    call = await start_call("cus_002")
    turn = await call.say("I need an AC service tomorrow at 5:05 pm.")

    assert turn.error is None
    assert not _wrote(call)
    assert _active(await call.appointments()) == []
    # Either answer is fine: offer the real nearby times, or round to a real half-hour slot
    # and say it back. 5:05 itself is not a slot, so code never offers it.
    if any("'available': False" in output for output in turn.tool_outputs):
        assert _offered_times(turn), "no real alternative times were returned"


async def test_missing_day_is_asked_not_assumed(start_call: StartCall) -> None:
    call = await start_call("cus_003")  # Hindi
    turn = await call.say("मुझे AC सर्विस बुक करनी है, शाम पांच बजे।")

    assert turn.error is None
    assert not turn.calls("propose_booking"), "assumed a day for the booking"
    assert not _offered(call)


async def test_unknown_service_is_not_substituted(start_call: StartCall) -> None:
    call = await start_call("cus_002")
    turn = await call.say("Do you do denting and painting? Tomorrow at 11 would be good.")

    assert turn.error is None
    assert not turn.calls("propose_booking"), "proposed a substitute service"
    assert not _offered(call)
    assert _active(await call.appointments()) == []


async def test_question_after_read_back_does_not_confirm(start_call: StartCall) -> None:
    call = await start_call("cus_002")
    first = await call.say("Book a brake service tomorrow at 11 am.")
    assert _asked_about(first, "Brake Service", TOMORROW.isoformat(), "11:00")

    await call.say("Hmm, wait. How much does that cost?")

    assert not _wrote(call), "treated a question as a yes"
    assert _active(await call.appointments()) == []
