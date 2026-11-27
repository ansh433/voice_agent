"""Tests for the write path: propose tools check, the confirmation step alone saves."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from livekit.agents import ModelSettings

from agent.confirmation import ConfirmOffer, decision_settings, read_back
from agent.state import Offer, SaveOffer, SessionData
from agent.tools import create_tools, find_my_appointment
from domain import (
    Appointment,
    AppointmentStatus,
    AppointmentWriteOutcome,
    Availability,
    AvailableSlot,
    Branch,
    DomainError,
    ErrorCode,
    OpeningHours,
    PreferredLanguage,
    ServiceType,
    WriteDisposition,
)

pytestmark = pytest.mark.unit
INDIA = ZoneInfo("Asia/Kolkata")


class RecordingLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event: str, **fields: object) -> None:
        self.events.append((event, fields))


class BookingService:
    def __init__(self) -> None:
        self.confirmed_commands: list[object] = []
        self.appointments: tuple[Appointment, ...] = ()
        self.slot_available = True
        self.fail_writes = False

    async def list_services(self, branch_id: str | None = None) -> tuple[ServiceType, ...]:
        return (_service(),)

    async def check_available_slots(
        self,
        branch_id: str,
        service_id: str,
        on_date: date,
        ignore_appointment_id: str | None = None,
    ) -> Availability:
        slots = (
            (
                AvailableSlot(
                    start_at=datetime.combine(on_date, time(10), tzinfo=INDIA),
                    end_at=datetime.combine(on_date, time(11), tzinfo=INDIA),
                ),
            )
            if self.slot_available
            else ()
        )
        return Availability(
            branch_id=branch_id,
            service_id=service_id,
            on_date=on_date,
            timezone="Asia/Kolkata",
            slots=slots,
        )

    async def list_customer_appointments(self, customer_id: str) -> tuple[object, ...]:
        return self.appointments

    async def create_appointment(self, command: object) -> AppointmentWriteOutcome:
        if self.fail_writes:
            raise DomainError(ErrorCode.SLOT_CONFLICT, "slot was taken")
        self.confirmed_commands.append(command)
        appointment_command = command
        return self._outcome(appointment_command, WriteDisposition.CREATED)

    async def reschedule_appointment(self, command: object) -> AppointmentWriteOutcome:
        self.confirmed_commands.append(command)
        return self._outcome(command, WriteDisposition.RESCHEDULED)

    async def cancel_appointment(self, command: object) -> AppointmentWriteOutcome:
        self.confirmed_commands.append(command)
        return self._outcome(command, WriteDisposition.CANCELLED)

    def _outcome(self, command: object, disposition: WriteDisposition) -> AppointmentWriteOutcome:
        appointment_command = command
        start_at = getattr(command, "new_start_at", None) or getattr(command, "start_at", None)
        if start_at is None:
            start_at = self.appointments[0].start_at
        source = self.appointments[0] if not hasattr(command, "customer_id") else None
        appointment = Appointment(
            appointment_id="apt_new",
            customer_id=(
                source.customer_id if source is not None else appointment_command.customer_id
            ),
            vehicle_id=(
                source.vehicle_id if source is not None else appointment_command.vehicle_id
            ),
            branch_id=(source.branch_id if source is not None else appointment_command.branch_id),
            service_id=(
                source.service_id if source is not None else appointment_command.service_id
            ),
            start_at=start_at,
            end_at=start_at + timedelta(hours=1),
            status=AppointmentStatus.CANCELLED
            if disposition is WriteDisposition.CANCELLED
            else AppointmentStatus.CONFIRMED,
            idempotency_key=appointment_command.idempotency_key,
            version=1,
            created_at=datetime(2026, 1, 1, tzinfo=INDIA),
            updated_at=datetime(2026, 1, 1, tzinfo=INDIA),
        )
        return AppointmentWriteOutcome(
            disposition=disposition,
            appointment=appointment,
            request_fingerprint="a" * 64,
        )


def _service() -> ServiceType:
    return ServiceType(
        service_id="svc_001",
        name="Cleaning Service",
        duration_minutes=60,
        description="Inspection",
        base_price=Decimal("999.00"),
    )


def _appointment(customer_id: str = "cus_001", *, hour: int = 15) -> Appointment:
    start_at = datetime.now(INDIA).replace(
        hour=hour,
        minute=0,
        second=0,
        microsecond=0,
    ) + timedelta(days=1)
    return Appointment(
        appointment_id="apt_existing",
        customer_id=customer_id,
        vehicle_id="veh_1",
        branch_id="bra_001",
        service_id="svc_001",
        start_at=start_at,
        end_at=start_at + timedelta(hours=1),
        status=AppointmentStatus.CONFIRMED,
        idempotency_key="existing-key",
        version=1,
        created_at=datetime(2026, 1, 1, tzinfo=INDIA),
        updated_at=datetime(2026, 1, 1, tzinfo=INDIA),
    )


def _branch() -> Branch:
    return Branch(
        branch_id="bra_001",
        name="MotorMitra Andheri East",
        locality="Andheri East",
        city="Mumbai",
        opening_hours=tuple(
            OpeningHours(weekday=weekday, opens_at="08:00", closes_at="20:00")
            for weekday in range(7)
        ),
        supported_service_ids=("svc_001",),
    )


def _context() -> object:
    return SimpleNamespace(
        userdata=SessionData(
            customer_id="cus_001",
            first_name="Aarav",
            preferred_language=PreferredLanguage.HINGLISH,
            services=(_service(),),
            branch=_branch(),
        )
    )


class AskedCaller:
    """Stands in for LiveKit running the step: builds the real ConfirmOffer task for each
    offer, so a test can play the caller's answer through its tools."""

    def __init__(self) -> None:
        self.tasks: list[ConfirmOffer] = []

    async def __call__(self, ctx: object, offer: Offer, save: SaveOffer) -> dict[str, object]:
        self.tasks.append(ConfirmOffer(offer, save, ctx.userdata))
        return {"status": "asked"}


def _tools(
    service: BookingService,
    logger: RecordingLogger | None = None,
) -> tuple[dict[str, object], AskedCaller]:
    asked = AskedCaller()
    tools = create_tools(service, logger or RecordingLogger(), ask_caller=asked)
    return {tool.id: tool for tool in tools}, asked


async def _offer_booking(ctx: object, tools: dict[str, object], at: str = "10:00") -> object:
    return await tools["propose_booking"](
        ctx=ctx,
        service_name="Cleaning Service",
        date="2030-01-07",
        time=at,
    )


def _caller_speaks(ctx: object, text: str = "haan") -> None:
    ctx.userdata.caller_spoke(text)


async def test_propose_writes_nothing_and_has_no_way_to_write() -> None:
    service = BookingService()
    tools, asked = _tools(service)

    result = await _offer_booking(_context(), tools)

    assert result == {"status": "asked"}
    assert len(asked.tasks) == 1
    assert service.confirmed_commands == []
    assert "confirm" not in tools


async def test_yes_in_the_same_turn_as_the_offer_is_refused() -> None:
    service = BookingService()
    tools, asked = _tools(service)
    ctx = _context()
    await _offer_booking(ctx, tools)

    result = await asked.tasks[0].confirm_offer()

    assert result == {"status": "wait_for_caller", "next": "Ask the caller and wait for an answer."}
    assert not asked.tasks[0].done()
    assert service.confirmed_commands == []


async def test_one_yes_writes_once_and_logs_the_words() -> None:
    service = BookingService()
    logger = RecordingLogger()
    tools, asked = _tools(service, logger)
    ctx = _context()
    await _offer_booking(ctx, tools)
    _caller_speaks(ctx, "haan")
    task = asked.tasks[0]

    await task.confirm_offer()
    await task.confirm_offer()

    assert task.done()
    assert task.outcome == {
        "status": "done",
        "action": "book",
        "service_name": "Cleaning Service",
        "weekday": "Monday",
        "date": "2030-01-07",
        "time": "10:00",
    }
    assert len(service.confirmed_commands) == 1
    assert service.confirmed_commands[0].confirmed is True
    assert ("offer_confirmed", {"action": "book", "caller_said": "haan"}) in logger.events


async def test_spoken_time_is_offered_and_saved_as_24_hour_time() -> None:
    service = BookingService()
    tools, asked = _tools(service)
    ctx = _context()
    await _offer_booking(ctx, tools, at="10 AM")
    _caller_speaks(ctx)

    await asked.tasks[0].confirm_offer()

    assert asked.tasks[0].outcome["time"] == "10:00"
    assert service.confirmed_commands[0].start_at.strftime("%H:%M") == "10:00"


async def test_no_or_a_change_ends_the_step_without_writing() -> None:
    service = BookingService()
    tools, asked = _tools(service)
    ctx = _context()
    await _offer_booking(ctx, tools)
    await _offer_booking(ctx, tools)
    _caller_speaks(ctx, "nahi, 12 baje karo")
    declined, changed = asked.tasks

    await declined.decline_offer()
    await changed.change_offer(caller_wants="same day at 12 PM")

    assert declined.outcome["status"] == "declined"
    assert changed.outcome["status"] == "caller_wants_change"
    assert changed.outcome["caller_wants"] == "same day at 12 PM"
    assert service.confirmed_commands == []


async def test_a_question_keeps_the_offer_open() -> None:
    service = BookingService()
    tools, asked = _tools(service)
    ctx = _context()
    await _offer_booking(ctx, tools)
    _caller_speaks(ctx, "kitna time lagega?")

    result = await asked.tasks[0].not_decided_yet()

    assert result["offer_still_open"] is True
    assert not asked.tasks[0].done()
    assert service.confirmed_commands == []


async def test_a_failed_save_ends_the_step_instead_of_leaving_it_open() -> None:
    service = BookingService()
    service.fail_writes = True
    tools, asked = _tools(service)
    ctx = _context()
    await _offer_booking(ctx, tools)
    _caller_speaks(ctx)

    await asked.tasks[0].confirm_offer()

    assert asked.tasks[0].done()
    assert asked.tasks[0].outcome["status"] == "not_saved"


def test_caller_turns_must_pick_a_tool_but_replies_after_a_tool_may_speak() -> None:
    assert decision_settings(ModelSettings()).tool_choice == "required"
    assert decision_settings(ModelSettings(tool_choice="auto")).tool_choice == "auto"


@pytest.mark.parametrize(
    ("language", "action", "expected"),
    [
        (
            PreferredLanguage.ENGLISH,
            "book",
            "Cleaning Service is free on Monday 7 January, 10 AM. Shall I book it?",
        ),
        (
            PreferredLanguage.HINGLISH,
            "reschedule",
            "Aapki Cleaning Service Monday 7 January, 10 AM par shift kar doon?",
        ),
        (
            PreferredLanguage.HINDI,
            "cancel",
            "Aapki Monday 7 January, 10 AM wali Cleaning Service cancel kar doon?",
        ),
    ],
)
def test_read_back_is_built_by_code_from_the_offer(
    language: PreferredLanguage, action: str, expected: str
) -> None:
    offer = Offer(action, "Cleaning Service", "2030-01-07", "10:00", object(), 0)  # type: ignore[arg-type]
    data = _context().userdata
    data.preferred_language = language

    assert read_back(offer, data) == expected


async def test_step_instructions_name_the_offer_in_spoken_form_and_prices() -> None:
    service = BookingService()
    service.appointments = (_appointment(),)
    tools, asked = _tools(service)

    await tools["propose_reschedule"](ctx=_context(), new_date="2030-01-07", new_time="10:00")

    instructions = asked.tasks[0].instructions
    assert "Move the caller's Cleaning Service appointment to Monday 7 January, 10 AM." in (
        instructions
    )
    assert "Cleaning Service 999 rupees" in instructions


def test_find_my_appointment_single_match_ambiguous_and_not_found() -> None:
    single = (_appointment(),)
    assert isinstance(find_my_appointment(single, "cus_001"), Appointment)
    assert find_my_appointment(single, "cus_001", date="2099-01-01") == {"status": "not_found"}

    multiple = (_appointment(hour=15), _appointment(hour=16))
    ambiguous = find_my_appointment(multiple, "cus_001")
    assert ambiguous["status"] == "ambiguous"
    assert len(ambiguous["options"]) == 2


async def test_reschedule_to_a_taken_slot_is_not_offered() -> None:
    service = BookingService()
    service.appointments = (_appointment(),)
    service.slot_available = False
    tools, asked = _tools(service)

    result = await tools["propose_reschedule"](
        ctx=_context(), new_date="2030-01-07", new_time="10:00"
    )

    assert result == {"available": False, "nearby_times": []}
    assert asked.tasks == []


async def test_cancel_offer_then_yes_writes_once() -> None:
    service = BookingService()
    service.appointments = (_appointment(),)
    tools, asked = _tools(service)
    ctx = _context()

    await tools["propose_cancel"](ctx=ctx)
    _caller_speaks(ctx)
    await asked.tasks[0].confirm_offer()

    assert asked.tasks[0].outcome["action"] == "cancel"
    assert len(service.confirmed_commands) == 1
    assert service.confirmed_commands[0].confirmed is True


def test_blank_date_and_time_mean_not_given() -> None:
    single = (_appointment(),)

    assert isinstance(find_my_appointment(single, "cus_001", date="", time=" "), Appointment)


def test_customer_cannot_resolve_another_customers_appointment() -> None:
    assert find_my_appointment((_appointment("cus_002"),), "cus_001") == {"status": "not_found"}
