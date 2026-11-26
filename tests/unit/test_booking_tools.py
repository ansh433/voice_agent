"""Tests for code-checked booking confirmation."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from agent.speech import is_affirmative, is_negative
from agent.state import SessionData
from agent.tools import create_read_tools, find_my_appointment
from domain import (
    Appointment,
    AppointmentStatus,
    AppointmentWriteOutcome,
    Availability,
    AvailableSlot,
    PreferredLanguage,
    ServiceType,
    Vehicle,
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

    async def list_services(self, branch_id: str | None = None) -> tuple[ServiceType, ...]:
        return (_service(),)

    async def check_available_slots(
        self,
        branch_id: str,
        service_id: str,
        on_date: date,
    ) -> Availability:
        slots = (
            AvailableSlot(
                start_at=datetime.combine(on_date, time(10), tzinfo=INDIA),
                end_at=datetime.combine(on_date, time(11), tzinfo=INDIA),
            ),
        ) if self.slot_available else ()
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
            branch_id=(
                source.branch_id if source is not None else appointment_command.branch_id
            ),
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
        name="General Inspection",
        duration_minutes=60,
        description="Inspection",
        base_price=Decimal("999.00"),
    )


def _vehicle(vehicle_id: str, model: str) -> Vehicle:
    return Vehicle(
        vehicle_id=vehicle_id,
        customer_id="cus_001",
        registration_number=f"MH01AA{vehicle_id[-1]}",
        make="Maruti Suzuki",
        model=model,
        year=2021,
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


def _context(
    *,
    vehicles: tuple[Vehicle, ...] = (_vehicle("veh_1", "Baleno"),),
    appointments: tuple[Appointment, ...] = (),
) -> object:
    return SimpleNamespace(
        userdata=SessionData(
            customer_id="cus_001",
            first_name="Aarav",
            preferred_language=PreferredLanguage.HINGLISH,
            vehicles=vehicles,
            services=(_service(),),
            appointments=appointments,
        )
    )


def _tools(service: BookingService) -> dict[str, object]:
    logger = RecordingLogger()
    return {tool.id: tool for tool in create_read_tools(service, logger)}


async def _prepare_booking(ctx: object, tools: dict[str, object]) -> dict[str, object]:
    return await tools["book_appointment"](
        ctx=ctx,
        service_name="inspection",
        date="2030-01-07",
        time="10:00",
    )


def test_confirmation_words_use_whole_word_matching() -> None:
    assert is_affirmative("haan, kar do")
    assert is_negative("nahi, cancel")
    assert not is_affirmative("yesterday")
    assert not is_negative("notice")


async def test_confirm_with_nothing_pending_is_refused() -> None:
    tools = _tools(BookingService())
    result = await tools["confirm_pending_action"](ctx=_context())

    assert result == {"status": "no_pending_action"}


async def test_same_turn_confirmation_is_refused() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context()
    await _prepare_booking(ctx, tools)
    ctx.userdata.last_user_text = "haan"

    result = await tools["confirm_pending_action"](ctx=ctx)

    assert result == {"status": "needs_confirmation"}
    assert service.confirmed_commands == []


async def test_non_affirmative_reply_does_not_write() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context()
    await _prepare_booking(ctx, tools)
    ctx.userdata.turn = 1
    ctx.userdata.last_user_text = "maybe"

    result = await tools["confirm_pending_action"](ctx=ctx)

    assert result == {"status": "needs_confirmation"}
    assert service.confirmed_commands == []


async def test_haan_confirms_once_with_confirmed_command() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context()
    await _prepare_booking(ctx, tools)
    ctx.userdata.turn = 1
    ctx.userdata.last_user_text = "haan"

    result = await tools["confirm_pending_action"](ctx=ctx)
    second = await tools["confirm_pending_action"](ctx=ctx)

    assert result["status"] == "confirmed"
    assert second == {"status": "no_pending_action"}
    assert len(service.confirmed_commands) == 1
    assert service.confirmed_commands[0].confirmed is True


async def test_negative_reply_clears_pending_action() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context()
    await _prepare_booking(ctx, tools)
    ctx.userdata.turn = 1
    ctx.userdata.last_user_text = "nahi"

    result = await tools["confirm_pending_action"](ctx=ctx)

    assert result == {"status": "declined"}
    assert ctx.userdata.pending is None


async def test_multiple_vehicles_require_a_vehicle_choice() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context(vehicles=(_vehicle("veh_1", "Baleno"), _vehicle("veh_2", "Creta")))

    result = await _prepare_booking(ctx, tools)

    assert result["status"] == "needs_vehicle"
    assert result["options"] == ["Maruti Suzuki Baleno (MH01AA1)", "Maruti Suzuki Creta (MH01AA2)"]


def test_find_my_appointment_single_match_ambiguous_and_not_found() -> None:
    single = _context(appointments=(_appointment(),))
    assert isinstance(find_my_appointment(single.userdata), Appointment)
    assert find_my_appointment(single.userdata, date="2099-01-01") == {"status": "not_found"}

    multiple = _context(appointments=(_appointment(hour=15), _appointment(hour=16)))
    ambiguous = find_my_appointment(multiple.userdata)
    assert ambiguous["status"] == "ambiguous"
    assert len(ambiguous["options"]) == 2


async def test_reschedule_to_taken_slot_is_refused() -> None:
    service = BookingService()
    service.appointments = (_appointment(),)
    service.slot_available = False
    tools = _tools(service)

    result = await tools["reschedule_appointment"](
        ctx=_context(appointments=service.appointments),
        new_date="2030-01-07",
        new_time="10:00",
    )

    assert result == {"status": "slot_unavailable"}
    assert service.confirmed_commands == []


async def test_cancel_then_confirm_writes_once() -> None:
    service = BookingService()
    service.appointments = (_appointment(),)
    tools = _tools(service)
    ctx = _context(appointments=service.appointments)

    read_back = await tools["cancel_appointment"](ctx=ctx)
    ctx.userdata.turn = 1
    ctx.userdata.last_user_text = "haan"
    result = await tools["confirm_pending_action"](ctx=ctx)

    assert read_back["status"] == "needs_confirmation"
    assert result["status"] == "confirmed"
    assert len(service.confirmed_commands) == 1
    assert service.confirmed_commands[0].confirmed is True


def test_customer_cannot_resolve_another_customers_appointment() -> None:
    context = _context(appointments=(_appointment("cus_002"),))

    assert find_my_appointment(context.userdata) == {"status": "not_found"}
